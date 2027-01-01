"""
The stochastic matchmaker: whenever an arena client asks for a match, score every pair of the
competition's free bots on skill, fairness and opponent variety, and sample a pair, favouring high
scores. There is no schedule; each match is created when it is picked, attached to the competition's
period for the day, and left to the caller to start.
"""

import logging
import random
from dataclasses import dataclass
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

import numpy as np

from aiarena.core.exceptions import CompetitionClosing, CompetitionPaused, NoMaps, NotEnoughAvailableBots
from aiarena.core.models import (
    ArenaClient,
    Bot,
    Competition,
    CompetitionParticipation,
    Map,
    Match,
    MatchParticipation,
    Round,
)

from ..match_starter import running_participations
from ..matches import create
from .rounds import enter_round, open_round, reopen_period
from .scoring import ScoringParams, sample, score_components


logger = logging.getLogger(__name__)

# How far back the variety term looks, in multiples of its memory: beyond five, a past match-up
# has been all but forgotten.
_HISTORY_MEMORIES = 5
# Only to bound the history query. An active bot plays its history's games in far less time than this.
_HISTORY_MAX_AGE = timedelta(days=28)
# The time span first searched for the matches of the fairness window, and the factor it widens by
# while it holds too few. A competition in play fills its window well within the first.
_WINDOW_SEARCH_START = timedelta(days=1)
_WINDOW_SEARCH_GROWTH = 8
# Pairs to try when a picked bot turns out to be taken, which only a race with another competition for
# the same bot can cause.
_PICK_ATTEMPTS = 3


@dataclass
class Snapshot:
    """What the matchmaker knows about a competition at the moment of a request."""

    bot_ids: np.ndarray
    """The competition's active bots."""
    ranks: np.ndarray
    """Each bot's rank by rating, best first."""
    window_games: np.ndarray
    """Each bot's matches among the competition's most recent ones, finished or running."""
    candidates: np.ndarray
    """Indices of the bots that can play now, for the requesting arena client."""
    since: np.ndarray
    """For candidates k and l: the games candidate k played since it last met candidate l; all the
    games in its history if they haven't met within it, or infinity if it has none."""


def build_snapshot(competition: Competition, arenaclient: ArenaClient, params: ScoringParams) -> Snapshot:
    participations = list(
        CompetitionParticipation.objects.filter(competition=competition, active=True)
        .select_related("bot")
        .only(
            "elo",
            "bot__id",
            "bot__bot_data_enabled",
            "bot__bot_zip_publicly_downloadable",
            "bot__bot_data_publicly_downloadable",
        )
    )
    n = len(participations)
    bot_ids = np.array([p.bot.id for p in participations], dtype=int)

    # Rank by rating, best first; ties by bot id.
    order = np.lexsort((bot_ids, -np.array([p.elo for p in participations])))
    ranks = np.empty(n, dtype=int)
    ranks[order] = np.arange(n)

    # Fairness: matches among the competition's last W·n/2, by start, whatever their result.
    window_games = _window_games(competition, bot_ids, max(1, round(params.fairness_window_games * n / 2)))

    busy = _busy_bot_ids(competition, [p.bot for p in participations])
    candidates = np.array(
        [
            i
            for i, p in enumerate(participations)
            if p.bot.id not in busy and (arenaclient.trusted or not p.bot.requires_trusted_arenaclient)
        ],
        dtype=int,
    )

    return Snapshot(
        bot_ids=bot_ids,
        ranks=ranks,
        window_games=window_games,
        candidates=candidates,
        since=_games_since(competition, bot_ids[candidates], params),
    )


def _busy_bot_ids(competition: Competition, bots: list[Bot]) -> set[int]:
    """
    Which of the bots can't be picked now.

    A bot is busy while it plays a match of this competition: every bot plays one match at a time
    here, so that bots without bot data can't take every spare server on a small ladder. A bot with
    bot data is also busy while a match anywhere holds its data, as the match starter would refuse it.
    """
    data_bots = {bot.id for bot in bots if bot.bot_data_enabled}
    return {
        bot_id
        for bot_id, competition_id, holds_bot_data in running_participations([bot.id for bot in bots])
        if competition_id == competition.id or (holds_bot_data and bot_id in data_bots)
    }


