from itertools import combinations

import pytest

from aiarena.core.exceptions import MaxActiveRounds, NoMaps, NotEnoughAvailableBots
from aiarena.core.models import Round
from aiarena.core.services.service_implementations._bots import BotsImpl
from aiarena.core.services.service_implementations._competitions import Competitions
from aiarena.core.services.service_implementations.internal.matchmaking.round_robin import RoundRobin


@pytest.fixture
def round_robin():
    return RoundRobin(BotsImpl(), Competitions())


def _pairs(round):
    """The names of the bots paired in each of the round's matches."""
    return sorted(
        tuple(sorted(match.matchparticipation_set.values_list("bot__name", flat=True)))
        for match in round.match_set.all()
    )


def test_new_round_pairs_every_bot_in_a_division_once(round_robin, open_competition, map, make_participant):
    # Mid-cycle, so that the participants keep the divisions they are given here
    open_competition.rounds_per_cycle, open_competition.rounds_this_cycle = 3, 1
    for name in ["a1", "a2", "a3"]:
        make_participant(name, division_num=1)
    for name in ["b1", "b2"]:
        make_participant(name, division_num=2)
    for name in ["unplaced1", "unplaced2"]:
        make_participant(name)
    make_participant("inactive", division_num=1, active=False)

    round = round_robin.generate_round(open_competition)

    assert _pairs(round) == [*combinations(["a1", "a2", "a3"], 2), ("b1", "b2")]
    assert {match.map for match in round.match_set.all()} == {map}


@pytest.mark.parametrize("require_trusted", [True, False])
def test_new_matches_inherit_the_trusted_client_requirement(
    require_trusted, round_robin, open_competition, make_participant
):
    open_competition.require_trusted_infrastructure = require_trusted
    make_participant("bot1")
    make_participant("bot2")

    round = round_robin.generate_round(open_competition)

    assert round.match_set.get().require_trusted_arenaclient is require_trusted


def test_no_round_is_left_behind_without_maps(round_robin, open_competition, map, make_participant):
    """The caller catches NoMaps inside its transaction, so a round opened first would be kept."""
    map.competitions.clear()
    make_participant("bot1")
    make_participant("bot2")

    with pytest.raises(NoMaps):
        round_robin.generate_round(open_competition)

    assert not Round.objects.exists()
    open_competition.refresh_from_db()
    assert open_competition.rounds_this_cycle == 0


def test_no_new_round_at_the_limit_of_active_rounds(round_robin, open_competition, make_participant):
    open_competition.max_active_rounds = 1
    make_participant("bot1")
    make_participant("bot2")
    active_round = Round.objects.create(competition=open_competition)

    with pytest.raises(MaxActiveRounds):
        round_robin.generate_round(open_competition)

    assert Round.objects.get() == active_round


def test_no_new_round_without_two_active_bots(round_robin, open_competition, make_participant):
    make_participant("bot1")
    make_participant("inactive", active=False)

    with pytest.raises(NotEnoughAvailableBots):
        round_robin.generate_round(open_competition)

    assert not Round.objects.exists()
