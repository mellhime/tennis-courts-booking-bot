import pytest

from tennis_booking.bot.app import CourtsBot
from tests.bot.helpers import OWNER, FakeService


@pytest.fixture
def make_bot(storage):
    def make_bot(service: FakeService | None = None) -> CourtsBot:
        return CourtsBot(service or FakeService(), storage, OWNER)

    return make_bot
