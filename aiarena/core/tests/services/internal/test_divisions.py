from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

import pytest

from aiarena.core.models import Competition, CompetitionParticipation, Match, MatchParticipation, Result, Round
from aiarena.core.services.service_implementations.internal.matchmaking.divisions import update_divisions


@pytest.fixture
def later_round(competition):
    """A round that isn't the competition's first: the first one never splits divisions."""
    Round.objects.create(competition=competition)
    return Round.objects.create(competition=competition)


def _divisions(competition):
    """Map each participating bot's name to its division."""
    return dict(
        CompetitionParticipation.objects.filter(competition=competition).values_list("bot__name", "division_num")
    )


def _play_matches(round, map, bot1, bot2, count, result_type="Tie"):
    for _ in range(count):
        match = Match.objects.create(map=map, round=round, started=timezone.now())
        MatchParticipation.objects.create(match=match, participant_number=1, bot=bot1)
        MatchParticipation.objects.create(match=match, participant_number=2, bot=bot2)
        replay_file = SimpleUploadedFile("replay.SC2Replay", b"replay")
        result = Result(type=result_type, game_steps=1, replay_file=replay_file)
        result.match = match
        result.save()
        match.result = result
        match.save()


def test_first_round_puts_everyone_in_one_division(competition, make_participant):
    competition.target_n_divisions = 2
    for i in range(4):
        make_participant(f"bot{i}", elo=1600 + i)

    update_divisions(competition, Round.objects.create(competition=competition))

    assert competition.n_divisions == 1
    assert set(_divisions(competition).values()) == {1}


def test_later_round_splits_by_elo_with_the_best_bots_in_division_one(competition, make_participant, later_round):
    competition.target_n_divisions = 3
    for name, elo in [("mid1", 1600), ("top1", 1800), ("low1", 1400), ("top2", 1700), ("low2", 1300), ("mid2", 1500)]:
        make_participant(name, elo=elo)

    update_divisions(competition, later_round)

    assert competition.n_divisions == 3
    assert _divisions(competition) == {"top1": 1, "top2": 1, "mid1": 2, "mid2": 2, "low1": 3, "low2": 3}


def test_lower_divisions_take_the_bots_left_over_by_an_uneven_split(competition, make_participant, later_round):
    competition.target_n_divisions = 2
    for i in range(5):
        make_participant(f"bot{i}", elo=1600 + i)

    update_divisions(competition, later_round)

    assert _divisions(competition) == {"bot4": 1, "bot3": 1, "bot2": 2, "bot1": 2, "bot0": 2}


@pytest.mark.parametrize("n_bots, expected_divisions", [(6, 3), (5, 2), (2, 1)])
def test_divisions_merge_when_too_few_bots_are_left(
    n_bots, expected_divisions, competition, make_participant, later_round
):
    competition.target_n_divisions = competition.n_divisions = 3
    for i in range(n_bots):
        make_participant(f"bot{i}", elo=1600 + i)

    update_divisions(competition, later_round)

    assert competition.n_divisions == expected_divisions
    assert set(_divisions(competition).values()) == set(range(1, expected_divisions + 1))


def test_bots_in_placements_rank_below_placed_bots_whatever_their_elo(competition, make_participant, later_round, map):
    competition.target_n_divisions = 2
    competition.n_placements = 2
    placed1, placed2 = make_participant("placed1", elo=1400), make_participant("placed2", elo=1300)
    strong_newcomer, newcomer = make_participant("strong_newcomer", elo=2000), make_participant("newcomer", elo=1600)
    _play_matches(later_round, map, placed1.bot, placed2.bot, count=2)
    _play_matches(later_round, map, strong_newcomer.bot, newcomer.bot, count=1)
    # Cancelled matches don't count towards placement
    _play_matches(later_round, map, strong_newcomer.bot, newcomer.bot, count=1, result_type="MatchCancelled")

    update_divisions(competition, later_round)

    assert _divisions(competition) == {"placed1": 1, "placed2": 1, "strong_newcomer": 2, "newcomer": 2}
    placements = CompetitionParticipation.objects.values_list("bot__name", "in_placements", "match_count")
    assert set(placements) == {
        ("placed1", False, 2),
        ("placed2", False, 2),
        ("strong_newcomer", True, 1),
        ("newcomer", True, 1),
    }


def test_inactive_participants_keep_their_division(competition, make_participant, later_round):
    make_participant("active1")
    make_participant("active2")
    make_participant("inactive", active=False, division_num=7)

    update_divisions(competition, later_round)

    assert _divisions(competition) == {"active1": 1, "active2": 1, "inactive": 7}


def test_saving_the_competition_is_left_to_the_caller(competition, make_participant, later_round):
    competition.target_n_divisions = 2
    for i in range(4):
        make_participant(f"bot{i}")

    update_divisions(competition, later_round)

    assert competition.n_divisions == 2
    assert Competition.objects.get(id=competition.id).n_divisions == 1
