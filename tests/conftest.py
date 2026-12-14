import pytest

from tennis_booking.storage import Storage


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'state.sqlite3'


@pytest.fixture
def storage(db_path):
    storage = Storage(db_path)
    yield storage
    storage.close()
