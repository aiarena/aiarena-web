import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core import serializers
from django.core.management import CommandError, call_command
from django.test import TransactionTestCase
from django.utils import timezone

from constance import config

from aiarena.core.management.commands import doglobalfilecleanup
from aiarena.core.models import (
    Bot,
    Competition,
    CompetitionParticipation,
    Match,
    MatchParticipation,
    Result,
    Round,
    User,
)
from aiarena.core.services import ladders
from aiarena.core.tests.test_mixins import MatchReadyMixin


class ManagementCommandTests(MatchReadyMixin, TransactionTestCase):
    """
    Tests for management commands
    """

    def test_cancel_matches(self):
        # freeze competition2, so we can get anticipatable results
        competition1 = Competition.objects.filter(status="open").first()
        competition2 = Competition.objects.exclude(id=competition1.id).get()
        competition2.freeze()

        count = CompetitionParticipation.objects.filter(competition_id=competition1.id, active=True).count()
        expectedMatchCountPerRound = int(count / 2 * (count - 1))

        # test match doesn't exist
        with self.assertRaisesMessage(CommandError, 'Match "12345" does not exist'):
            call_command("cancelmatches", "12345")

        # test match successfully cancelled
        self.client.login(username="staff_user", password="x")
        response = self._post_to_matches()
        match_id = response.data["id"]

        out = StringIO()
        call_command("cancelmatches", match_id, stdout=out)
        self.assertIn(f'Successfully marked match "{match_id}" with MatchCancelled', out.getvalue())

        # test result already exists
        with self.assertRaisesMessage(CommandError, f'A result already exists for match "{match_id}"'):
            call_command("cancelmatches", match_id)

        # test that cancelling the match marks it as started.
        self.assertIsNotNone(Match.objects.get(id=match_id).started)

        response = self._post_to_matches()
        active_match_id = response.data["id"]
        out = StringIO()
        call_command("cancelmatches", "--active", stdout=out)
        self.assertIn(f'Successfully marked match "{active_match_id}" with MatchCancelled', out.getvalue())

        # cancel the rest of the matches.
        # start at 2 because we already cancelled some above
        for x in range(2, expectedMatchCountPerRound):
            response = self._post_to_matches()
            match_id = response.data["id"]

            out = StringIO()
            call_command("cancelmatches", match_id, stdout=out)
            self.assertIn(f'Successfully marked match "{match_id}" with MatchCancelled', out.getvalue())

            # test result already exists
            with self.assertRaisesMessage(CommandError, f'A result already exists for match "{match_id}"'):
                call_command("cancelmatches", match_id)

            # test that cancelling the match marks it as started.
            self.assertIsNotNone(Match.objects.get(id=match_id).started)

        # check that the round was correctly marked as finished
        round = Match.objects.get(id=match_id).round
        self.assertTrue(round.complete)
        self.assertIsNotNone(round.finished)

    def test_doglobalfilecleanup(self):
        NUM_MATCHES = 12
        participants, results = self._generate_files_to_cleanup(NUM_MATCHES)

        out = StringIO()
        call_command("doglobalfilecleanup", stdout=out)
        self.assertIn(
            "Cleaning up result files starting from 30 days into the past...\n"
            "Gathering records to clean...\n"
            "12 records gathered.\n",
            out.getvalue(),
        )
        self.assertIn(
            "Cleaning up match logfiles starting from 30 days into the past...\n"
            "Gathering records to clean...\n"
            f"{NUM_MATCHES * 2} records gathered.\n",
            out.getvalue(),
        )

        # ensure the job doesn't re-clean the same records when run again
        out = StringIO()
        call_command("doglobalfilecleanup", stdout=out)
        self.assertIn(
            "Cleaning up result files starting from 30 days into the past...\n"
            "Gathering records to clean...\n"
            "0 records gathered.\n",
            out.getvalue(),
        )
        self.assertIn(
            "Cleaning up match logfiles starting from 30 days into the past...\n"
            "Gathering records to clean...\n"
            "0 records gathered.\n",
            out.getvalue(),
        )

        self.assertEqual(results.count(), NUM_MATCHES)
        for result in results:
            self.assertFalse(result.replay_file)

        self.assertEqual(participants.count(), NUM_MATCHES * 2)
        for participant in participants:
            self.assertFalse(participant.match_log)

    def _generate_files_to_cleanup(self, num_matches: int):
        self.test_client.login(self.staffUser1)
        # freeze competition2, so we can get anticipatable results
        competition1 = Competition.objects.filter(status="open").first()
        competition2 = Competition.objects.exclude(id=competition1.id).get()
        competition2.freeze()
        # generate some matches so we have replays to delete...
        for x in range(num_matches):  # 12 = two rounds
            response = self._post_to_matches()
            match_id = response.data["id"]
            self._post_to_results(match_id, "Player1Win")
        # double check the replay and log files exist
        results = Result.objects.filter(replay_file__isnull=False)
        self.assertEqual(results.count(), num_matches)
        # after we ensure the arena client log count matches, we can safely just use the above results list
        results_logs = Result.objects.filter(arenaclient_log__isnull=False)
        self.assertEqual(results_logs.count(), num_matches)
        participants = MatchParticipation.objects.filter(match_log__isnull=False)
        self.assertEqual(participants.count(), num_matches * 2)
        # set the created time so they'll be purged
        results.update(created=timezone.now() - timedelta(days=doglobalfilecleanup.Command._DEFAULT_DAYS_LOOKBACK + 1))
        return participants, results

    def test_generatestats(self):
        self._generate_full_data_set()
        out = StringIO()
        call_command("generatestats", stdout=out)
        self.assertIn("Done", out.getvalue())

    def test_generatestats_graphsonly(self):
        self._generate_full_data_set()
        out = StringIO()
        call_command("generatestats", "--graphsonly", stdout=out)
        self.assertIn("Done", out.getvalue())

    def test_generatestats_graphsonly_invalid_call(self):
        self._generate_full_data_set()
        out = StringIO()
        competition_id = Competition.objects.first().id
        with self.assertRaisesMessage(CommandError, "--graphsonly is not valid with --finalize"):
            call_command("generatestats", "--graphsonly", "--competitionid", competition_id, "--finalize", stdout=out)

    def test_finalizecompetition(self):
        def _sort_json(json_str: str):
            json_list = json.loads(json_str)
            return sorted(json_list, key=lambda x: x["pk"])

        self._generate_full_data_set()

        for competition in Competition.objects.all():
            call_command("generatestats", "--competitionid", competition.id, "--finalize")

        for competition in Competition.objects.all():
            with self.assertRaisesMessage(
                CommandError,
                f"Competition {competition.id} is not closed! It must be closed before it can be finalized.",
            ):
                out = StringIO()
                call_command("finalizecompetition", "--competitionid", competition.id, stdout=out)

            # The front end uses get_competition_last_round_participants for displaying a closed competition's rankings
            # so here we test that the displayed ranks don't change after finalization
            pre_finalization_ranks = serializers.serialize(
                "json", ladders.get_competition_last_round_participants(competition)
            )

            # fake competition closure
            competition.status = "closed"
            competition.save()

            out = StringIO()
            call_command("finalizecompetition", "--competitionid", competition.id, stdout=out)
            self.assertIn(f"Competition {competition.id} has been finalized.", out.getvalue())

            post_finalization_ranks = serializers.serialize(
                "json", ladders.get_competition_last_round_participants(competition)
            )
            self.assertEqual(pre_finalization_ranks, post_finalization_ranks)

            out = StringIO()
            call_command("finalizecompetition", "--competitionid", competition.id, stdout=out)
            self.assertIn(f"WARNING: Competition {competition.id} is already finalized. Skipping...", out.getvalue())

    def test_deletecompetition_nonexistent(self):
        with self.assertRaisesMessage(CommandError, "Competition with id 999999 does not exist."):
            call_command("deletecompetition", "999999")

    def test_deletecompetition_refused_when_deletion_not_allowed(self):
        participants, results = self._generate_files_to_cleanup(6)
        competition = Competition.objects.get(name="Competition 1")
        replay_file = results.first().replay_file

        with self.assertRaisesMessage(CommandError, "does not allow deletion"):
            call_command("deletecompetition", competition.id, "--noinput")

        # nothing should have been touched, including storage files
        self.assertTrue(Competition.objects.filter(id=competition.id).exists())
        self.assertTrue(Round.objects.filter(competition_id=competition.id).exists())
        self.assertTrue(replay_file.storage.exists(replay_file.name))

    def test_deletecompetition_cancelled_when_confirmation_does_not_match(self):
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()

        out = StringIO()
        with mock.patch("builtins.input", return_value="not the competition name"):
            call_command("deletecompetition", competition.id, stdout=out)

        self.assertIn("Deletion cancelled.", out.getvalue())
        self.assertTrue(Competition.objects.filter(id=competition.id).exists())

    def test_deletecompetition(self):
        NUM_MATCHES = 6  # one full round for the 4 active bots in this fixture (see _generate_files_to_cleanup)
        participants, results = self._generate_files_to_cleanup(NUM_MATCHES)
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()

        # capture file references before deletion, since the rows won't exist afterwards to look them up again
        replay_file = results.first().replay_file
        arenaclient_log = results.first().arenaclient_log
        match_log = participants.first().match_log
        self.assertTrue(replay_file.storage.exists(replay_file.name))
        self.assertTrue(arenaclient_log.storage.exists(arenaclient_log.name))
        self.assertTrue(match_log.storage.exists(match_log.name))

        out = StringIO()
        with mock.patch("builtins.input", return_value=competition.name):
            call_command("deletecompetition", competition.id, stdout=out)

        self.assertIn(f"Competition {competition.id} (Competition 1) deleted.", out.getvalue())

        self.assertFalse(Competition.objects.filter(id=competition.id).exists())
        self.assertFalse(Round.objects.filter(competition_id=competition.id).exists())
        self.assertFalse(Match.objects.filter(round__competition_id=competition.id).exists())
        self.assertFalse(CompetitionParticipation.objects.filter(competition_id=competition.id).exists())

        # the replay, arena client log and match log files should have been removed from storage too
        self.assertFalse(replay_file.storage.exists(replay_file.name))
        self.assertFalse(arenaclient_log.storage.exists(arenaclient_log.name))
        self.assertFalse(match_log.storage.exists(match_log.name))

    def test_deletecompetition_noinput(self):
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()

        out = StringIO()
        call_command("deletecompetition", competition.id, "--noinput", stdout=out)

        self.assertIn(f"Competition {competition.id} (Competition 1) deleted.", out.getvalue())
        self.assertFalse(Competition.objects.filter(id=competition.id).exists())

    def _report_orphaned_match_files(self, *args):
        out = StringIO()
        call_command("reportorphanedmatchfiles", *args, stdout=out)
        return out.getvalue()

    def test_reportorphanedmatchfiles(self):
        participants, results = self._generate_files_to_cleanup(6)
        result, participant = results.first(), participants.first()
        orphans = [result.replay_file, result.arenaclient_log, participant.match_log]
        kept = results.last().replay_file

        # every uploaded file is found, and none are orphaned while their rows refer to them
        output = self._report_orphaned_match_files("--min-age-minutes=0")
        self.assertEqual(output.count("In storage:              6 files"), 2)
        self.assertEqual(output.count("In storage:              12 files"), 1)
        self.assertIn("Total orphaned: 0 files", output)

        Result.objects.filter(id=result.id).update(replay_file="", arenaclient_log=None)
        MatchParticipation.objects.filter(id=participant.id).update(match_log="")

        output = self._report_orphaned_match_files("--min-age-minutes=0", "--verbose")
        self.assertIn("Total orphaned: 3 files", output)
        for file in orphans:
            self.assertIn(f"Orphaned: {file.name}\n", output)
        self.assertNotIn(kept.name, output)

        # it only reports
        for file in [*orphans, kept]:
            self.assertTrue(file.storage.exists(file.name))

        # recent files might belong to an upload that hasn't been committed yet
        self.assertIn("Total orphaned: 0 files", self._report_orphaned_match_files())

    def test_generatestats_competition(self):
        self._generate_full_data_set()
        out = StringIO()
        for competition in Competition.objects.all():
            call_command("generatestats", "--competitionid", competition.id, stdout=out)
        self.assertIn("Done", out.getvalue())

    def test_generatestats_competition_finalize(self):
        self._generate_full_data_set()
        for competition in Competition.objects.all():
            out = StringIO()
            call_command("generatestats", "--competitionid", competition.id, "--finalize", stdout=out)
            self.assertIn("Done", out.getvalue())

        # these should all fail
        for competition in Competition.objects.all():
            out = StringIO()
            call_command("generatestats", "--competitionid", competition.id, stdout=out)
            self.assertIn("WARNING: Skipping competition", out.getvalue())

        for competition in Competition.objects.all():
            out = StringIO()
            call_command("generatestats", "--competitionid", competition.id, "--finalize", stdout=out)
            self.assertIn("WARNING: Skipping competition", out.getvalue())

    def test_generatestats_finalize_invalid(self):
        with self.assertRaisesMessage(CommandError, "--finalize is only valid with --competitionid"):
            call_command("generatestats", "--finalize")

        with self.assertRaisesMessage(CommandError, "--finalize is only valid with --competitionid"):
            call_command("generatestats", "--allcompetitions", "--finalize")

    def test_generatestats_bot(self):
        self._generate_full_data_set()
        out = StringIO()
        for bot in Bot.objects.all():
            call_command("generatestats", "--botid", bot.id, stdout=out)
        self.assertIn("Done", out.getvalue())

    def test_seed(self):
        out = StringIO()
        call_command("seed", stdout=out)
        self.assertIn('Done. User logins have a password of "x".', out.getvalue())

    def test_seed_integration_tests(self):
        out = StringIO()
        call_command("seed_integration_tests", stdout=out)
        self.assertIn('Done. User logins have a password of "x".', out.getvalue())

    def test_check_bot_hashes(self):
        call_command("checkbothashes")

    def test_repair_bot_hashes(self):
        call_command("repairbothashes")

    def test_timeout_overtime_matches(self):
        self.test_client.login(User.objects.get(username="arenaclient1"))

        response = self.client.post("/api/arenaclient/matches/")
        self.assertEqual(response.status_code, 201)

        # save the match for modification
        match1 = Match.objects.get(id=response.data["id"])

        # set the created time back into the past long enough for it to cause a time out
        match1.first_started = timezone.now() - (config.TIMEOUT_MATCHES_AFTER + timedelta(hours=1))
        match1.save()

        # this should trigger the bots to be forced out of the match
        call_command("timeoutovertimematches")

        # confirm a result was registered
        match1.refresh_from_db()
        self.assertTrue(match1.result is not None)
