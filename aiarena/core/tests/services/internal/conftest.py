import pytest

from aiarena.core.models import CompetitionParticipation


@pytest.fixture
def open_competition(competition, map):
    """An open competition with one map to play on."""
    competition.open()
    map.competitions.add(competition)
    return competition


@pytest.fixture
def make_participant(db, user, competition, all_bot_races, bot_factory):
    """Creates a new bot and its participation in the competition under test."""

    def _make_participant(name, bot_data_enabled=False, **fields):
        bot = bot_factory(user=user, name=name, bot_data_enabled=bot_data_enabled)
        return CompetitionParticipation.objects.create(competition=competition, bot=bot, **fields)

    return _make_participant
