"""Data models for the session summarization sweep workflow."""

from dataclasses import dataclass, field


@dataclass
class BackpressureCheckResult:
    should_skip: bool
    running_count: int


@dataclass
class TeamBatchItem:
    team_id: int


@dataclass
class TeamBatchResult:
    teams: list[TeamBatchItem] = field(default_factory=list)


@dataclass
class FindSessionsInput:
    team_id: int
    lookback_hours: int
    max_sessions: int


@dataclass
class FindSessionsResult:
    team_id: int
    session_ids: list[str] = field(default_factory=list)
    user_id: int | None = None
    user_distinct_id: str | None = None
