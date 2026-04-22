from posthog.temporal.session_replay.session_summarization_sweep.models import FindSessionsResult, TeamBatchItem
from posthog.temporal.session_replay.session_summarization_sweep.workflow import allocate_sessions_to_start


def _work(team_id: int, session_ids: list[str]) -> tuple[TeamBatchItem, FindSessionsResult]:
    return (
        TeamBatchItem(team_id=team_id),
        FindSessionsResult(
            team_id=team_id,
            session_ids=session_ids,
            user_id=1,
            user_distinct_id="u",
        ),
    )


class TestAllocateSessionsToStart:
    def test_empty_input(self):
        allocated, deferred = allocate_sessions_to_start([], remaining_capacity=100)
        assert allocated == []
        assert deferred == 0

    def test_zero_capacity_defers_everything(self):
        work = [_work(1, ["a", "b"]), _work(2, ["c"])]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=0)
        assert allocated == []
        assert deferred == 3

    def test_negative_capacity_treated_as_zero(self):
        work = [_work(1, ["a"])]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=-5)
        assert allocated == []
        assert deferred == 1

    def test_under_capacity_allocates_everything(self):
        work = [_work(1, ["a", "b"]), _work(2, ["c"])]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=10)
        session_ids = [session_id for _, session_id, _, _ in allocated]
        assert sorted(session_ids) == ["a", "b", "c"]
        assert deferred == 0

    def test_round_robin_order(self):
        work = [_work(1, ["a", "b", "c"]), _work(2, ["d", "e"]), _work(3, ["f"])]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=4)
        session_order = [session_id for _, session_id, _, _ in allocated]
        # Round 1: a, d, f. Round 2: b. Capacity hit mid-round-2 → e deferred.
        assert session_order == ["a", "d", "f", "b"]
        assert deferred == 2  # e from team 2, c from team 1

    def test_spare_capacity_flows_to_busy_teams(self):
        # 49 teams with 1 session each, 1 team with 100. With capacity 200,
        # everybody should fit.
        work = [_work(i, ["s"]) for i in range(1, 50)]
        work.append(_work(100, [f"big-{i}" for i in range(100)]))
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=200)
        assert len(allocated) == 49 + 100
        assert deferred == 0

    def test_team_fairness_under_tight_capacity(self):
        # 10 teams × 20 sessions, capacity 10 → each team gets exactly 1.
        work = [_work(i, [f"t{i}-s{j}" for j in range(20)]) for i in range(1, 11)]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=10)
        team_counts: dict[int, int] = {}
        for team, _, _, _ in allocated:
            team_counts[team.team_id] = team_counts.get(team.team_id, 0) + 1
        assert all(count == 1 for count in team_counts.values())
        assert len(team_counts) == 10
        assert deferred == 10 * 19

    def test_respects_capacity_ceiling(self):
        # 50 teams × 50 sessions = 2500 potential starts; capacity 200 should
        # cap exactly at 200.
        work = [_work(i, [f"t{i}-s{j}" for j in range(50)]) for i in range(1, 51)]
        allocated, deferred = allocate_sessions_to_start(work, remaining_capacity=200)
        assert len(allocated) == 200
        assert deferred == 2500 - 200

    def test_carries_user_identity_through(self):
        work = [
            (
                TeamBatchItem(team_id=7),
                FindSessionsResult(team_id=7, session_ids=["s1"], user_id=42, user_distinct_id="distinct"),
            )
        ]
        allocated, _ = allocate_sessions_to_start(work, remaining_capacity=5)
        assert allocated == [(TeamBatchItem(team_id=7), "s1", 42, "distinct")]
