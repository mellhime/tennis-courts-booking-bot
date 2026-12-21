import pytest

from tennis_booking.bot.app import CourtsBot
from tests.bot.helpers import OWNER, FakeService


@pytest.fixture
def make_bot(storage):
    def make_bot(service: FakeService | None = None, lunda: FakeService | None = None) -> CourtsBot:
        """Бот с фейковыми «Спартаком» (`service`) и Lunda; время бота — время `service`."""
        service = service or FakeService()
        return CourtsBot(service, lunda or FakeService(), storage, OWNER, now=service.now)

    return make_bot
