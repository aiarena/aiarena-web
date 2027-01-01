from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import connection, transaction
from django.db.models import Count

from aiarena.core.services.service_implementations.internal.matchmaking.rounds import (
    seal_open_rounds,
    update_round_if_completed,
)


if TYPE_CHECKING:
    from django.db.models import QuerySet

    from aiarena.core.models import Round

from aiarena.core.models import Bot, Competition, CompetitionParticipation


# The first key of the competitions' matchmaking locks, which are Postgres advisory locks; the second
# is the competition's id. Nothing else in the project takes advisory locks.
_MATCHMAKING_LOCK = 1


class Competitions:
    def get_active_bots(self, competition: Competition) -> QuerySet:
        return Bot.objects.only("id").filter(
            competition_participations__competition=competition, competition_participations__active=True
        )

    def get_active_participants(self, competition: Competition) -> QuerySet:
        return CompetitionParticipation.objects.only("id").filter(competition=competition, active=True)

    def lock_matchmaking(self, competition_id: int) -> Competition:
        """
        Take the competition's matchmaking lock until the transaction ends, and return the
        competition as it is now.

        Whoever decides which matches the competition plays holds this lock while doing so, so that
        requests for one competition are handled one at a time and each sees what the one before it
        wrote.
        """
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [_MATCHMAKING_LOCK, competition_id])
        return Competition.objects.get(id=competition_id)

    def has_enough_participants(self, competition: Competition) -> bool:
        """Whether the competition has the two active bots a match needs."""
        return self.get_active_participants(competition).count() >= 2

    def has_reached_maximum_active_rounds(self, competition: Competition):
        return competition.round_set.filter(complete=False).count() >= competition.max_active_rounds

    def bot_type_stats(self, competition: Competition):
        type_to_participant_count = {
            competition["bot__type"]: competition["total"]
            for competition in competition.participations.values("bot__type").annotate(total=Count("bot__type"))
        }
        for _, bot_type in Bot.TYPES:
            type_to_participant_count.setdefault(bot_type, 0)
        return type_to_participant_count

    def disable_bot_for_all_competitions(self, bot) -> int:
        """Disables a bot for all its active competition participations."""
        participations = CompetitionParticipation.objects.filter(bot=bot, active=True)
        updated = participations.update(active=False)
        return updated

    def update_competition_round_if_completed(self, round: Round):
        update_round_if_completed(round)

    @transaction.atomic
    def start_closing(self, competition: Competition) -> str | None:
        """
        Stop the competition opening rounds, so that it closes once its rounds are complete.
        Returns why it can't, if it can't.
        """
        # Sealing the open period is matchmaking's business: no request may be adding to it meanwhile.
        self.lock_matchmaking(competition.id)
        competition.lock_me()
        if not (competition.is_open or competition.is_paused):
            return f"Cannot start closing a competition with a status of {competition.status}"
        competition.status = "closing"
        competition.save()
        self.seal_open_period(competition)
        return None

    def seal_open_period(self, competition: Competition):
        """
        Stop adding matches to a closing competition's open period, if it has one: still accepting
        matches, it would never complete, so the competition would never close.

        The caller holds the competition's matchmaking lock.
        """
        seal_open_rounds(competition)
