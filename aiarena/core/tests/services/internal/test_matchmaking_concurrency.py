"""
What matchmaking does when two things happen at once, with real transactions in separate threads.

Each test holds one transaction open at a chosen point and checks that the other waits for it,
then that both end in a consistent state.
"""

import threading
from unittest import mock

from django.core.cache import cache
from django.db import connections, transaction
from django.test import Client, TransactionTestCase
from django.utils import timezone

from aiarena.api.arenaclient.common.ac_coordinator import ACCoordinator
from aiarena.core.models import ArenaClient, Bot, Competition, Game, GameMode, Map, Match, Round, User
from aiarena.core.models.bot_race import BotRace
from aiarena.core.services import competitions
from aiarena.core.services.service_implementations.internal.matches import cancel, create
from aiarena.core.services.service_implementations.internal.matchmaking import stochastic
from aiarena.core.services.service_implementations.internal.matchmaking.rounds import seal_open_rounds
from aiarena.core.tests.testing_utils import TestingClient, create_bot_for_competition


# Long enough for a thread that isn't blocked to finish, short enough not to slow the suite.
_BLOCKED_FOR = 1.0
_TIMEOUT = 20


class _Thread(threading.Thread):
    """Runs `work` on its own database connection, keeping what it returned or raised."""

    def __init__(self, work):
        super().__init__(daemon=True)
        self.work = work
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.work()
        except Exception as e:
            self.error = e
        finally:
            connections.close_all()

    def finish(self):
        self.join(_TIMEOUT)
        assert not self.is_alive(), "the thread is still blocked"
        if self.error is not None:
            raise self.error
        return self.result


class _ConcurrencyTestCase(TransactionTestCase):
    def setUp(self):
        cache.clear()  # the coordinator caches the competitions' priority order
        self.user = User.objects.create(username="testuser", email="test@test.com")
        self.arenaclients = [
            ArenaClient.objects.create(trusted=True, owner=self.user, username=f"ac{i}", email=f"ac{i}@test.com")
            for i in range(2)
        ]
        game_mode = GameMode.objects.create(name="testgamemode", game=Game.objects.create(name="testgame"))
        BotRace.create_all_races()
        race = BotRace.objects.first()
        self.competition = Competition.objects.create(
            name="stochastic", game_mode=game_mode, matchmaker=Competition.Matchmaker.STOCHASTIC
        )
        self.competition.playable_races.add(race)
        self.competition.open()
        self.map = Map.objects.create(name="map", game_mode=game_mode)
        self.map.competitions.add(self.competition)
        self.bots = [
            create_bot_for_competition(self.competition, self.user, f"bot{i}", "python", race) for i in range(4)
        ]

    def _running_match_in_an_open_period(self):
        period = Round.objects.create(
            competition=self.competition, matchmaker=Competition.Matchmaker.STOCHASTIC, accepts_new_matches=True
        )
        match = create(period, self.map, self.bots[0], self.bots[1])
        match.started = match.first_started = timezone.now()
        match.save()
        return period, match


class ConcurrentRequestTests(_ConcurrencyTestCase):
    def test_requests_for_one_competition_take_turns(self):
        first_has_its_snapshot, let_first_continue = threading.Event(), threading.Event()
        real_snapshot = stochastic.build_snapshot
        held = []

        def snapshot_and_hold_the_first(*args, **kwargs):
            snapshot = real_snapshot(*args, **kwargs)
            if not held:  # the first request stops here, having seen every bot free
                held.append(True)
                first_has_its_snapshot.set()
                let_first_continue.wait(_TIMEOUT)
            return snapshot

        with mock.patch.object(stochastic, "build_snapshot", snapshot_and_hold_the_first):
            first = _Thread(lambda: ACCoordinator.next_competition_match(self.arenaclients[0]))
            first.start()
            self.assertTrue(first_has_its_snapshot.wait(_TIMEOUT))
            second = _Thread(lambda: ACCoordinator.next_competition_match(self.arenaclients[1]))
            second.start()

            second.join(_BLOCKED_FOR)
            self.assertTrue(second.is_alive(), "the second request didn't wait for the first")
            let_first_continue.set()
            matches = [first.finish(), second.finish()]

        # The second request saw the first one's match: no bot is in both, and the day has one period.
        bots = [p.bot_id for match in matches for p in match.matchparticipation_set.all()]
        self.assertEqual(sorted(bots), sorted(bot.id for bot in self.bots))
        self.assertEqual(Round.objects.filter(competition=self.competition).count(), 1)


