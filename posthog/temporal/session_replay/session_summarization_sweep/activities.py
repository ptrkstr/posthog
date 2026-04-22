"""Activities for the session summarization sweep workflow."""

import structlog
from temporalio import activity

from posthog.models.team import Team
from posthog.models.user import User
from posthog.session_recordings.ai_data.summary_candidates import fetch_recent_session_ids
from posthog.sync import database_sync_to_async
from posthog.temporal.common.client import async_connect
from posthog.temporal.session_replay.session_summarization_sweep.constants import (
    MAX_PENDING_SUMMARIZATIONS,
    SWEEP_SCHEDULE_ID,
    TEAM_BATCH_SIZE,
)
from posthog.temporal.session_replay.session_summarization_sweep.models import (
    BackpressureCheckResult,
    FindSessionsInput,
    FindSessionsResult,
    TeamBatchItem,
    TeamBatchResult,
)

from products.signals.backend.models import SignalSourceConfig

from ee.models.session_summaries import SingleSessionSummary

logger = structlog.get_logger(__name__)


@activity.defn
async def check_backpressure_activity() -> BackpressureCheckResult:
    """Count in-flight summarize-session workflows and decide whether to skip.

    Fails closed (skip cycle) rather than blindly starting work when the count
    cannot be read — a missed cycle is cheap, a runaway queue is not.
    """
    client = await async_connect()
    running_count = await client.count_workflows(
        query='WorkflowType="summarize-session" AND ExecutionStatus="Running"',
    )
    count = running_count.count
    should_skip = count >= MAX_PENDING_SUMMARIZATIONS
    return BackpressureCheckResult(should_skip=should_skip, running_count=count)


@activity.defn
async def get_cycle_num_activity() -> int:
    """Read the sweep schedule's num_actions counter.

    Isolated from get_team_batch_activity so the returned cycle number is
    recorded once in workflow history and frozen for the remainder of the run,
    regardless of downstream activity retries.
    """
    client = await async_connect()
    handle = client.get_schedule_handle(SWEEP_SCHEDULE_ID)
    description = await handle.describe()
    return description.info.num_actions


def _select_team_batch(cycle_num: int) -> list[TeamBatchItem]:
    enabled_team_ids = list(
        SignalSourceConfig.objects.filter(
            source_product=SignalSourceConfig.SourceProduct.SESSION_REPLAY,
            source_type=SignalSourceConfig.SourceType.SESSION_ANALYSIS_CLUSTER,
            enabled=True,
        )
        .order_by("team_id")
        .values_list("team_id", flat=True)
    )
    if not enabled_team_ids:
        return []

    total = len(enabled_team_ids)
    offset = (cycle_num * TEAM_BATCH_SIZE) % total
    rotated = enabled_team_ids[offset:] + enabled_team_ids[:offset]
    return [TeamBatchItem(team_id=team_id) for team_id in rotated[:TEAM_BATCH_SIZE]]


@activity.defn
async def get_team_batch_activity(cycle_num: int) -> TeamBatchResult:
    """Pick this cycle's TEAM_BATCH_SIZE teams using a cycle-offset rotation.

    Over one full rotation (ceil(total_teams / TEAM_BATCH_SIZE) cycles) every
    enabled team is visited at least once. When `total_teams` is not a multiple
    of `TEAM_BATCH_SIZE` the wrap-around causes overlap (some teams seen twice
    per rotation), but the `SingleSessionSummary.summaries_exist` dedup keeps
    the extra work cheap. With the sweep running every minute, 1000 teams / 50
    = 20-minute rotation.
    """
    teams = await database_sync_to_async(_select_team_batch)(cycle_num)
    return TeamBatchResult(teams=teams)


def _load_team_user_and_sessions(
    team_id: int, lookback_hours: int, max_sessions: int
) -> tuple[Team, list[str], User | None]:
    team = Team.objects.get(id=team_id)
    session_ids = fetch_recent_session_ids(team=team, lookback_hours=lookback_hours, limit=max_sessions)
    if not session_ids:
        return team, [], None
    # Summarization requires _some_ user. TODO: make summarization support a
    # system-initiated mode and drop this. Ordering is explicit so the chosen
    # user is stable across cycles — the downstream `redis_key_base` embeds it.
    system_user = team.all_users_with_access().order_by("id").first()
    return team, session_ids, system_user


@activity.defn
async def find_sessions_for_team_activity(inputs: FindSessionsInput) -> FindSessionsResult:
    """Find recent unsummarized session IDs for one team.

    Zero sessions is the expected common case — most teams most cycles will
    have nothing new to summarize after dedup against SingleSessionSummary.
    Callers must not treat an empty list as an error.
    """
    team, session_ids, system_user = await database_sync_to_async(_load_team_user_and_sessions)(
        inputs.team_id, inputs.lookback_hours, inputs.max_sessions
    )
    if not session_ids:
        return FindSessionsResult(team_id=inputs.team_id)
    if system_user is None:
        logger.warning("No user found to run summarization", team_id=inputs.team_id)
        return FindSessionsResult(team_id=inputs.team_id)

    existing_summaries = await database_sync_to_async(SingleSessionSummary.objects.summaries_exist)(
        team_id=inputs.team_id,
        session_ids=session_ids,
        extra_summary_context=None,
    )
    sessions_to_summarize = [sid for sid in session_ids if not existing_summaries.get(sid)]

    return FindSessionsResult(
        team_id=inputs.team_id,
        session_ids=sessions_to_summarize,
        user_id=system_user.id,
        user_distinct_id=system_user.distinct_id,
    )
