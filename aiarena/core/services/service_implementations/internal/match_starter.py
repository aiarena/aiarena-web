import logging

from django.db.models import BooleanField, Exists, ExpressionWrapper, OuterRef, Q
from django.utils import timezone

from aiarena.core.models import ArenaClient, Match, MatchParticipation


logger = logging.getLogger(__name__)

# A participation in a match that is being played
_RUNNING = Q(match__started__isnull=False, match__result=None)
# A participation that both uses and updates its bot's data holds it: while its match runs, no other
# match that needs the data can start.
_HOLDS_BOT_DATA = Q(use_bot_data=True, update_bot_data=True)


def running_participations(bot_ids) -> list[tuple[int, int | None, bool]]:
    """
    One entry per running match of each of the bots: the bot's id, the id of the match's competition
    (None for a requested match), and whether the match holds the bot's data.

    For code that picks bots before a match exists, so that it judges them as the start check will.
    """
    return list(
        MatchParticipation.objects.filter(_RUNNING, bot_id__in=bot_ids)
        .annotate(holds_bot_data=ExpressionWrapper(_HOLDS_BOT_DATA, output_field=BooleanField()))
        .values_list("bot_id", "match__round__competition_id", "holds_bot_data")
    )


class MatchStarter:
    """
    Responsible for starting a given match, including all necessary checks.
    """

    @staticmethod
    def start_first(matches, arenaclient: ArenaClient) -> Match | None:
        """
        Start the first of `matches` that can start, in order, and return it.
        """
        for match in matches:
            if MatchStarter.start(match, arenaclient):
                return match
        return None  # No match was able to start

    @staticmethod
    def start(match: Match, arenaclient: ArenaClient) -> bool:
        """
        Start the match.
        """
        if MatchStarter.__requires_trusted_arenaclient(match) and not arenaclient.trusted:
            return False

        match.lock_me()  # lock self to avoid race conditions

        if match.is_already_started:
            logger.warning(f"Match {match.id} failed to start unexpectedly as it was already started.")
            return False

        # Avoid starting a match when a participant is not available
        target_match_not_locked_by_bot_data = Q(use_bot_data=False) | Q(
            update_bot_data=False, match__requested_by__isnull=False
        )
        not_in_another_match = ~Exists(
            MatchParticipation.objects.exclude(
                match_id=match.id,
            ).filter(
                _RUNNING,
                _HOLDS_BOT_DATA,
                bot_id=OuterRef("bot_id"),
            )
        )
        available_participants = MatchParticipation.objects.filter(
            target_match_not_locked_by_bot_data | not_in_another_match,
            match_id=match.id,
        ).only("id")

        if len(available_participants) < 2:
            # Todo: Commented out to avoid log spam. This used to be a last second sanity check.
            # Todo: Investigate whether it is still the case or whether this is no longer considered a system fault
            # Todo: worthy of a warning message being logged.
            # logger.warning(f"Match {match.id} failed to start unexpectedly"
            #                f" because one of the participants was not available.")
            return False

        # If all checks pass, start the match
        match.started = match.first_started = timezone.now()
        match.assigned_to = arenaclient
        match.save()
        return True

    @staticmethod
    def __requires_trusted_arenaclient(match):
        return (
            match.require_trusted_arenaclient
            or match.participant1.bot.requires_trusted_arenaclient
            or match.participant2.bot.requires_trusted_arenaclient
        )
