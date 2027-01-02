import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from django.test import TestCase
from django.utils import timezone

import numpy as np

from aiarena.core.exceptions import CompetitionPaused, NotEnoughAvailableBots
from aiarena.core.models import (
    ArenaClient,
    Competition,
    CompetitionParticipation,
    Game,
    GameMode,
    Map,
    Match,
    Round,
    User,
)
from aiarena.core.models.bot_race import BotRace
from aiarena.core.services import ladders
from aiarena.core.services.service_implementations._bots import BotsImpl
from aiarena.core.services.service_implementations._competitions import Competitions
from aiarena.core.services.service_implementations._matches import Matches
from aiarena.core.services.service_implementations.internal.match_starter import MatchStarter
from aiarena.core.services.service_implementations.internal.matches import cancel, create
from aiarena.core.services.service_implementations.internal.matchmaking import stochastic
from aiarena.core.services.service_implementations.internal.matchmaking.round_robin import RoundRobin
from aiarena.core.services.service_implementations.internal.matchmaking.rounds import (
    enter_round,
    open_round,
    reopen_period,
    seal_open_rounds,
    update_round_if_completed,
)
from aiarena.core.services.service_implementations.internal.matchmaking.scoring import ScoringParams
from aiarena.core.services.service_implementations.internal.matchmaking.stochastic import (
    Stochastic,
    build_snapshot,
    choose_pair,
)
from aiarena.core.tests.testing_utils import TestingClient, create_bot_for_competition


STOCHASTIC = Competition.Matchmaker.STOCHASTIC
ROUND_ROBIN = Competition.Matchmaker.ROUND_ROBIN

_HISTORIES = json.loads((Path(__file__).parent / "stochastic_parity.json").read_text())["histories"]


def _int_keys(mapping):
    return {int(key): value for key, value in mapping.items()}


class _MatchmakingTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="testuser", email="test@test.com")
        self.arenaclient = ArenaClient.objects.create(trusted=True, owner=self.user)
        self.game_mode = GameMode.objects.create(name="testgamemode", game=Game.objects.create(name="testgame"))
        BotRace.create_all_races()
        self.race = BotRace.objects.first()
        self.competition = self._competition("stochastic")
        self.map = Map.objects.filter(competitions=self.competition).first()
        self.matches = Matches(BotsImpl(), Competitions())
        self.matches.stochastic = Stochastic(rng=np.random.default_rng(0))
        self._bot_count = 0

    def _competition(self, name, matchmaker=STOCHASTIC, **kwargs):
        competition = Competition.objects.create(name=name, game_mode=self.game_mode, matchmaker=matchmaker, **kwargs)
        competition.playable_races.add(self.race)
        competition.open()
        Map.objects.create(name=f"{name}-map", game_mode=self.game_mode).competitions.add(competition)
        return competition

    def _bots(self, n, competition=None):
        bots = []
        for _ in range(n):
            self._bot_count += 1
            bots.append(
                create_bot_for_competition(
                    competition or self.competition, self.user, f"bot{self._bot_count}", "python", self.race
                )
            )
        return bots

    def _period(self, competition=None):
        return Round.objects.create(
            competition=competition or self.competition, matchmaker=STOCHASTIC, accepts_new_matches=True
        )

    def _play(self, round, bot1, bot2, minutes_ago=1, finish=True, **kwargs):
        """A match of the round that started `minutes_ago`, finished (cancelled) unless `finish` is False."""
        match = create(round, Map.objects.filter(competitions=round.competition).first(), bot1, bot2, **kwargs)
        match.started = match.first_started = timezone.now() - timedelta(minutes=minutes_ago)
        match.save()
        if finish:
            cancel(match.id, None)
        return match

    def _next_match(self, competition=None):
        return self.matches.start_next_match_for_competition(self.arenaclient, competition or self.competition)

    @staticmethod
    def _bots_of(match):
        return {match.participant1.bot, match.participant2.bot}


