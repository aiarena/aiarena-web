import logging

from django.db import transaction
from django.utils import timezone

from constance import config
from rest_framework.exceptions import APIException

from aiarena.core.exceptions import NotEnoughAvailableBots
from aiarena.core.models import ArenaClient, Competition, Match, Result

from .._bots import Bots
from ._competitions import Competitions
from .internal.match_starter import MatchStarter
from .internal.matches import CancelResult, cancel
from .internal.matchmaking.round_robin import RoundRobin
from .internal.matchmaking.rounds import seal_before_scheduling, update_round_if_completed
from .internal.matchmaking.stochastic import Stochastic
from .internal.scheduled_match_starter import ScheduledMatchStarter


logger = logging.getLogger(__name__)


class Matches:
    def __init__(self, bots_service: Bots, competitions_service: Competitions):
        self.bots_service = bots_service
        self.competitions_service = competitions_service
        self.scheduled_match_starter = ScheduledMatchStarter(bots_service)
        self.round_robin = RoundRobin(bots_service, competitions_service)
        self.stochastic = Stochastic()

    def cancel(self, match_id):
        try:
            with transaction.atomic():
                match = Match.objects.select_for_update().get(pk=match_id)
                result = cancel(match.id, None)
                if result == CancelResult.MATCH_DOES_NOT_EXIST:  # should basically not happen, but just in case
                    raise Exception(f'Match "{match_id}" does not exist')
                elif result == CancelResult.RESULT_ALREADY_EXISTS:
                    raise Exception(f'A result already exists for match "{match_id}"')
        except Match.DoesNotExist:
            raise Exception(f'Match "{match_id}" does not exist')

    def timeout_overtime_bot_games(self):
        matches_without_result = (
            Match.objects.only("round")
            .select_for_update(of=("self",))
            .select_related("round")
            .filter(first_started__lt=timezone.now() - config.TIMEOUT_MATCHES_AFTER, result__isnull=True)
        )
        for match in matches_without_result:
            match.result = Result.objects.create(type="MatchCancelled", game_steps=0)
            match.save()
            if match.round is not None:  # if the match is part of a round, check for round completion
                update_round_if_completed(match.round)

    def attempt_to_start_a_requested_match(self, requesting_ac: ArenaClient):
        # Try get a requested match
        # Do we want trusted clients to run games not requiring trusted clients?
        matches = (
            Match.objects.select_related("round")
            .only("started", "assigned_to", "round")
            .filter(started__isnull=True, requested_by__isnull=False)
            .select_for_update(of=("self",))
            .order_by("created")
        )

        if matches.count() > 0:
            return MatchStarter.start_first(matches, requesting_ac)
        else:
            return None

    def start_next_match_for_competition(self, requesting_ac: ArenaClient, competition: Competition):
        # LADDER MATCHES
        stochastic = competition.matchmaker == Competition.Matchmaker.STOCHASTIC
        if not stochastic:
            # A period stays open only while its competition is stochastic. After a switch back to
            # round-robin, an open period would never complete, and would count as an active round.
            seal_before_scheduling(competition)

        # Unstarted matches of open rounds first: round-robin's schedule, or after a switch to
        # stochastic, the leftovers of round-robin's last rounds. A period never holds any.
        match = self.scheduled_match_starter.start_match_in_open_rounds(requesting_ac, competition)
        if match is not None:
            return match  # a match was found - we're done

        if stochastic:
            # A match that can't start is rolled back, and so is the period if it was opened for it: a
            # period never holds an unstarted match.
            with transaction.atomic():
                match = self.stochastic.create_match(requesting_ac, competition)
                if not MatchStarter.start(match, requesting_ac):
                    raise NotEnoughAvailableBots()
            return match

        # Nothing scheduled can start, so schedule more
        new_round = self.round_robin.generate_round(competition)
        match = self.scheduled_match_starter.start_match_in_round(requesting_ac, new_round)
        if match is None:
            raise APIException("Failed to start match. There might not be any available participants.")
        return match
