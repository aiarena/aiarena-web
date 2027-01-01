import pytest

from aiarena.core.exceptions import CompetitionClosing, CompetitionPaused
from aiarena.core.models import Competition, CompetitionParticipation, Round
from aiarena.core.services.service_implementations.internal.matchmaking.rounds import open_round


def test_opens_the_next_round_and_saves_the_competition(open_competition, make_participant):
    open_competition.target_n_divisions = 2
    for i in range(4):
        make_participant(f"bot{i}")

    rounds = [open_round(open_competition), open_round(open_competition)]

    assert [round.number for round in rounds] == [1, 2]
    assert not any(round.complete for round in rounds)
    saved = Competition.objects.get(id=open_competition.id)
    assert saved.rounds_this_cycle == 1
    assert saved.n_divisions == 2


def test_keeps_changes_made_to_the_competition_since_it_was_read(open_competition):
    """The coordinator reads the competition without locking it, so an admin can pause it meanwhile."""
    Competition.objects.filter(id=open_competition.id).update(status="paused", max_active_rounds=7)

    open_round(open_competition)

    saved = Competition.objects.get(id=open_competition.id)
    assert saved.status == "paused"
    assert saved.max_active_rounds == 7
    assert saved.rounds_this_cycle == 1


def test_divisions_change_only_when_a_cycle_starts(open_competition, make_participant):
    open_competition.rounds_per_cycle = 2
    make_participant("bot1")
    make_participant("bot2")
    open_round(open_competition)
    newcomer = make_participant("newcomer")

    open_round(open_competition)
    newcomer.refresh_from_db()
    assert open_competition.rounds_this_cycle == 2
    assert newcomer.division_num == CompetitionParticipation.DEFAULT_DIVISION

    open_round(open_competition)
    newcomer.refresh_from_db()
    assert open_competition.rounds_this_cycle == 1
    assert newcomer.division_num == CompetitionParticipation.MIN_DIVISION


def test_marks_who_takes_part_in_the_round(open_competition, make_participant, competition_factory):
    # Mid-cycle, so that the participants keep the divisions they are given here
    open_competition.rounds_per_cycle, open_competition.rounds_this_cycle = 3, 1
    playing = make_participant("playing", division_num=1)
    unplaced = make_participant("unplaced", participated_in_most_recent_round=True)
    inactive = make_participant("inactive", division_num=1, active=False, participated_in_most_recent_round=True)
    other_competition = competition_factory("Other competition", open_competition.game_mode, "open")
    elsewhere = CompetitionParticipation.objects.create(
        competition=other_competition, bot=playing.bot, participated_in_most_recent_round=True
    )

    open_round(open_competition)

    marked = CompetitionParticipation.objects.filter(participated_in_most_recent_round=True)
    assert set(marked) == {playing, elsewhere}
    assert not {unplaced, inactive} & set(marked)


@pytest.mark.parametrize(
    "status, error", [("created", CompetitionPaused), ("paused", CompetitionPaused), ("closing", CompetitionClosing)]
)
def test_refuses_before_writing_anything(status, error, competition, make_participant):
    """The caller catches these inside its transaction, so whatever was written first would be kept."""
    Competition.objects.filter(id=competition.id).update(status=status)
    competition.refresh_from_db()
    participant = make_participant("bot1")

    with pytest.raises(error):
        open_round(competition)

    assert not Round.objects.exists()
    competition.refresh_from_db()
    participant.refresh_from_db()
    assert competition.rounds_this_cycle == 0
    assert participant.division_num == CompetitionParticipation.DEFAULT_DIVISION
    assert participant.participated_in_most_recent_round is False