class RoundSealingTests(_MatchmakingTestCase):
    def test_an_open_period_stays_incomplete_until_sealed(self):
        bot1, bot2 = self._bots(2)
        period = self._period()
        self._play(period, bot1, bot2)  # every match of the period has a result

        update_round_if_completed(period)
        period.refresh_from_db()
        self.assertFalse(period.complete)

        seal_open_rounds(self.competition)
        period.refresh_from_db()
        self.assertFalse(period.accepts_new_matches)
        self.assertTrue(period.complete)

    def test_closing_seals_the_period_and_closes_once_its_matches_finish(self):
        bot1, bot2 = self._bots(2)
        period = self._period()
        running = self._play(period, bot1, bot2, finish=False)

        Competitions().start_closing(self.competition)
        period.refresh_from_db()
        self.assertFalse(period.accepts_new_matches)
        self.assertFalse(period.complete)
        self.assertEqual(self.competition.status, "closing")

        cancel(running.id, None)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.status, "closed")

    def test_setting_the_status_to_closing_in_the_admin_form_seals_the_period_too(self):
        bot1, bot2 = self._bots(2)
        period = self._period()
        running = self._play(period, bot1, bot2, finish=False)
        admin = User.objects.create_superuser(username="admin", email="admin@test.com", password="x")
        client = TestingClient(self.client)
        client.login(admin)

        client.set_competition_status(self.competition.id, "closing")
        period.refresh_from_db()
        self.assertFalse(period.accepts_new_matches)

        cancel(running.id, None)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.status, "closed")

    def test_a_result_completes_a_round_sealed_since_its_copy_was_read(self):
        bot1, bot2 = self._bots(2)
        period = self._period()
        self._play(period, bot1, bot2)
        Round.objects.filter(id=period.id).update(accepts_new_matches=False)  # sealed by another request

        update_round_if_completed(period)  # as a result submission would, with its earlier copy

        period.refresh_from_db()
        self.assertTrue(period.complete)

    def test_a_reopened_period_is_incomplete_and_completes_again_when_sealed(self):
        bot1, bot2 = self._bots(2)
        period = self._period()
        self._play(period, bot1, bot2)
        seal_open_rounds(self.competition)
        period.refresh_from_db()
        self.assertTrue(period.complete)

        reopen_period(period)
        period.refresh_from_db()
        self.assertTrue(period.accepts_new_matches)
        self.assertFalse(period.complete)
        self.assertIsNone(period.finished)

        seal_open_rounds(self.competition)
        period.refresh_from_db()
        self.assertTrue(period.complete)

    def test_opening_a_round_keeps_an_admins_edit_made_meanwhile(self):
        Competition.objects.filter(id=self.competition.id).update(matchmaker=ROUND_ROBIN, status="paused")

        open_round(self.competition, STOCHASTIC)  # with a copy from before the edit

        self.competition.refresh_from_db()
        self.assertEqual(self.competition.matchmaker, ROUND_ROBIN)
        self.assertEqual(self.competition.status, "paused")
        self.assertEqual(self.competition.rounds_this_cycle, 1)

    def test_opening_a_round_seals_the_open_period(self):
        first = open_round(self.competition, STOCHASTIC)
        second = open_round(self.competition, STOCHASTIC)

        first.refresh_from_db()
        self.assertFalse(first.accepts_new_matches)
        self.assertTrue(second.accepts_new_matches)
        self.assertEqual(second.matchmaker, STOCHASTIC)

    def test_round_robin_rounds_are_sealed_from_the_start(self):
        competition = self._competition("round-robin", matchmaker=ROUND_ROBIN)
        self._bots(2, competition)

        round = RoundRobin(BotsImpl(), Competitions()).generate_round(competition)

        self.assertFalse(round.accepts_new_matches)
        self.assertEqual(round.matchmaker, ROUND_ROBIN)


