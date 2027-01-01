from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

import pytest

from aiarena.api.arenaclient.common.result_submission_handler import process_competition_result
from aiarena.core.models import CompetitionParticipation, Match, MatchParticipation, Result, Round


@pytest.fixture
def started_match(
    db, map, competition, bot, other_bot, competition_participation_user, competition_participation_other_user
):
    """A running ladder match whose participants both played in the most recent round."""
    CompetitionParticipation.objects.update(participated_in_most_recent_round=True, division_num=1)
    match = Match.objects.create(map=map, round=Round.objects.create(competition=competition), started=timezone.now())
    MatchParticipation.objects.create(match=match, participant_number=1, bot=bot)
    MatchParticipation.objects.create(match=match, participant_number=2, bot=other_bot)
    return match


@pytest.mark.parametrize("result_type", ["Player1Win", "Player2Win", "Tie"])
def test_result_keeps_what_a_round_opening_meanwhile_wrote(
    result_type, started_match, competition_participation_user, monkeypatch, settings, tmp_path
):
    """A round that opens after the submission has read the participants, but before it saves them,
    must not have its division and most-recent-round changes undone."""
    settings.MEDIA_ROOT = tmp_path
    result = Result(type=result_type, game_steps=1000, replay_file=SimpleUploadedFile("replay.SC2Replay", b"replay"))
    result.match = started_match
    result.save()
    started_match.result = result
    started_match.save()

    adjust_elo = Result.adjust_elo

    def open_round_then_adjust_elo(self):
        # The participants are already loaded here, for their initial ratings
        CompetitionParticipation.objects.filter(id=competition_participation_user.id).update(
            participated_in_most_recent_round=False, division_num=2
        )
        adjust_elo(self)

    monkeypatch.setattr(Result, "adjust_elo", open_round_then_adjust_elo)

    process_competition_result(result, started_match.participant1, started_match.participant2)

    participation = CompetitionParticipation.objects.get(id=competition_participation_user.id)
    assert participation.participated_in_most_recent_round is False
    assert participation.division_num == 2

    # The result itself was still recorded
    match_participation = started_match.participant1
    assert participation.elo == match_participation.resultant_elo
    assert participation.match_count == 1
    assert participation.win_count == (result_type == "Player1Win")
    assert participation.loss_count == (result_type == "Player2Win")
    assert participation.tie_count == (result_type == "Tie")
    assert participation.win_perc == (100 if result_type == "Player1Win" else 0)
    assert participation.highest_elo == participation.elo
