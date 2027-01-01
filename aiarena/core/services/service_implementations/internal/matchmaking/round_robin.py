import logging
import random

from aiarena.core.exceptions import MaxActiveRounds, NoMaps, NotEnoughAvailableBots
from aiarena.core.models import Competition, CompetitionParticipation, Map, Round
from aiarena.core.services._bots import Bots
from aiarena.core.services.service_implementations._competitions import Competitions

from ..matches import create
from .rounds import open_round


logger = logging.getLogger(__name__)


class RoundRobin:
    """
    The round-robin matchmaker: each round, every pair of bots within a division plays once.

    A round's whole schedule is created when the round opens. Starting its matches, as arena
    clients ask for them, is not round-robin's job.
    """

    def __init__(self, bots_service: Bots, competitions_service: Competitions):
        self.bots_service = bots_service
        self.competitions_service = competitions_service

    def generate_round(self, competition: Competition) -> Round:
        """
        Open the competition's next round, with a match for every pair of bots in each division.
        """
        # A new round is no use without 2 active bots available to play in it.
        # todo: does this need to be a select_for_update?
        active_bots = self.competitions_service.get_active_bots(competition).select_for_update()

        if not self.bots_service.available_is_more_than(active_bots, 2):
            raise NotEnoughAvailableBots()

        if self.competitions_service.has_reached_maximum_active_rounds(competition):
            raise MaxActiveRounds()

        # Check for maps before opening the round: the caller catches NoMaps inside its transaction,
        # so a round opened first would be kept without any matches.
        active_maps = Map.objects.filter(
            competitions__in=[
                competition,
            ]
        ).select_for_update()
        if active_maps.count() == 0:
            raise NoMaps()

        new_round = open_round(competition, Competition.Matchmaker.ROUND_ROBIN)

        active_participants = CompetitionParticipation.objects.only("id", "division_num", "bot").filter(
            competition=competition, active=True, division_num__gte=CompetitionParticipation.MIN_DIVISION
        )
        already_processed_participants = []
        # loop through and generate matches for all active participants
        for participant1 in active_participants:
            already_processed_participants.append(participant1.id)
            active_participants_in_div = (
                CompetitionParticipation.objects.only("bot")
                .filter(competition=competition, active=True, division_num=participant1.division_num)
                .exclude(id__in=already_processed_participants)
            )
            for participant2 in active_participants_in_div:
                create(
                    new_round,
                    random.choice(active_maps),
                    participant1.bot,
                    participant2.bot,
                    require_trusted_arenaclient=competition.require_trusted_infrastructure,
                )

        return new_round