class SnapshotTests(_MatchmakingTestCase):
    def _snapshot(self, arenaclient=None, **params):
        return build_snapshot(self.competition, arenaclient or self.arenaclient, ScoringParams(**params))

    def _candidate_ids(self, snapshot):
        return set(snapshot.bot_ids[snapshot.candidates].tolist())

    def test_a_bot_is_busy_while_it_plays_here_or_a_match_elsewhere_holds_its_data(self):
        playing_here, data_held_elsewhere, data_held_by_request, plays_elsewhere, opponent, free = self._bots(6)
        for bot in (playing_here, plays_elsewhere, opponent):  # without bot data
            bot.bot_data_enabled = False
            bot.save()
        other = self._competition("other")
        for bot in (data_held_elsewhere, plays_elsewhere):
            CompetitionParticipation.objects.create(competition=other, bot=bot)
        outsider1, outsider2, outsider3 = self._bots(3, other)
        self._play(self._period(), playing_here, opponent, finish=False)
        other_period = self._period(other)
        self._play(other_period, data_held_elsewhere, outsider1, finish=False)
        self._play(other_period, plays_elsewhere, outsider2, finish=False)
        requested = create(None, self.map, data_held_by_request, outsider3, requested_by=self.user)
        requested.started = timezone.now()
        requested.save()

        snapshot = self._snapshot()

        # A bot without bot data may play in another competition at the same time, as on the round-robin ladder.
        self.assertEqual(self._candidate_ids(snapshot), {plays_elsewhere.id, free.id})

    def test_an_untrusted_client_gets_only_bots_it_may_download(self):
        public1, public2, private = self._bots(3)
        for bot in (public1, public2):
            bot.bot_zip_publicly_downloadable = bot.bot_data_publicly_downloadable = True
            bot.save()
        untrusted = ArenaClient.objects.create(
            trusted=False, owner=self.user, username="untrusted", email="untrusted@test.com"
        )

        self.assertEqual(self._candidate_ids(self._snapshot(untrusted)), {public1.id, public2.id})
        self.assertEqual(self._candidate_ids(self._snapshot()), {public1.id, public2.id, private.id})

    def test_the_fairness_window_counts_the_latest_matches_whatever_their_result(self):
        a, b, c, d = self._bots(4)
        period = self._period()
        self._play(period, a, b, minutes_ago=3)  # outside a window of 2 matches
        self._play(period, a, c, minutes_ago=2)  # cancelled, like every match here
        self._play(period, c, d, minutes_ago=1)

        snapshot = self._snapshot(fairness_window_games=1)  # 1 · 4 bots / 2 = the last 2 matches

        games = dict(zip(snapshot.bot_ids.tolist(), snapshot.window_games.tolist()))
        self.assertEqual(games, {a.id: 1, b.id: 0, c.id: 2, d.id: 1})

    def test_the_fairness_window_reaches_back_past_idle_days(self):
        a, b, c, d = self._bots(4)
        long_ago = timezone.now() - timedelta(days=3)
        old_period = self._period()
        self._play(old_period, a, b, minutes_ago=3 * 24 * 60)
        seal_open_rounds(self.competition)
        Round.objects.filter(id=old_period.id).update(started=long_ago - timedelta(hours=1), finished=long_ago)
        self._play(self._period(), c, d)

        snapshot = self._snapshot(fairness_window_games=1)  # the last 2 matches

        games = dict(zip(snapshot.bot_ids.tolist(), snapshot.window_games.tolist()))
        self.assertEqual(games, {a.id: 1, b.id: 1, c.id: 1, d.id: 1})

    def test_games_since_two_bots_last_met(self):
        a, b, c, d = self._bots(4)
        period = self._period()
        self._play(period, a, c, minutes_ago=2)
        self._play(period, a, b, minutes_ago=1)

        snapshot = self._snapshot()

        position = {bot_id: k for k, bot_id in enumerate(snapshot.bot_ids[snapshot.candidates].tolist())}
        since = snapshot.since
        self.assertEqual(since[position[a.id], position[b.id]], 0)  # their latest match: a rematch
        self.assertEqual(since[position[a.id], position[c.id]], 1)
        self.assertEqual(since[position[a.id], position[d.id]], 2)  # never met: all of a's games
        self.assertEqual(since[position[d.id], position[a.id]], np.inf)  # d has no games