def _window_games(competition: Competition, bot_ids: np.ndarray, size: int) -> np.ndarray:
    """
    Each bot's matches among the competition's `size` most recently started ones.

    Read through the competition's rounds, over a time span that widens until it holds `size`
    matches. Asking the database for the competition's latest matches by start time instead lets it
    walk back through every competition's matches until it has enough, which for a competition with
    fewer matches than that, as when it opens, is all of them. A match started within the span belongs
    to a round that hadn't finished before it, so those rounds hold every match that can count.
    """
    now = timezone.now()
    rounds = Round.objects.filter(competition=competition)
    span = _WINDOW_SEARCH_START
    first_round_started = None
    while True:
        since = now - span
        round_ids = list(rounds.filter(Q(finished__isnull=True) | Q(finished__gte=since)).values_list("id", flat=True))
        participations = list(
            MatchParticipation.objects.filter(match__round_id__in=round_ids, match__started__gte=since).values_list(
                "match__started", "match_id", "bot_id"
            )
        )
        if len({match_id for _, match_id, _ in participations}) >= size:
            break
        if first_round_started is None:
            first_round_started = rounds.order_by("started").values_list("started", flat=True).first()
        if first_round_started is None or since <= first_round_started:
            break  # the span holds every match of the competition
        span *= _WINDOW_SEARCH_GROWTH

    games = dict.fromkeys(bot_ids.tolist(), 0)
    latest = set()
    for _, match_id, bot_id in sorted(participations, reverse=True):  # latest start first
        if match_id not in latest:
            if len(latest) == size:
                break
            latest.add(match_id)
        if bot_id in games:
            games[bot_id] += 1
    return np.array([games[b] for b in bot_ids.tolist()], dtype=float)


