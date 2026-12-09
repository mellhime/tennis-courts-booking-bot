from datetime import date, datetime

import pytest

from tennis_booking.storage import PendingCheck, Storage

JANUARY = date(2027, 1, 1)
NOTIFIED = datetime(2026, 12, 21, 14, 5, 30)
OWNER = 111
DAY = date(2026, 12, 12)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'state.sqlite3'


@pytest.fixture
def storage(db_path):
    storage = Storage(db_path)
    yield storage
    storage.close()


def test_new_storage_is_empty(storage):
    assert storage.notified_at(JANUARY) is None
    assert storage.pending() == []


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


def test_pending_checks_are_listed_in_request_order(storage):
    first = storage.add_pending(OWNER, DAY)
    second = storage.add_pending(OWNER, DAY)  # повторный запрос той же даты — отдельная проверка

    assert storage.pending() == [first, second]
    assert first.id != second.id


def test_removed_check_is_no_longer_pending(storage):
    done = storage.add_pending(OWNER, DAY)
    left = storage.add_pending(OWNER, date(2026, 12, 13))

    storage.remove_pending(done)

    assert storage.pending() == [left]


def test_state_survives_reopening(db_path):
    first = Storage(db_path)
    first.mark_notified(JANUARY, NOTIFIED)
    check = first.add_pending(OWNER, DAY)
    first.close()

    reopened = Storage(db_path)
    try:
        assert reopened.notified_at(JANUARY) == NOTIFIED
        assert reopened.pending() == [PendingCheck(id=check.id, chat_id=OWNER, day=DAY)]
    finally:
        reopened.close()