class PrototypeParityTests(_MatchmakingTestCase):
    """
    The snapshot against the matchmaking prototype, which keeps its own books as it dispatches matches
    where a request here rebuilds everything from the database.

    `stochastic_parity.json` holds, under "histories", sequences of matches started and finished as
    the prototype's matchmaker dispatched them, and what it knew afterwards. Each is replayed into
    a competition; the snapshot built from it must say the same, and lead to the same pick.
    """

    def test_the_snapshot_of_a_replayed_history_is_what_the_prototype_knew(self):
        for number, history in enumerate(_HISTORIES):
            with self.subTest(history=number, bots=len(history["bots"])):
                self._replay_and_compare(history)

    def _replay_and_compare(self, history):
        competition = self._competition(f"history-{self._bot_count}")
        # Created in the order of the prototype's ids, so that equal ratings rank the same way by id.
        bots = dict(zip((bot["id"] for bot in history["bots"]), self._bots(len(history["bots"]), competition)))
        prototype_id = {bot.id: key for key, bot in bots.items()}
        for bot in history["bots"]:
            CompetitionParticipation.objects.filter(competition=competition, bot=bots[bot["id"]]).update(elo=bot["elo"])
        period = self._period(competition)
        began = timezone.now() - timedelta(hours=1)
        matches = []
        for second, event in enumerate(history["events"]):
            if "start" in event:
                match = create(period, self.map, bots[event["start"][0]], bots[event["start"][1]])
                match.started = match.first_started = began + timedelta(seconds=second)
                match.save()
                matches.append(match)
            else:
                cancel(matches[event["finish"]].id, None)
        params = ScoringParams(**history["params"])
        expected = history["expected"]

        snapshot = build_snapshot(competition, self.arenaclient, params)

        ids = [prototype_id[bot_id] for bot_id in snapshot.bot_ids.tolist()]
        self.assertEqual(dict(zip(ids, snapshot.ranks.tolist())), _int_keys(expected["ranks"]))
        self.assertEqual(dict(zip(ids, snapshot.window_games.tolist())), _int_keys(expected["window_games"]))
        free = [ids[i] for i in snapshot.candidates.tolist()]
        self.assertEqual(sorted(free), expected["free"])
        position = {bot: k for k, bot in enumerate(free)}
        for bot, opponent, games in expected["since"]:
            self.assertEqual(snapshot.since[position[bot], position[opponent]], games, (bot, opponent))
        pair = choose_pair(snapshot, replace(params, sampling_temperature=0), np.random.default_rng(0))
        if expected["best_pairs"]:
            self.assertIn(sorted(prototype_id[bot_id] for bot_id in pair), expected["best_pairs"])
        else:
            self.assertIsNone(pair)


