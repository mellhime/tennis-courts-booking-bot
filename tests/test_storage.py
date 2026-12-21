import sqlite3
from contextlib import closing
from datetime import date, datetime

from tennis_booking.models import Venue
from tennis_booking.storage import Delivery, PendingCheck, Storage, User, UserStatus
from tests.bot.helpers import add_users

JANUARY = date(2027, 1, 1)
NOTIFIED = datetime(2026, 12, 21, 14, 5, 30)
OWNER = 111
FRIEND = 222
MESSAGE = 'Открылась запись на 01.2027.'
DAY = date(2026, 12, 12)


def test_new_storage_is_empty(storage):
    assert storage.notified_at(JANUARY) is None
    assert storage.undelivered(JANUARY) == []
    assert storage.pending() == []


def test_mark_notified_records_the_month_only(storage):
    storage.mark_notified(date(2027, 1, 20), NOTIFIED, MESSAGE, [OWNER])

    assert storage.notified_at(JANUARY) == NOTIFIED
    assert storage.notified_at(date(2027, 1, 31)) == NOTIFIED
    assert storage.notified_at(date(2027, 2, 1)) is None
    assert storage.notified_at(date(2026, 1, 1)) is None


def test_second_mark_of_the_same_month_keeps_the_first_notification(storage):
    storage.mark_notified(JANUARY, NOTIFIED, MESSAGE, [OWNER])
    storage.mark_delivered(JANUARY, OWNER)
    storage.mark_notified(JANUARY, datetime(2026, 12, 22, 10, 0), 'другой текст', [OWNER, FRIEND])

    assert storage.notified_at(JANUARY) == NOTIFIED
    assert storage.undelivered(JANUARY) == []  # повторная отметка не ставит уведомления заново


def test_delivered_notification_leaves_the_queue_of_that_recipient_only(storage):
    storage.mark_notified(JANUARY, NOTIFIED, MESSAGE, [OWNER, FRIEND])

    storage.mark_delivered(JANUARY, OWNER)

    assert storage.undelivered(JANUARY) == [Delivery(chat_id=FRIEND, message=MESSAGE)]


def test_new_month_drops_undelivered_notifications_of_older_months(storage):
    storage.mark_notified(JANUARY, NOTIFIED, MESSAGE, [OWNER])  # так и не ушло

    storage.mark_notified(date(2027, 2, 1), NOTIFIED, 'февраль', [FRIEND])

    assert storage.undelivered(JANUARY) == []
    assert storage.undelivered(date(2027, 2, 1)) == [Delivery(chat_id=FRIEND, message='февраль')]


def test_new_user_is_active(storage):
    storage.add_user(FRIEND, 'Аня (@anya)', NOTIFIED)

    assert storage.user_status(FRIEND) is UserStatus.ACTIVE
    assert storage.user_status(OWNER) is None
    assert storage.active_users() == [FRIEND]


def test_only_active_users_are_listed(storage):
    blocked, _, active = add_users(storage, UserStatus.BLOCKED, UserStatus.LEFT, UserStatus.ACTIVE)

    assert storage.active_users() == [active]
    assert storage.user_status(blocked) is UserStatus.BLOCKED


def test_users_are_listed_in_joining_order(storage):
    storage.add_user(444, 'Вика', datetime(2026, 12, 12, 9, 0))
    storage.add_user(FRIEND, 'Аня (@anya)', datetime(2026, 12, 11, 18, 30))
    storage.set_user_status(444, UserStatus.LEFT)

    assert storage.users() == [
        User(chat_id=FRIEND, name='Аня (@anya)', status=UserStatus.ACTIVE, joined_at=datetime(2026, 12, 11, 18, 30)),
        User(chat_id=444, name='Вика', status=UserStatus.LEFT, joined_at=datetime(2026, 12, 12, 9, 0)),
    ]


def test_only_active_user_leaves(storage):
    active, blocked = add_users(storage, UserStatus.ACTIVE, UserStatus.BLOCKED)

    storage.mark_left(active)
    storage.mark_left(blocked)

    assert storage.user_status(active) is UserStatus.LEFT
    assert storage.user_status(blocked) is UserStatus.BLOCKED  # иначе /start вернул бы ему доступ


def test_blocking_drops_undelivered_notification_of_that_user_only(storage):
    [blocked, other] = add_users(storage, UserStatus.ACTIVE, UserStatus.ACTIVE)
    storage.mark_notified(JANUARY, NOTIFIED, MESSAGE, [OWNER, blocked, other])

    storage.set_user_status(blocked, UserStatus.BLOCKED)
    storage.set_user_status(blocked, UserStatus.ACTIVE)  # разблокировка уведомление не возвращает

    assert [delivery.chat_id for delivery in storage.undelivered(JANUARY)] == [OWNER, other]


def test_status_of_unknown_chat_is_not_set(storage):
    storage.set_user_status(OWNER, UserStatus.LEFT)

    assert storage.user_status(OWNER) is None


def test_database_from_before_deliveries_keeps_notified_months(db_path):  # база на VPS с 10.12
    db = sqlite3.connect(db_path)
    db.executescript(
        'CREATE TABLE notified_months (month TEXT PRIMARY KEY, notified_at TEXT NOT NULL);'
        "INSERT INTO notified_months VALUES ('2027-01', '2026-12-11 15:47:53');"
    )
    db.close()

    with closing(Storage(db_path)) as storage:
        assert storage.notified_at(JANUARY) == datetime(2026, 12, 11, 15, 47, 53)
        assert storage.undelivered(JANUARY) == []


def test_pending_checks_are_listed_in_request_order(storage):
    first = storage.add_pending(OWNER, DAY, None)
    second = storage.add_pending(OWNER, DAY, None)  # повторный запрос той же даты — отдельная проверка

    assert storage.pending() == [first, second]
    assert first.id != second.id


def test_removed_check_is_no_longer_pending(storage):
    done = storage.add_pending(OWNER, DAY, None)
    left = storage.add_pending(OWNER, date(2026, 12, 13), Venue.LUNDA)

    storage.remove_pending(done)

    assert storage.pending() == [left]


def test_state_survives_reopening(db_path):
    first = Storage(db_path)
    first.mark_notified(JANUARY, NOTIFIED, MESSAGE, [OWNER])
    check = first.add_pending(OWNER, DAY, Venue.LUNDA)
    first.close()

    with closing(Storage(db_path)) as reopened:
        assert reopened.notified_at(JANUARY) == NOTIFIED
        assert reopened.undelivered(JANUARY) == [Delivery(chat_id=OWNER, message=MESSAGE)]
        assert reopened.pending() == [PendingCheck(id=check.id, chat_id=OWNER, day=DAY, venue=Venue.LUNDA)]


def test_check_interrupted_before_venues_is_repeated_for_any_club(db_path):  # база 0.1.0 на VPS
    db = sqlite3.connect(db_path)
    db.executescript(
        'CREATE TABLE pending_checks (id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, day TEXT NOT NULL);'
        "INSERT INTO pending_checks VALUES (1, 111, '2026-12-12');"
    )
    db.close()

    with closing(Storage(db_path)) as storage:
        assert storage.pending() == [PendingCheck(id=1, chat_id=OWNER, day=DAY, venue=None)]
        check = storage.add_pending(OWNER, DAY, Venue.SPARTAK)
        assert storage.pending()[-1] == check
