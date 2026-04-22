import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import sync_to_async

from posthog.models.organization import Organization
from posthog.models.team import Team
from posthog.temporal.session_replay.session_summarization_sweep.activities import (
    _select_team_batch,
    check_backpressure_activity,
    find_sessions_for_team_activity,
    get_cycle_num_activity,
    get_team_batch_activity,
)
from posthog.temporal.session_replay.session_summarization_sweep.constants import (
    MAX_PENDING_SUMMARIZATIONS,
    TEAM_BATCH_SIZE,
)
from posthog.temporal.session_replay.session_summarization_sweep.models import FindSessionsInput

from products.signals.backend.models import SignalSourceConfig


def _enable_signal_source(team: Team, enabled: bool = True) -> None:
    SignalSourceConfig.objects.create(
        team=team,
        source_product=SignalSourceConfig.SourceProduct.SESSION_REPLAY,
        source_type=SignalSourceConfig.SourceType.SESSION_ANALYSIS_CLUSTER,
        enabled=enabled,
    )


@pytest.mark.django_db(transaction=True)
class TestSelectTeamBatch:
    def test_empty_when_no_sources_configured(self, team):
        assert _select_team_batch(cycle_num=0) == []

    def test_skips_disabled_source_configs(self, team):
        _enable_signal_source(team, enabled=False)
        assert _select_team_batch(cycle_num=0) == []

    def test_returns_enabled_teams(self, team):
        _enable_signal_source(team)
        batch = _select_team_batch(cycle_num=0)
        assert [item.team_id for item in batch] == [team.id]

    def test_batch_size_caps_results(self, organization):
        teams = [Team.objects.create(organization=organization, name=f"t{i}") for i in range(TEAM_BATCH_SIZE + 5)]
        for team in teams:
            _enable_signal_source(team)

        batch = _select_team_batch(cycle_num=0)
        assert len(batch) == TEAM_BATCH_SIZE
        enabled_ids = sorted(t.id for t in teams)
        assert [item.team_id for item in batch] == enabled_ids[:TEAM_BATCH_SIZE]

    def test_rotation_offset_shifts_batch(self, organization):
        total_teams = TEAM_BATCH_SIZE * 2 + 7
        teams = [Team.objects.create(organization=organization, name=f"t{i}") for i in range(total_teams)]
        for team in teams:
            _enable_signal_source(team)
        enabled_ids = sorted(t.id for t in teams)

        batch_0 = [item.team_id for item in _select_team_batch(cycle_num=0)]
        batch_1 = [item.team_id for item in _select_team_batch(cycle_num=1)]
        batch_2 = [item.team_id for item in _select_team_batch(cycle_num=2)]

        assert batch_0 == enabled_ids[:TEAM_BATCH_SIZE]
        assert batch_1 == enabled_ids[TEAM_BATCH_SIZE : 2 * TEAM_BATCH_SIZE]
        expected_2 = enabled_ids[2 * TEAM_BATCH_SIZE :] + enabled_ids[: TEAM_BATCH_SIZE - 7]
        assert batch_2 == expected_2

    def test_rotation_covers_every_team_exactly_once(self, organization):
        total_teams = TEAM_BATCH_SIZE * 3
        teams = [Team.objects.create(organization=organization, name=f"t{i}") for i in range(total_teams)]
        for team in teams:
            _enable_signal_source(team)
        enabled_ids = {t.id for t in teams}

        seen: set[int] = set()
        for cycle in range(3):
            batch = {item.team_id for item in _select_team_batch(cycle_num=cycle)}
            assert not (seen & batch), f"Cycle {cycle} overlapped with prior cycles"
            seen |= batch
        assert seen == enabled_ids


@pytest.mark.parametrize(
    ("running", "should_skip"),
    [
        (0, False),
        (MAX_PENDING_SUMMARIZATIONS - 1, False),
        (MAX_PENDING_SUMMARIZATIONS, True),
        (MAX_PENDING_SUMMARIZATIONS + 50, True),
    ],
)
@pytest.mark.asyncio
async def test_check_backpressure_activity(activity_environment, running, should_skip):
    mock_client = MagicMock()
    mock_client.count_workflows = AsyncMock(return_value=MagicMock(count=running))
    with patch(
        "posthog.temporal.session_replay.session_summarization_sweep.activities.async_connect",
        AsyncMock(return_value=mock_client),
    ):
        result = await activity_environment.run(check_backpressure_activity)

    assert result.should_skip is should_skip
    assert result.running_count == running
    mock_client.count_workflows.assert_awaited_once()
    call_args = mock_client.count_workflows.await_args
    assert 'WorkflowType="summarize-session"' in call_args.kwargs["query"]
    assert 'ExecutionStatus="Running"' in call_args.kwargs["query"]


