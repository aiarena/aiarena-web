import json
from io import BytesIO, StringIO

from django.core import serializers
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TransactionTestCase
from django.utils import timezone

from aiarena.core.models import (
    Bot,
    CompetitionBotMapStats,
    CompetitionBotMatchupStats,
    CompetitionParticipation,
    Match,
    MatchParticipation,
    Result,
    Round,
)
from aiarena.core.services import bot_statistics
from aiarena.core.services.service_implementations.internal.statistics.elo_graphs_generator import EloGraphsGenerator
from aiarena.core.tests.test_mixins import FullDataSetMixin


class BotStatisticsTestCase(FullDataSetMixin, TransactionTestCase):
    def setUp(self):
        super().setUp()
        call_command("generatestats")

    def test_bot_stats_update_verses_recalculation(self):
        # At this point, the stats should have already been updated with
        # the match activity generated in FullDataSetMixin

        update_stats_json = dict()

        global_stats = json.loads(serializers.serialize("json", CompetitionParticipation.objects.order_by("id")))
        for global_stat in global_stats:
            del global_stat["fields"]["elo_graph"]
            del global_stat["fields"]["elo_graph_update_plot"]
            del global_stat["fields"]["winrate_vs_duration_graph"]
        update_stats_json["global_stats"] = json.dumps(global_stats)

        matchup_stats = list(CompetitionBotMatchupStats.objects.order_by("bot", "opponent").values())
        for matchup_stat in matchup_stats:
            # these won't match, so remove them
            del matchup_stat["id"]
            del matchup_stat["updated"]
        update_stats_json["matchup_stats"] = json.dumps(matchup_stats)

        map_stats = list(CompetitionBotMapStats.objects.order_by("bot", "map").values())
        for map_stat in map_stats:
            # these won't match, so remove them
            del map_stat["id"]
            del map_stat["updated"]
        update_stats_json["map_stats"] = json.dumps(map_stats)

        out = StringIO()
        call_command("generatestats", "--allcompetitions", stdout=out)
        self.assertIn("Done", out.getvalue())

        recalc_stats_json = dict()
        global_stats = json.loads(serializers.serialize("json", CompetitionParticipation.objects.order_by("id")))
        for global_stat in global_stats:
            del global_stat["fields"]["elo_graph"]
            del global_stat["fields"]["elo_graph_update_plot"]
            del global_stat["fields"]["winrate_vs_duration_graph"]
        recalc_stats_json["global_stats"] = json.dumps(global_stats)

        matchup_stats = list(CompetitionBotMatchupStats.objects.order_by("bot", "opponent").values())
        for matchup_stat in matchup_stats:
            # these won't match, so remove them
            del matchup_stat["id"]
            del matchup_stat["updated"]
        recalc_stats_json["matchup_stats"] = json.dumps(matchup_stats)

        map_stats = list(CompetitionBotMapStats.objects.order_by("bot", "map").values())
        for map_stat in map_stats:
            # these won't match, so remove them
            del map_stat["id"]
            del map_stat["updated"]
        recalc_stats_json["map_stats"] = json.dumps(map_stats)

        self.assertEqual(update_stats_json, recalc_stats_json)


def test_recalculating_saves_only_the_statistics_graphs_and_slug(
    map, competition, bot, other_bot, competition_participation_user, competition_participation_other_user, monkeypatch
):
    """`generatestats` reads all participants up front and saves them one by one, so by the time it gets to
    one, its other fields can have changed."""
    match = Match.objects.create(map=map, round=Round.objects.create(competition=competition), started=timezone.now())
    MatchParticipation.objects.create(match=match, participant_number=1, bot=bot, result="win", resultant_elo=1650)
    MatchParticipation.objects.create(
        match=match, participant_number=2, bot=other_bot, result="loss", resultant_elo=1550
    )
    result = Result(type="Player1Win", game_steps=1, replay_file=SimpleUploadedFile("replay.SC2Replay", b"replay"))
    result.match = match
    result.save()
    match.result = result
    match.save()
    monkeypatch.setattr(EloGraphsGenerator, "generate", lambda self: [BytesIO(b"graph") for _ in range(3)])

    read_earlier = CompetitionParticipation.objects.get(id=competition_participation_user.id)
    changed_since = {
        "elo": 1700,
        "division_num": 2,
        "in_placements": False,
        "participated_in_most_recent_round": True,
        "active": False,
    }
    CompetitionParticipation.objects.filter(id=read_earlier.id).update(**changed_since)
    Bot.objects.filter(id=bot.id).update(name="Renamed")

    bot_statistics.recalculate_stats(read_earlier)

    saved = CompetitionParticipation.objects.get(id=read_earlier.id)
    assert {field: getattr(saved, field) for field in changed_since} == changed_since
    assert (saved.match_count, saved.win_count, saved.win_perc, saved.highest_elo) == (1, 1, 100, 1650)
    assert saved.elo_graph and saved.elo_graph_update_plot and saved.winrate_vs_duration_graph
    assert saved.slug.startswith("renamed-")
