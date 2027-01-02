from django.utils import timezone

import pytest

from aiarena.core.models import Match, Round
from aiarena.core.services.service_implementations._bots import BotsImpl
from aiarena.core.services.service_implementations.internal.matches import create
from aiarena.core.services.service_implementations.internal.scheduled_match_starter import ScheduledMatchStarter


@pytest.fixture
def match_starter():
    return ScheduledMatchStarter(BotsImpl())


def test_open_rounds_are_played_oldest_first(match_starter, open_competition, map, make_participant, arenaclient_user):
    bot1, bot2 = make_participant("bot1").bot, make_participant("bot2").bot
    older, newer = (Round.objects.create(competition=open_competition) for _ in range(2))
    # Created in the opposite order, so that the matches' own order can't decide it
    newer_match = create(newer, map, bot1, bot2)
    older_match = create(older, map, bot1, bot2)

    started = [match_starter.start_match_in_open_rounds(arenaclient_user, open_competition) for _ in range(3)]

    assert started == [older_match, newer_match, None]


def test_a_newer_round_is_used_when_the_oldest_has_nothing_to_start(
    match_starter, open_competition, map, make_participant, arenaclient_user
):
    busy, opponent = make_participant("busy", bot_data_enabled=True).bot, make_participant("opponent").bot
    bot1, bot2 = make_participant("bot1").bot, make_participant("bot2").bot
    older, newer = (Round.objects.create(competition=open_competition) for _ in range(2))
    running = create(older, map, busy, opponent)
    Match.objects.filter(id=running.id).update(started=timezone.now())
    blocked = create(older, map, busy, bot1)
    playable = create(newer, map, bot1, bot2)

    assert match_starter.start_match_in_open_rounds(arenaclient_user, open_competition) == playable

    blocked.refresh_from_db()
    assert blocked.started is None
