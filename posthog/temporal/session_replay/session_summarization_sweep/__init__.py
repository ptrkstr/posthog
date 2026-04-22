"""Continuous session summarization sweep.

Runs every minute on the session replay task queue, selecting a rotating batch
of teams with session analysis enabled and starting a `summarize-session`
workflow for each recent unsummarized session.
"""

from posthog.temporal.session_replay.session_summarization_sweep.activities import (
    check_backpressure_activity,
    find_sessions_for_team_activity,
    get_cycle_num_activity,
    get_team_batch_activity,
)
from posthog.temporal.session_replay.session_summarization_sweep.workflow import SessionSummarizationSweepWorkflow

SESSION_SUMMARIZATION_SWEEP_WORKFLOWS = [SessionSummarizationSweepWorkflow]
SESSION_SUMMARIZATION_SWEEP_ACTIVITIES = [
    check_backpressure_activity,
    get_cycle_num_activity,
    get_team_batch_activity,
    find_sessions_for_team_activity,
]
