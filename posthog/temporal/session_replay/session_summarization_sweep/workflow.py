"""Continuous sweep that kicks off session summaries for teams with session
analysis enabled.

Runs every minute; each cycle selects a rotating batch of teams from the
`SignalSourceConfig(SESSION_ANALYSIS_CLUSTER, enabled=True)` set, enumerates
their recent unsummarized sessions, and starts `summarize-session` child
workflows for each. Gated by a backpressure check against in-flight
`summarize-session` count.
"""

import asyncio
from datetime import timedelta
from typing import Any

import temporalio.workflow
from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from posthog.temporal.common.base import PostHogWorkflow

with workflow.unsafe.imports_passed_through():
    from django.conf import settings

    from posthog.temporal.session_replay.session_summarization_sweep.activities import (
        check_backpressure_activity,
        find_sessions_for_team_activity,
        get_cycle_num_activity,
        get_team_batch_activity,
    )
    from posthog.temporal.session_replay.session_summarization_sweep.constants import (
        MAX_PENDING_SUMMARIZATIONS,
        MAX_SESSIONS_PER_TEAM,
        SESSION_LOOKBACK_HOURS,
        SWEEP_WORKFLOW_NAME,
    )
    from posthog.temporal.session_replay.session_summarization_sweep.models import (
        FindSessionsInput,
        FindSessionsResult,
        TeamBatchItem,
    )
    from posthog.temporal.session_replay.session_summary.summarize_session import SummarizeSingleSessionWorkflow
    from posthog.temporal.session_replay.session_summary.types.single import SingleSessionSummaryInputs

    from ee.hogai.session_summaries.constants import DEFAULT_VIDEO_UNDERSTANDING_MODEL


def allocate_sessions_to_start(
    viable_work: list[tuple[TeamBatchItem, FindSessionsResult]],
    remaining_capacity: int,
) -> tuple[list[tuple[TeamBatchItem, str, int, str | None]], int]:
    """Round-robin interleave sessions across teams up to remaining_capacity.

    Elastic per-team budget: each team gets a turn in round-robin order, so
    spare capacity from teams with few sessions flows to teams with more.
    Returns (allocated, deferred_count) where allocated is a list of
    (team, session_id, user_id, user_distinct_id) tuples ordered for fair
    fan-out, and deferred_count is the number of sessions left for a later
    cycle.
    """
    total_sessions = sum(len(result.session_ids) for _, result in viable_work)
    if remaining_capacity <= 0 or not viable_work:
        return [], total_sessions

    queues: list[tuple[TeamBatchItem, FindSessionsResult, list[str]]] = [
        (team, result, list(result.session_ids)) for team, result in viable_work
    ]
    allocated: list[tuple[TeamBatchItem, str, int, str | None]] = []

    while queues and len(allocated) < remaining_capacity:
        next_round: list[tuple[TeamBatchItem, FindSessionsResult, list[str]]] = []
        for team, result, queue in queues:
            if len(allocated) < remaining_capacity and queue:
                session_id = queue.pop(0)
                # user_id non-None is enforced by the caller's viable-work filter.
                assert result.user_id is not None
                allocated.append((team, session_id, result.user_id, result.user_distinct_id))
            if queue:
                next_round.append((team, result, queue))
        queues = next_round

    deferred = sum(len(queue) for _, _, queue in queues)
    return allocated, deferred