def _games_since(competition: Competition, candidate_ids: np.ndarray, params: ScoringParams) -> np.ndarray:
    """The `since` matrix of a snapshot, from each candidate's recent matches in the competition."""
    c = len(candidate_ids)
    since = np.full((c, c), np.nan)
    history_len = np.zeros(c)
    if c < 2:
        return since  # no pair to score
    depth = int(np.ceil(_HISTORY_MEMORIES * params.variety_memory_games))
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT bot_id, opponent_id, rn FROM (
                SELECT me.bot_id AS bot_id, opp.bot_id AS opponent_id,
                       ROW_NUMBER() OVER (PARTITION BY me.bot_id ORDER BY m.started DESC, m.id DESC) AS rn
                FROM core_matchparticipation me
                JOIN core_match m ON m.id = me.match_id
                JOIN core_round r ON r.id = m.round_id
                JOIN core_matchparticipation opp
                    ON opp.match_id = me.match_id AND opp.participant_number <> me.participant_number
                WHERE r.competition_id = %s AND m.started >= %s AND me.bot_id = ANY(%s)
            ) history
            WHERE rn <= %s
            """,
            (competition.id, timezone.now() - _HISTORY_MAX_AGE, candidate_ids.tolist(), depth),
        )
        rows = cursor.fetchall()
    position = {int(b): k for k, b in enumerate(candidate_ids)}
    for bot_id, opponent_id, rn in rows:
        k = position[bot_id]
        history_len[k] = max(history_len[k], rn)
        l = position.get(opponent_id)
        if l is not None and not since[k, l] <= rn - 1:  # keep the most recent meeting
            since[k, l] = rn - 1
    never_met = np.where(history_len > 0, history_len, np.inf)
    return np.where(np.isnan(since), never_met[:, None], since)


def choose_pair(snapshot: Snapshot, params: ScoringParams, rng: np.random.Generator) -> tuple[int, int] | None:
    """Sample the bot ids of a pair to play, or None if no pair is allowed."""
    k, l = np.triu_indices(len(snapshot.candidates), 1)
    a, b = snapshot.candidates[k], snapshot.candidates[l]
    since_a, since_b = snapshot.since[k, l], snapshot.since[l, k]

    # Rematch prevention: neither bot's latest opponent may be the other. Two bots have no one else
    # to play, so only from three up; there, the latest opponents block fewer pairs than there are.
    allowed = np.ones(len(a), dtype=bool)
    if len(snapshot.bot_ids) >= 3:
        allowed &= (since_a != 0) & (since_b != 0)
    if not allowed.any():
        return None
    a, b, since_a, since_b = a[allowed], b[allowed], since_a[allowed], since_b[allowed]

    components = score_components(
        params,
        rank_a=snapshot.ranks[a],
        rank_b=snapshot.ranks[b],
        games_a=snapshot.window_games[a],
        games_b=snapshot.window_games[b],
        mean_games=float(snapshot.window_games.mean()),
        since_a=since_a,
        since_b=since_b,
    )
    choice = sample(sum(components.values()), params.sampling_temperature, rng)
    return int(snapshot.bot_ids[a[choice]]), int(snapshot.bot_ids[b[choice]])


class Stochastic:
    """
    The stochastic matchmaker. Its caller holds the competition's matchmaking lock, so requests for
    one competition are handled one at a time and each sees the previous one's match as running.
    """

    def __init__(self, rng: np.random.Generator | None = None):
        self._rng = rng

    def create_match(self, requesting_ac: ArenaClient, competition: Competition) -> Match:
        """
        Pick a pair of free bots and create their match in today's period.

        The caller starts the match in the same transaction, or rolls back what was written here: a
        period never holds an unstarted match.
        """
        # Every check comes before anything is written: the caller catches these exceptions inside
        # its transaction, so nothing written before them would be rolled back.
        if competition.is_paused:
            raise CompetitionPaused()
        if competition.is_closing:
            raise CompetitionClosing()
        maps = list(Map.objects.filter(competitions=competition))
        if not maps:
            raise NoMaps()

        params = ScoringParams.for_competition(competition)
        # A generator per request unless one was given: requests run in threads, which numpy's
        # generators can't be shared between.
        rng = self._rng if self._rng is not None else np.random.default_rng()
        for _ in range(_PICK_ATTEMPTS):
            # Rebuilt for every attempt: a bot that was taken means the last one was out of date.
            snapshot = build_snapshot(competition, requesting_ac, params)
            pair = choose_pair(snapshot, params, rng)
            if pair is None:
                break
            match = self._create(competition, random.choice(maps), pair)
            if match is not None:
                return match
            logger.warning(f"One of the picked bots {pair} was taken by another competition; trying another pair.")
        raise NotEnoughAvailableBots()

    @staticmethod
    def _current_period(competition: Competition) -> Round:
        """
        Today's period of the competition, open for matches.

        The day's first match opens it, which seals yesterday's. A day has one period: if today's was
        sealed because the competition left stochastic for a while, it is reopened.
        """
        start_of_day = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        period = (
            Round.objects.filter(
                competition=competition, matchmaker=Competition.Matchmaker.STOCHASTIC, started__gte=start_of_day
            )
            .order_by("-number")
            .first()
        )
        if period is None:
            return open_round(competition, Competition.Matchmaker.STOCHASTIC)
        if not period.accepts_new_matches:
            reopen_period(period)
        return period

    @classmethod
    def _create(cls, competition: Competition, map: Map, pair: tuple[int, int]) -> Match | None:
        """
        Create the match in today's period, or write nothing and return None if a bot was taken meanwhile.
        """
        with transaction.atomic():
            period = cls._current_period(competition)
            # Another competition may pick one of these bots at this moment, and a bot's data can be in
            # one match only. Locking the bots, in one order so that two requests can't wait on each
            # other, makes the later request see the earlier one's match.
            bots = {bot.id: bot for bot in Bot.objects.select_for_update().filter(id__in=pair).order_by("id")}
            if not _busy_bot_ids(competition, list(bots.values())):
                enter_round(competition, list(bots.values()))
                return create(
                    period,
                    map,
                    bots[pair[0]],
                    bots[pair[1]],
                    require_trusted_arenaclient=competition.require_trusted_infrastructure,
                )
            # Also drops the period, if it was opened for this match, and the locks on the bots
            transaction.set_rollback(True)
        competition.refresh_from_db()  # opening a period changed it in memory too
        return None
