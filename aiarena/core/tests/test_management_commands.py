import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core import serializers
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TransactionTestCase
from django.utils import timezone

from constance import config

from aiarena.core.management.commands import deletecompetition, doglobalfilecleanup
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
from aiarena.core.storage import bulk_delete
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

    def test_deletecompetition_deletes_graphs(self):
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()
        other_competition = Competition.objects.exclude(id=competition.id).first()

        def save_graphs(participation):
            graphs = [
                participation.elo_graph,
                participation.elo_graph_update_plot,
                participation.winrate_vs_duration_graph,
            ]
            for graph in graphs:
                graph.save("graph.png", ContentFile(b"x"), save=False)
            participation.save()
            return [(graph.storage, graph.name) for graph in graphs]

        deleted = [file for p in competition.participations.all() for file in save_graphs(p)]
        kept = save_graphs(other_competition.participations.first())
        self.assertTrue(deleted)

        call_command("deletecompetition", competition.id, "--noinput", stdout=StringIO())

        for storage, name in deleted:
            self.assertFalse(storage.exists(name))
        for storage, name in kept:
            self.assertTrue(storage.exists(name))

    def _assert_deletecompetition_recovers_from(self, failure_patch, rounds_deleted_before_failure):
        """Run deletecompetition with a failure part-way through, then check a re-run finishes the job."""
        participants, results = self._generate_files_to_cleanup(12)  # two rounds
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()
        rounds = Round.objects.filter(competition_id=competition.id)
        round_count = rounds.count()
        result_ids = [r.id for r in results]
        files = [f for r in results for f in (r.replay_file, r.arenaclient_log)] + [p.match_log for p in participants]
        files = [(f.storage, f.name) for f in files]

        with failure_patch, self.assertRaisesMessage(RuntimeError, "simulated failure"):
            call_command("deletecompetition", competition.id, "--noinput", stdout=StringIO())

        self.assertTrue(Competition.objects.filter(id=competition.id).exists())
        self.assertEqual(rounds.count(), round_count - rounds_deleted_before_failure)
        # any file that is still in storage must still have a row pointing to it, or a re-run couldn't find it
        referenced = {
            *Result.objects.values_list("replay_file", flat=True),
            *Result.objects.values_list("arenaclient_log", flat=True),
            *MatchParticipation.objects.values_list("match_log", flat=True),
        }
        for storage, name in files:
            self.assertTrue(name in referenced or not storage.exists(name))

        call_command("deletecompetition", competition.id, "--noinput", stdout=StringIO())

        self.assertFalse(Competition.objects.filter(id=competition.id).exists())
        self.assertFalse(rounds.exists())
        self.assertFalse(Result.objects.filter(id__in=result_ids).exists())
        for storage, name in files:
            self.assertFalse(storage.exists(name))

    def test_deletecompetition_rerun_after_failure_deleting_files(self):
        calls = 0

        def fail_on_second_kind_of_file(storage, names):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("simulated failure")
            bulk_delete(storage, names)

        self._assert_deletecompetition_recovers_from(
            mock.patch.object(deletecompetition, "bulk_delete", fail_on_second_kind_of_file),
            rounds_deleted_before_failure=0,
        )

    def test_deletecompetition_rerun_only_deletes_remaining_files(self):
        participants, _ = self._generate_files_to_cleanup(6)
        competition = Competition.objects.get(name="Competition 1")
        competition.deletion_allowed = True
        competition.save()
        match_logs = {p.match_log.name for p in participants}
        self.assertEqual(len(match_logs), 12)
        attempts = []
        fail = True

        def fail_on_third_match_log_batch(storage, names):
            if match_logs.issuperset(names):
                if fail and len(attempts) == 2:
                    raise RuntimeError("simulated failure")
                attempts.append(set(names))
            bulk_delete(storage, names)

        with (
            mock.patch.object(deletecompetition, "FILE_BATCH_SIZE", 5),
            mock.patch.object(deletecompetition, "bulk_delete", fail_on_third_match_log_batch),
        ):
            with self.assertRaisesMessage(RuntimeError, "simulated failure"):
                call_command("deletecompetition", competition.id, "--noinput", stdout=StringIO())
            deleted_first_run = set().union(*attempts)
            self.assertEqual(len(deleted_first_run), 10)

            fail = False
            attempts.clear()
            out = StringIO()
            call_command("deletecompetition", competition.id, "--noinput", stdout=out)

        self.assertEqual(attempts, [match_logs - deleted_first_run])
        self.assertIn("Match logs: deleted 2/2", out.getvalue())
        self.assertNotIn("Replay files: deleted", out.getvalue())
        self.assertFalse(Competition.objects.filter(id=competition.id).exists())

    def test_deletecompetition_rerun_after_failure_deleting_rounds(self):
        calls = 0
        real_atomic = deletecompetition.transaction.atomic

        def fail_on_second_round():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("simulated failure")
            return real_atomic()

        # replace the command's own reference, as Django uses transaction.atomic internally too
        self._assert_deletecompetition_recovers_from(
            mock.patch.object(deletecompetition, "transaction", mock.Mock(atomic=fail_on_second_round)),
            rounds_deleted_before_failure=1,
        )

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
