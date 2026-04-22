"""Configuration constants for the continuous session summarization sweep."""

from datetime import timedelta

SWEEP_SCHEDULE_INTERVAL = timedelta(minutes=1)
SWEEP_SCHEDULE_ID = "session-summarization-sweep-schedule"
SWEEP_WORKFLOW_NAME = "session-summarization-sweep"
SWEEP_WORKFLOW_ID = "session-summarization-sweep"

# Skip a cycle if this many summarize-session workflows are already running.
MAX_PENDING_SUMMARIZATIONS = 200

# How many teams to process per cycle. Combined with the 1-minute schedule,
# this sets the rotation period: total_teams / TEAM_BATCH_SIZE minutes.
TEAM_BATCH_SIZE = 50

# Upper bound on sessions to kick off per team per cycle. The 2-hour lookback
# combined with the dedup against SingleSessionSummary means steady-state runs
# produce far fewer sessions than this.
MAX_SESSIONS_PER_TEAM = 50

# Short window deliberately: teams are checked frequently enough that a longer
# window would mostly return already-summarized sessions (filtered out by the
# summaries_exist dedup).
SESSION_LOOKBACK_HOURS = 2

# Hard ceiling on a single sweep cycle, set at schedule registration time.
SWEEP_EXECUTION_TIMEOUT = timedelta(minutes=5)
