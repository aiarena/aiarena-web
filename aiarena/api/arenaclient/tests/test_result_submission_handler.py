from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

import pytest

from aiarena.api.arenaclient.common.result_submission_handler import process_competition_result
from aiarena.core.models import CompetitionParticipation, Match, MatchParticipation, Result, Round
from aiarena.core.services.service_implementations.internal.matchmaking.rounds import open_round


@pytest.fixture
def started_match(
    db, map, competition, bot, other_bot, competition_participation_user, competition_participation_other_user
):
    """A running ladder match in the lower of two divisions."""
    competition.n_divisions = 2
    competition.save()
    competition.open()
    CompetitionParticipation.objects.update(participated_in_most_recent_round=True, division_num=2)
    match = Match.objects.create(map=map, round=Round.objects.create(competition=competition), started=timezone.now())
    MatchParticipation.objects.create(match=match, participant_number=1, bot=bot)
    MatchParticipation.objects.create(match=match, participant_number=2, bot=other_bot)
    return match


@pytest.mark.parametrize("result_type", ["Player1Win", "Player2Win", "Tie"])
def test_processing_a_result_saves_only_the_rating_and_statistics(
    result_type, started_match, competition, competition_participation_user, competition_participation_other_user
):
    """Processing a result must leave the participants' other fields alone: they can have changed
    since the result read the participants, for example because a round opened."""
    playing, leaving = competition_participation_user, competition_participation_other_user
    result = Result(type=result_type, game_steps=1000, replay_file=SimpleUploadedFile("replay.SC2Replay", b"replay"))
    result.match = started_match
    result.save()
    started_match.result = result
    started_match.save()

    # The result reads the participants once and keeps them, so from here on its copies are out of date
    assert result.get_competition_participants == (playing, leaving)
    CompetitionParticipation.objects.filter(id=leaving.id).update(active=False)
    open_round(competition)

    process_competition_result(result, started_match.participant1, started_match.participant2)

    playing.refresh_from_db()
    leaving.refresh_from_db()
    # With one bot left, the new round merged the divisions, and the bot that left isn't part of it
    assert playing.division_num == 1
    assert leaving.active is False
    assert leaving.participated_in_most_recent_round is False

    # The result itself was still recorded
    assert playing.elo == started_match.participant1.resultant_elo
    assert leaving.elo == started_match.participant2.resultant_elo
    for participation, win_type, loss_type in [
        (playing, "Player1Win", "Player2Win"),
        (leaving, "Player2Win", "Player1Win"),
    ]:
        assert participation.match_count == 1
        assert participation.win_count == (result_type == win_type)
        assert participation.loss_count == (result_type == loss_type)
        assert participation.tie_count == (result_type == "Tie")
        assert participation.win_perc == (100 if result_type == win_type else 0)
        assert participation.highest_elo == participation.elo