class SealingAndResultsTests(_ConcurrencyTestCase):
    def test_sealing_waits_for_a_result_being_submitted_and_then_completes_the_round(self):
        period, match = self._running_match_in_an_open_period()
        result_written, let_result_commit = threading.Event(), threading.Event()

        def submit_result():
            with transaction.atomic():
                cancel(match.id, None)  # gives the match a result, and sees the period still open
                result_written.set()
                let_result_commit.wait(_TIMEOUT)

        def seal():
            with transaction.atomic():
                seal_open_rounds(self.competition)

        result = _Thread(submit_result)
        result.start()
        self.assertTrue(result_written.wait(_TIMEOUT))
        sealing = _Thread(seal)
        sealing.start()

        sealing.join(_BLOCKED_FOR)
        self.assertTrue(sealing.is_alive(), "sealing didn't wait for the result")
        let_result_commit.set()
        result.finish()
        sealing.finish()

        period.refresh_from_db()
        self.assertTrue(period.complete)

    def test_a_result_submitted_while_its_round_is_sealed_completes_the_round(self):
        period, match = self._running_match_in_an_open_period()
        sealed, let_sealing_commit = threading.Event(), threading.Event()

        def seal():
            with transaction.atomic():
                seal_open_rounds(self.competition)  # the match has no result yet: sealed, but not complete
                sealed.set()
                let_sealing_commit.wait(_TIMEOUT)

        sealing = _Thread(seal)
        sealing.start()
        self.assertTrue(sealed.wait(_TIMEOUT))
        result = _Thread(lambda: cancel(match.id, None))
        result.start()

        result.join(_BLOCKED_FOR)
        self.assertTrue(result.is_alive(), "the result didn't wait for the sealing")
        let_sealing_commit.set()
        sealing.finish()
        result.finish()

        period.refresh_from_db()
        self.assertTrue(period.complete)
        self.assertEqual(Match.objects.filter(round=period, result=None).count(), 0)


class LockOrderTests(_ConcurrencyTestCase):
    """Two things that lock the same rows must take them in the same order, or Postgres aborts one of them."""

    def _close_in_the_admin(self):
        admin = User.objects.create_superuser(username="admin", email="admin@test.com", password="x")
        client = TestingClient(Client())
        client.login(admin)
        return lambda: client.close_competition(self.competition.id)

    def test_closing_in_the_admin_waits_for_a_request_that_opens_a_round(self):
        close = self._close_in_the_admin()
        request_has_its_snapshot, let_request_continue = threading.Event(), threading.Event()
        real_snapshot = stochastic.build_snapshot

        def snapshot_and_hold(*args, **kwargs):
            request_has_its_snapshot.set()  # the request holds the matchmaking lock, and has yet to open the round
            let_request_continue.wait(_TIMEOUT)
            return real_snapshot(*args, **kwargs)

        with mock.patch.object(stochastic, "build_snapshot", snapshot_and_hold):
            request = _Thread(lambda: ACCoordinator.next_competition_match(self.arenaclients[0]))
            request.start()
            self.assertTrue(request_has_its_snapshot.wait(_TIMEOUT))
            closing = _Thread(close)
            closing.start()

            closing.join(_BLOCKED_FOR)
            self.assertTrue(closing.is_alive(), "closing didn't wait for the request")
            let_request_continue.set()
            match = request.finish()
            closing.finish()

        self.assertIsNotNone(match)
        match.round.refresh_from_db()
        self.assertFalse(match.round.accepts_new_matches)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.status, "closing")

    def test_a_switch_back_to_round_robin_waits_for_a_result_being_submitted(self):
        period, match = self._running_match_in_an_open_period()
        Competition.objects.filter(id=self.competition.id).update(matchmaker=Competition.Matchmaker.ROUND_ROBIN)
        bot_saved, let_submission_continue = threading.Event(), threading.Event()

        def submit_result():
            # As a result submission does: the bot's data first, the match last
            with transaction.atomic():
                Bot.objects.filter(id=self.bots[0].id).update(bot_data_md5hash="new")
                bot_saved.set()
                let_submission_continue.wait(_TIMEOUT)
                cancel(match.id, None)

        submission = _Thread(submit_result)
        submission.start()
        self.assertTrue(bot_saved.wait(_TIMEOUT))
        request = _Thread(lambda: ACCoordinator.next_competition_match(self.arenaclients[0]))
        request.start()

        request.join(_BLOCKED_FOR)
        self.assertTrue(request.is_alive(), "the request didn't wait for the submission")
        let_submission_continue.set()
        submission.finish()
        next_match = request.finish()

        period.refresh_from_db()
        self.assertTrue(period.complete)
        self.assertEqual(next_match.round.matchmaker, Competition.Matchmaker.ROUND_ROBIN)

    def test_a_competition_without_a_match_to_start_is_unlocked_within_the_callers_transaction(self):
        self.competition.pause()

        def lock_matchmaking():
            with transaction.atomic():
                return competitions.lock_matchmaking(self.competition.id)

        with transaction.atomic():  # as around a GraphQL mutation
            self.assertIsNone(ACCoordinator.next_competition_match(self.arenaclients[0]))
            other = _Thread(lock_matchmaking)
            other.start()
            self.assertEqual(other.finish(), self.competition)