@temporalio.workflow.defn(name=SWEEP_WORKFLOW_NAME)
class SessionSummarizationSweepWorkflow(PostHogWorkflow):
    """Single continuous workflow that replaces the hourly clustering coordinator.

    Design notes:
    - Stateless round-robin via the schedule's `num_actions` counter — no
      persistent per-team bookkeeping.
    - Per-team errors are isolated with `gather(return_exceptions=True)` so one
      bad config or flaky ClickHouse doesn't abort the whole cycle.
    - Child workflows use `ParentClosePolicy.ABANDON` so they outlive the
      one-minute sweep parent.
    """

    @staticmethod
    def parse_inputs(inputs: list[str]) -> None:
        return None

    @temporalio.workflow.run
    async def run(self, _: None = None) -> dict[str, Any]:
        backpressure = await temporalio.workflow.execute_activity(
            check_backpressure_activity,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(
                maximum_attempts=2,
                initial_interval=timedelta(seconds=1),
            ),
        )
        if backpressure.should_skip:
            return {
                "skipped": True,
                "reason": "backpressure",
                "running_count": backpressure.running_count,
            }

        cycle_num = await temporalio.workflow.execute_activity(
            get_cycle_num_activity,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=1),
            ),
        )

        batch = await temporalio.workflow.execute_activity(
            get_team_batch_activity,
            args=[cycle_num],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=1),
                maximum_interval=timedelta(seconds=10),
                backoff_coefficient=2.0,
            ),
        )
        if not batch.teams:
            return {"skipped": True, "reason": "no_enabled_teams", "cycle_num": cycle_num}

        team_results = await asyncio.gather(
            *(
                temporalio.workflow.execute_activity(
                    find_sessions_for_team_activity,
                    args=[
                        FindSessionsInput(
                            team_id=team.team_id,
                            lookback_hours=SESSION_LOOKBACK_HOURS,
                            max_sessions=MAX_SESSIONS_PER_TEAM,
                        )
                    ],
                    start_to_close_timeout=timedelta(seconds=120),
                    retry_policy=RetryPolicy(
                        maximum_attempts=2,
                        initial_interval=timedelta(seconds=5),
                        maximum_interval=timedelta(seconds=30),
                        backoff_coefficient=2.0,
                    ),
                )
                for team in batch.teams
            ),
            return_exceptions=True,
        )

        viable_work: list[tuple[TeamBatchItem, FindSessionsResult]] = []
        teams_failed = 0
        for team_item, result in zip(batch.teams, team_results):
            if isinstance(result, BaseException):
                teams_failed += 1
                temporalio.workflow.logger.warning(
                    "sweep.find_sessions_failed",
                    extra={"team_id": team_item.team_id, "error": str(result)},
                )
                continue
            # Type narrowing: if not an exception, it's a FindSessionsResult.
            find_result: FindSessionsResult = result  # type: ignore[assignment]
            if not find_result.session_ids or find_result.user_id is None:
                continue
            viable_work.append((team_item, find_result))

        remaining_capacity = max(0, MAX_PENDING_SUMMARIZATIONS - backpressure.running_count)
        allocated, workflows_deferred = allocate_sessions_to_start(viable_work, remaining_capacity)

        start_tasks = [
            asyncio.ensure_future(self._start_child(team_item, session_id, user_id, user_distinct_id))
            for team_item, session_id, user_id, user_distinct_id in allocated
        ]
        start_results = await asyncio.gather(*start_tasks) if start_tasks else []
        workflows_started = sum(1 for started in start_results if started)
        workflows_skipped_already_running = len(start_results) - workflows_started

        return {
            "cycle_num": cycle_num,
            "teams_processed": len(batch.teams),
            "teams_failed": teams_failed,
            "workflows_started": workflows_started,
            "workflows_skipped_already_running": workflows_skipped_already_running,
            "workflows_deferred_to_next_cycle": workflows_deferred,
            "remaining_capacity": remaining_capacity,
            "running_count": backpressure.running_count,
        }

    async def _start_child(
        self,
        team_item: TeamBatchItem,
        session_id: str,
        user_id: int,
        user_distinct_id: str | None,
    ) -> bool:
        try:
            await temporalio.workflow.start_child_workflow(
                "summarize-session",
                SingleSessionSummaryInputs(
                    session_id=session_id,
                    user_id=user_id,
                    user_distinct_id_to_log=user_distinct_id,
                    team_id=team_item.team_id,
                    redis_key_base=f"session-summary:single:{user_id}-{team_item.team_id}:{session_id}",
                    model_to_use=DEFAULT_VIDEO_UNDERSTANDING_MODEL,
                    video_based=True,
                ),
                id=SummarizeSingleSessionWorkflow.workflow_id_for(team_item.team_id, session_id),
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                task_queue=settings.SESSION_REPLAY_TASK_QUEUE,
                execution_timeout=timedelta(minutes=30),
                retry_policy=RetryPolicy(maximum_attempts=1),
                parent_close_policy=temporalio.workflow.ParentClosePolicy.ABANDON,
            )
            return True
        except WorkflowAlreadyStartedError:
            # A previous sweep or on-demand trigger is still summarizing this
            # session. SingleSessionSummary.summaries_exist() only catches
            # already-completed ones; the in-progress case only shows up here.
            return False
