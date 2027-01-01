from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from aiarena.core.models import ArenaClient, Bot, Competition, Match, MatchParticipation, Round
from aiarena.core.services._bots import Bots

from .match_starter import MatchStarter


# How far back _last_ladder_match_starts looks. Only recent history matters for
# picking which ladder match to start next, and bounding it keeps the query cheap.
_LAST_MATCH_WINDOW = timedelta(hours=6)


def _last_ladder_match_starts(bot_ids) -> dict:
    """Map each bot id to the start time of its most recent ladder match within
    the last `_LAST_MATCH_WINDOW`.
    """
    return dict(
        MatchParticipation.objects.filter(
            bot_id__in=bot_ids,
            match__round__isnull=False,
            match__started__gte=timezone.now() - _LAST_MATCH_WINDOW,
        )
        .values("bot_id")
        .annotate(last_start=Max("match__started"))
        .values_list("bot_id", "last_start")
    )


class ScheduledMatchStarter:
    """
    Starts ladder matches that were scheduled ahead of time: the unstarted matches of open rounds.
    """

    def __init__(self, bots_service: Bots):
        self.bots_service = bots_service

    def start_match_in_open_rounds(self, requesting_ac: ArenaClient, competition: Competition) -> Match | None:
        """
        Start an unstarted match from the competition's open rounds, oldest round first.
        """
        # Get rounds with un-started matches
        # The "IN" is a workaround due to postgresql not allowing "FOR UPDATE" with a DISTINCT clause
        rounds = Round.objects.raw(
            """
            SELECT
                cr.id
            FROM
                core_round cr
            WHERE
                cr.id IN (
                    SELECT
                        cr.id
                    FROM
                        core_round cr
                        INNER JOIN core_match cm ON cr.id = cm.round_id
                    WHERE
                        competition_id=%s
                    AND finished IS NULL
                    AND cm.started IS NULL)
            ORDER BY cr.number
            FOR UPDATE""",
            (competition.id,),
        )

        for round in rounds:
            match = self.start_match_in_round(requesting_ac, round)
            if match is not None:
                return match  # a match was found - we're done
        return None

    def start_match_in_round(self, requesting_ac: ArenaClient, for_round: Round) -> Match | None:
        """
        Start the first of the round's unstarted matches that can start, in play order.
        """
        assert requesting_ac is not None
        assert for_round is not None
        return MatchStarter.start_first(self._matches_in_play_order(for_round), requesting_ac)

    def _matches_in_play_order(self, for_round: Round) -> list[Match]:
        """
        The round's unstarted matches whose bots are available, preferring bots with bot data
        and bots that have waited longest since their last match.
        """
        ladder_matches_to_play = list(
            Match.objects.raw(
                """
                    SELECT core_match.id, core_match.started, assigned_to_id, round_id from core_match
                    inner join core_round cr on core_match.round_id = cr.id
                    where core_match.started is null and requested_by_id is null and round_id = %s
                    order by round_id
                    for update
                """,
                (for_round.id,),
            )
        )

        if len(ladder_matches_to_play) > 0:
            bots_with_a_ladder_match_to_play = (
                Bot.objects.exclude(
                    matchparticipation__in=MatchParticipation.objects.filter(
                        match__started__isnull=False,
                        match__result=None,
                        use_bot_data=True,
                        update_bot_data=True,
                    ),
                )
                .filter(
                    matchparticipation__in=MatchParticipation.objects.filter(
                        match__started=None,
                        match__requested_by=None,
                    ),
                )
                .distinct()
                .only("id")
            )

            match_ids = [match.id for match in ladder_matches_to_play]
            bot_ids = [bot.id for bot in bots_with_a_ladder_match_to_play]
            available_ladder_matches_to_play = (
                list(
                    Match.objects.raw(
                        """
                            SELECT cm.* from core_match cm
                            inner join core_matchparticipation c1 on cm.id = c1.match_id and c1.participant_number = 1
                            inner join core_matchparticipation c2 on cm.id = c2.match_id and c2.participant_number = 2
                            where cm.id in %s
                            and c1.bot_id in %s and c2.bot_id in %s
                        """,
                        (tuple(match_ids), tuple(bot_ids), tuple(bot_ids)),
                    )
                )
                if bot_ids
                else []
            )

            # Prioritize matches involving bots with data enabled (they can't play concurrent matches)
            # and bots that have waited the longest since their last match.
            if available_ladder_matches_to_play:
                available_match_ids = [m.id for m in available_ladder_matches_to_play]
                # Map each match to its participant bot IDs
                match_bot_map = {}
                for mp in MatchParticipation.objects.filter(match_id__in=available_match_ids).values(
                    "match_id", "bot_id"
                ):
                    match_bot_map.setdefault(mp["match_id"], []).append(mp["bot_id"])

                # Identify which available bots have data enabled
                data_enabled_bot_ids = set(
                    Bot.objects.filter(id__in=bot_ids, bot_data_enabled=True).values_list("id", flat=True)
                )

                # Get the most recent match start time for each bot
                last_match_start_times = _last_ladder_match_starts(bot_ids)

                # Bots with no previous match get the earliest possible time (highest priority)
                epoch = timezone.datetime.min.replace(tzinfo=timezone.utc)

                def match_sort_key(match):
                    bots_in_match = match_bot_map.get(match.id, [])
                    data_enabled_count = sum(1 for b in bots_in_match if b in data_enabled_bot_ids)
                    # Find the most recent last-match start time among the bots in this match.
                    # Ascending sort prioritizes matches where even the most-recently-started
                    # bot has been waiting longer.
                    most_recent_last_match = max(
                        (last_match_start_times.get(b, epoch) for b in bots_in_match),
                        default=epoch,
                    )
                    return -data_enabled_count, most_recent_last_match

                available_ladder_matches_to_play.sort(key=match_sort_key)

            # Only offer matches if, out of the bots that have a ladder match to play, at least 2 are active.
            if self.bots_service.available_is_more_than(bots_with_a_ladder_match_to_play, 2):
                return available_ladder_matches_to_play
        return []