class DispatchTests(_MatchmakingTestCase):
    def test_starts_a_match_in_todays_period(self):
        self._bots(4)

        first = self._next_match()
        second = self._next_match()

        self.assertIsNotNone(first.started)
        self.assertTrue(first.round.accepts_new_matches)
        self.assertEqual(first.round.matchmaker, STOCHASTIC)
        self.assertEqual(second.round, first.round)

    def test_the_days_first_match_opens_a_period_and_updates_divisions(self):
        bot1, bot2 = self._bots(2)
        day1 = datetime(2026, 12, 3, 22, 0, tzinfo=UTC)
        with mock.patch("django.utils.timezone.now", return_value=day1):
            first = self._next_match()
        cancel(first.id, None)
        self.assertTrue(
            CompetitionParticipation.objects.filter(competition=self.competition, division_num__gte=1).exists()
        )

        with mock.patch("django.utils.timezone.now", return_value=day1 + timedelta(hours=3)):
            second = self._next_match()

        yesterday = Round.objects.get(id=first.round.id)
        self.assertNotEqual(second.round, yesterday)
        self.assertFalse(yesterday.accepts_new_matches)
        self.assertTrue(yesterday.complete)

    def test_a_new_bot_gets_the_bottom_division_with_its_first_match(self):
        (veteran,) = self._bots(1)
        open_round(self.competition, STOCHASTIC)  # places the veteran in a division
        (newcomer,) = self._bots(1)

        match = self._next_match()

        self.assertEqual(self._bots_of(match), {veteran, newcomer})
        newcomer_participation = CompetitionParticipation.objects.get(bot=newcomer)
        self.assertEqual(newcomer_participation.division_num, self.competition.n_divisions)
        self.assertTrue(newcomer_participation.participated_in_most_recent_round)
        self.assertFalse(newcomer_participation.in_placements)  # the competition has no placement matches

    def test_a_bot_that_joined_during_the_last_period_is_in_the_final_standings(self):
        self.competition.rounds_per_cycle = 7
        self.competition.save()
        (veteran,) = self._bots(1)
        open_round(self.competition, STOCHASTIC)
        (newcomer, never_played) = self._bots(2)
        CompetitionParticipation.objects.filter(bot=never_played).update(active=False)
        match = self._next_match()

        Competitions().start_closing(self.competition)
        cancel(match.id, None)

        self.competition.refresh_from_db()
        self.assertEqual(self.competition.status, "closed")
        standings = ladders.get_competition_display_full_rankings(self.competition)
        self.assertEqual({participation.bot for participation in standings}, {veteran, newcomer})

    def test_entering_a_round_keeps_the_division_of_a_bot_that_has_one(self):
        (bot,) = self._bots(1)
        participations = CompetitionParticipation.objects.filter(bot=bot)
        participations.update(division_num=1, in_placements=True, participated_in_most_recent_round=False)
        self.competition.n_divisions = 3

        enter_round(self.competition, [bot])

        participation = participations.get()
        self.assertEqual(participation.division_num, 1)
        self.assertTrue(participation.in_placements)
        self.assertTrue(participation.participated_in_most_recent_round)

    def test_a_rematch_is_blocked_from_three_bots_up(self):
        a, b, c = self._bots(3)
        period = self._period()
        self._play(period, a, b)
        self._play(period, c, a, minutes_ago=5)
        self._play(period, c, b, minutes_ago=4, finish=False)  # c is busy; only a and b are free

        with self.assertRaises(NotEnoughAvailableBots):
            self._next_match()

    def test_two_bots_meet_again(self):
        a, b = self._bots(2)
        self._play(self._period(), a, b)

        match = self._next_match()

        self.assertEqual(self._bots_of(match), {a, b})

    def test_every_bot_plays_one_match_at_a_time(self):
        bots = self._bots(4)
        for bot in bots:  # bots without bot data could otherwise play several matches at once
            bot.bot_data_enabled = False
            bot.save()

        first, second = self._next_match(), self._next_match()

        self.assertEqual(self._bots_of(first) | self._bots_of(second), set(bots))
        with self.assertRaises(NotEnoughAvailableBots):
            self._next_match()

    def test_a_match_that_fails_to_start_leaves_no_match_and_no_period(self):
        self._bots(2)

        with mock.patch.object(MatchStarter, "start", return_value=False):
            with self.assertRaises(NotEnoughAvailableBots):
                self._next_match()

        self.assertFalse(Round.objects.filter(competition=self.competition).exists())
        self.assertFalse(Match.objects.exists())
        self.competition.refresh_from_db()  # as each request does
        self.assertEqual(self.competition.rounds_this_cycle, 0)
        self.assertIsNotNone(self._next_match().started)  # and nothing is in the way of the next request

    def test_a_bot_whose_data_another_competition_took_meanwhile_is_passed_over(self):
        taken, a, b, c = self._bots(4)
        self.competition.sampling_temperature = 0  # always the best pair: one with `taken`, the only bot yet to play
        self.competition.save()
        period = self._period()
        self._play(period, a, b, minutes_ago=3)
        self._play(period, b, c, minutes_ago=2)
        self._play(period, c, a, minutes_ago=1)
        other = self._competition("other")
        outsider = self._bots(1, other)[0]
        real_snapshot = stochastic.build_snapshot
        snapshots = []

        def snapshot_then_take_the_bot(*args, **kwargs):
            snapshot = real_snapshot(*args, **kwargs)
            if not snapshots:  # after the first snapshot only, which still shows the bot as free
                self._play(self._period(other), taken, outsider, finish=False)
            snapshots.append(snapshot)
            return snapshot

        with mock.patch.object(stochastic, "build_snapshot", snapshot_then_take_the_bot):
            match = self._next_match()

        self.assertEqual(len(snapshots), 2)  # the first pick, with `taken`, was given up
        self.assertEqual(self._bots_of(match), {a, b})  # the one pair left that isn't a rematch

    def test_no_period_is_opened_for_a_pick_whose_bot_was_taken(self):
        taken, _ = self._bots(2)
        other = self._competition("other")
        outsider = self._bots(1, other)[0]
        real_snapshot = stochastic.build_snapshot
        picks = []

        def snapshot_then_take_the_bot(*args, **kwargs):
            snapshot = real_snapshot(*args, **kwargs)
            if not picks:  # the first snapshot still shows the bot as free
                self._play(self._period(other), taken, outsider, finish=False)
            picks.append(choose_pair(snapshot, ScoringParams(), np.random.default_rng(0)))
            return snapshot

        with mock.patch.object(stochastic, "build_snapshot", snapshot_then_take_the_bot):
            with self.assertRaises(NotEnoughAvailableBots):
                self._next_match()

        self.assertIsNotNone(picks[0])
        self.assertIsNone(picks[1])
        self.assertFalse(Round.objects.filter(competition=self.competition).exists())
        self.assertEqual(self.competition.rounds_this_cycle, 0)

    def test_the_matchmaker_leaves_starting_the_match_to_its_caller(self):
        self._bots(2)

        match = Stochastic().create_match(self.arenaclient, self.competition)

        match.refresh_from_db()
        self.assertIsNone(match.started)
        self.assertIsNone(match.assigned_to)

    def test_a_paused_competition_starts_no_match_and_opens_no_period(self):
        self._bots(2)
        self.competition.pause()

        with self.assertRaises(CompetitionPaused):
            self._next_match()
        self.assertFalse(Round.objects.filter(competition=self.competition).exists())


