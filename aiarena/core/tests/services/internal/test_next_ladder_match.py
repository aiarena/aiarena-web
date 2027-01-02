import pytest

from aiarena.core.models import Round
from aiarena.core.services.service_implementations._bots import BotsImpl
from aiarena.core.services.service_implementations._competitions import Competitions
from aiarena.core.services.service_implementations._matches import Matches
from aiarena.core.services.service_implementations.internal.matches import create


@pytest.fixture
def matches():
    return Matches(BotsImpl(), Competitions())


def test_a_new_round_is_opened_when_nothing_is_scheduled(matches, open_competition, make_participant, arenaclient_user):
    make_participant("bot1")
    make_participant("bot2")

    match = matches.start_next_match_for_competition(arenaclient_user, open_competition)

    match.refresh_from_db()
    assert match.round == Round.objects.get()
    assert match.started is not None
    assert match.assigned_to_id == arenaclient_user.id


def test_scheduled_matches_are_played_before_a_new_round_is_opened(
    matches, open_competition, map, make_participant, arenaclient_user
):
    bot1, bot2 = make_participant("bot1").bot, make_participant("bot2").bot
    open_round = Round.objects.create(competition=open_competition)
    scheduled = create(open_round, map, bot1, bot2)

    assert matches.start_next_match_for_competition(arenaclient_user, open_competition) == scheduled
    assert Round.objects.get() == open_round

    # Nothing is left to start, although the round is still being played
    next_match = matches.start_next_match_for_competition(arenaclient_user, open_competition)
    assert next_match.round != open_round
