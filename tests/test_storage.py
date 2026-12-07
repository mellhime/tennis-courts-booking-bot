from datetime import date, datetime

import pytest

from tennis_booking.storage import Storage

JANUARY = date(2027, 1, 1)
NOTIFIED = datetime(2026, 12, 21, 14, 5, 30)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'state.sqlite3'


@pytest.fixture
def storage(db_path):
    storage = Storage(db_path)
    yield storage
    storage.close()


def test_month_is_not_notified_in_new_storage(storage):
    assert storage.notified_at(JANUARY) is None


def test_mark_notified_records_the_month_only(storage):
    storage.mark_notified(date(2027, 1, 20), NOTIFIED)

    assert storage.notified_at(JANUARY) == NOTIFIED
    assert storage.notified_at(date(2027, 1, 31)) == NOTIFIED
    assert storage.notified_at(date(2027, 2, 1)) is None
    assert storage.notified_at(date(2026, 1, 1)) is None


def test_second_mark_of_the_same_month_keeps_the_first_notification(storage):
    storage.mark_notified(JANUARY, NOTIFIED)
    storage.mark_notified(JANUARY, datetime(2026, 12, 22, 10, 0))

    assert storage.notified_at(JANUARY) == NOTIFIED


def test_notification_survives_reopening(db_path):
    first = Storage(db_path)
    first.mark_notified(JANUARY, NOTIFIED)
    first.close()

    reopened = Storage(db_path)
    try:
        assert reopened.notified_at(JANUARY) == NOTIFIED
    finally:
        reopened.close()