class SwitchingTests(_MatchmakingTestCase):
    def test_after_a_switch_to_stochastic_round_robin_leftovers_are_played_first(self):
        a, b, c, d = self._bots(4)
        leftover_round = Round.objects.create(competition=self.competition, matchmaker=ROUND_ROBIN)
        leftover = create(leftover_round, self.map, a, b)

        match = self._next_match()

        self.assertEqual(match.id, leftover.id)
        follow_up = self._next_match()  # nothing left over: the stochastic matchmaker takes over
        self.assertEqual(self._bots_of(follow_up), {c, d})
        self.assertEqual(follow_up.round.matchmaker, STOCHASTIC)

    def test_after_a_switch_back_the_period_is_sealed_and_round_robin_takes_over(self):
        a, b = self._bots(2)
        period = self._period()
        self._play(period, a, b)
        self.competition.matchmaker = ROUND_ROBIN
        self.competition.save()

        match = self._next_match()

        period.refresh_from_db()
        self.assertFalse(period.accepts_new_matches)
        self.assertTrue(period.complete)
        self.assertEqual(match.round.matchmaker, ROUND_ROBIN)
        self.assertFalse(match.round.accepts_new_matches)

    def test_after_switching_away_and_back_within_a_day_the_day_keeps_its_one_period(self):
        self._bots(4)
        self.competition.rounds_per_cycle = 5
        self.competition.save()
        first = self._next_match()
        cancel(first.id, None)
        self.competition.matchmaker = ROUND_ROBIN
        self.competition.save()
        in_round_robin = self._next_match()  # seals and completes the period, and opens a round-robin round
        for match in Match.objects.filter(round=in_round_robin.round):
            cancel(match.id, None)
        self.competition.matchmaker = STOCHASTIC
        self.competition.save()

        again = self._next_match()

        self.assertEqual(again.round, first.round)
        self.assertTrue(again.round.accepts_new_matches)
        self.assertFalse(again.round.complete)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.rounds_this_cycle, 2)  # the period and the round-robin round