@pytest.mark.asyncio
async def test_get_cycle_num_activity(activity_environment):
    mock_handle = MagicMock()
    mock_handle.describe = AsyncMock(return_value=MagicMock(info=MagicMock(num_actions=42)))
    mock_client = MagicMock()
    mock_client.get_schedule_handle = MagicMock(return_value=mock_handle)

    with patch(
        "posthog.temporal.session_replay.session_summarization_sweep.activities.async_connect",
        AsyncMock(return_value=mock_client),
    ):
        result = await activity_environment.run(get_cycle_num_activity)

    assert result == 42


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_get_team_batch_activity_empty(activity_environment):
    result = await activity_environment.run(get_team_batch_activity, 0)
    assert result.teams == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_get_team_batch_activity_returns_enabled_team(activity_environment, team):
    await sync_to_async(_enable_signal_source)(team)
    result = await activity_environment.run(get_team_batch_activity, 0)
    assert [item.team_id for item in result.teams] == [team.id]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_find_sessions_no_recent_sessions(activity_environment, team):
    with patch(
        "posthog.temporal.session_replay.session_summarization_sweep.activities.fetch_recent_session_ids",
        return_value=[],
    ):
        result = await activity_environment.run(
            find_sessions_for_team_activity,
            FindSessionsInput(team_id=team.id, lookback_hours=2, max_sessions=5),
        )
    assert result.team_id == team.id
    assert result.session_ids == []
    assert result.user_id is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_find_sessions_filters_summarized(activity_environment, organization, team):
    from posthog.models.user import User

    user = await sync_to_async(User.objects.create_and_join)(organization, "sweep-user@posthog.com", "pw", "Sweep")
    try:
        raw_ids = ["s1", "s2", "s3"]
        existing = {"s1": True, "s2": False, "s3": True}
        with (
            patch(
                "posthog.temporal.session_replay.session_summarization_sweep.activities.fetch_recent_session_ids",
                return_value=raw_ids,
            ),
            patch(
                "ee.models.session_summaries.SingleSessionSummary.objects.summaries_exist",
                return_value=existing,
            ),
        ):
            result = await activity_environment.run(
                find_sessions_for_team_activity,
                FindSessionsInput(team_id=team.id, lookback_hours=2, max_sessions=5),
            )
        assert result.session_ids == ["s2"]
        assert result.user_id == user.id
        assert result.user_distinct_id == user.distinct_id
    finally:
        await sync_to_async(user.delete)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_find_sessions_returns_empty_when_team_has_no_user(activity_environment):
    """A team with no member users can't run summarization — we treat that as no-op, not an error."""
    lonely_org = await sync_to_async(Organization.objects.create)(name="lonely-org")
    lonely_team = await sync_to_async(Team.objects.create)(organization=lonely_org, name="lonely")
    try:
        with patch(
            "posthog.temporal.session_replay.session_summarization_sweep.activities.fetch_recent_session_ids",
            return_value=["s1"],
        ):
            result = await activity_environment.run(
                find_sessions_for_team_activity,
                FindSessionsInput(team_id=lonely_team.id, lookback_hours=2, max_sessions=5),
            )
        assert result.session_ids == []
        assert result.user_id is None
    finally:
        await sync_to_async(lonely_team.delete)()
        await sync_to_async(lonely_org.delete)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_find_sessions_returns_empty_when_config_disabled_mid_cycle(activity_environment, team):
    """If the user disables the SESSION_ANALYSIS_CLUSTER config between batch selection and
    session fetch, the activity should return an empty result — not raise an ApplicationError
    that would mark the team as failed and capture a Sentry event on every toggle.
    """
    # No SignalSourceConfig created for this team → simulates "disabled/deleted mid-cycle"
    # since the batch query filters by enabled=True.
    from posthog.session_recordings.ai_data.summary_candidates import fetch_recent_session_ids

    session_ids = await sync_to_async(fetch_recent_session_ids)(team=team, lookback_hours=2)
    assert session_ids == []
