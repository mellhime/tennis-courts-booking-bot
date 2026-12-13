import pytest

from tennis_booking.bot.app import CourtsBot
from tennis_booking.storage import Storage
from tests.bot.helpers import OWNER, FakeService


@pytest.fixture
def storage(tmp_path):
    storage = Storage(tmp_path / 'state.sqlite3')
    yield storage
    storage.close()


@pytest.fixture
def make_bot(storage):
    def make_bot(service: FakeService | None = None) -> CourtsBot:
        return CourtsBot(service or FakeService(), storage, OWNER)

    return make_bot
