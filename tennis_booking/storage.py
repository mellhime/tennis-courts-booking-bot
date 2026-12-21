"""Состояние, которое должно пережить перезапуск: пользователи, уведомления о месяцах, незавершённые проверки дня."""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path

from tennis_booking.models import Venue

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (  -- все, кто писал боту, кроме владельца (он задан в .env)
    chat_id INTEGER PRIMARY KEY,    -- личный чат, совпадает с Telegram ID
    name TEXT NOT NULL,             -- имя и @username на момент первого сообщения — для /users
    status TEXT NOT NULL,           -- UserStatus
    joined_at TEXT NOT NULL         -- московское время, YYYY-MM-DD HH:MM:SS
);
CREATE TABLE IF NOT EXISTS notified_months (  -- месяц открыт, уведомление разослано (или ждёт в deliveries)
    month TEXT PRIMARY KEY,     -- YYYY-MM
    notified_at TEXT NOT NULL   -- московское время, YYYY-MM-DD HH:MM:SS
);
CREATE TABLE IF NOT EXISTS deliveries (  -- уведомление, которое получателю ещё не ушло; строка живёт до отправки
    month TEXT NOT NULL,        -- YYYY-MM
    chat_id INTEGER NOT NULL,
    message TEXT NOT NULL,
    PRIMARY KEY (month, chat_id)
);
CREATE TABLE IF NOT EXISTS pending_checks (  -- /courts, на который ещё не ответили; строка живёт только до ответа
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    day TEXT NOT NULL,          -- YYYY-MM-DD
    venue TEXT                  -- Venue; NULL — любой клуб
);
"""
TIMESTAMP = '%Y-%m-%d %H:%M:%S'


class UserStatus(StrEnum):
    ACTIVE = 'active'
    BLOCKED = 'blocked'  # владелец закрыл доступ
    LEFT = 'left'  # заблокировал бота; написав снова, становится активным


@dataclass(frozen=True)
class PendingCheck:
    id: int
    chat_id: int
    day: date
    venue: Venue | None  # None — любой клуб


@dataclass(frozen=True)
class User:
    chat_id: int
    name: str
    status: UserStatus
    joined_at: datetime


@dataclass(frozen=True)
class Delivery:
    chat_id: int
    message: str


class Storage:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path)
        with self._db:
            self._db.executescript(SCHEMA)
            columns = {row[1] for row in self._db.execute('PRAGMA table_info(pending_checks)')}
            if 'venue' not in columns:  # база 0.1.0; её прерванные проверки повторятся по всем клубам
                self._db.execute('ALTER TABLE pending_checks ADD COLUMN venue TEXT')

    def close(self) -> None:
        self._db.close()

    def notified_at(self, month: date) -> datetime | None:
        """Когда бот увидел, что запись на `month` (любое число месяца) открыта; None — ещё не открыта."""
        row = self._db.execute(
            'SELECT notified_at FROM notified_months WHERE month = ?', (_month_key(month),)
        ).fetchone()
        return datetime.strptime(row[0], TIMESTAMP) if row else None

    def mark_notified(self, month: date, at: datetime, message: str, chat_ids: list[int]) -> None:
        """Отмечает месяц открытым и ставит уведомление `message` каждому из `chat_ids` в очередь отправки.

        Получатели — те, кто есть сейчас: кто появится позже, уведомление об этом месяце не получит. Повторная отметка
        того же месяца ничего не меняет.
        """
        key = _month_key(month)
        with self._db:
            cursor = self._db.execute(
                'INSERT OR IGNORE INTO notified_months (month, notified_at) VALUES (?, ?)', (key, f'{at:{TIMESTAMP}}')
            )
            if cursor.rowcount:
                # Неушедшие уведомления о прошлых месяцах устарели, а в них Telegram ID
                self._db.execute('DELETE FROM deliveries WHERE month != ?', (key,))
                self._db.executemany(
                    'INSERT INTO deliveries (month, chat_id, message) VALUES (?, ?, ?)',
                    [(key, chat_id, message) for chat_id in chat_ids],
                )

    def undelivered(self, month: date) -> list[Delivery]:
        rows = self._db.execute(
            'SELECT chat_id, message FROM deliveries WHERE month = ? ORDER BY chat_id', (_month_key(month),)
        ).fetchall()
        return [Delivery(chat_id=chat_id, message=message) for chat_id, message in rows]

    def mark_delivered(self, month: date, chat_id: int) -> None:
        with self._db:
            self._db.execute('DELETE FROM deliveries WHERE month = ? AND chat_id = ?', (_month_key(month), chat_id))

    def user_status(self, chat_id: int) -> UserStatus | None:
        row = self._db.execute('SELECT status FROM users WHERE chat_id = ?', (chat_id,)).fetchone()
        return UserStatus(row[0]) if row else None

    def add_user(self, chat_id: int, name: str, at: datetime) -> None:
        with self._db:
            self._db.execute(
                'INSERT INTO users (chat_id, name, status, joined_at) VALUES (?, ?, ?, ?)',
                (chat_id, name, UserStatus.ACTIVE, f'{at:{TIMESTAMP}}'),
            )

    def set_user_status(self, chat_id: int, status: UserStatus) -> None:
        """Меняет статус пользователя; чат не из users (владелец) — ничего не делает.

        Заблокированному не уходят и уже поставленные уведомления; разблокировка их не возвращает.
        """
        with self._db:
            self._db.execute('UPDATE users SET status = ? WHERE chat_id = ?', (status, chat_id))
            if status is UserStatus.BLOCKED:
                self._db.execute('DELETE FROM deliveries WHERE chat_id = ?', (chat_id,))

    def mark_left(self, chat_id: int) -> None:
        """Пользователь заблокировал бота. Только активный становится LEFT: заблокированный владельцем по /start не
        вернётся."""
        with self._db:
            self._db.execute(
                'UPDATE users SET status = ? WHERE chat_id = ? AND status = ?',
                (UserStatus.LEFT, chat_id, UserStatus.ACTIVE),
            )

    def users(self) -> list[User]:
        """Все пользователи в порядке прихода."""
        rows = self._db.execute('SELECT chat_id, name, status, joined_at FROM users ORDER BY joined_at, chat_id')
        return [
            User(chat_id=chat_id, name=name, status=UserStatus(status), joined_at=datetime.strptime(at, TIMESTAMP))
            for chat_id, name, status, at in rows.fetchall()
        ]

    def active_users(self) -> list[int]:
        rows = self._db.execute(
            'SELECT chat_id FROM users WHERE status = ? ORDER BY chat_id', (UserStatus.ACTIVE,)
        ).fetchall()
        return [chat_id for (chat_id,) in rows]

    def add_pending(self, chat_id: int, day: date, venue: Venue | None) -> PendingCheck:
        with self._db:
            cursor = self._db.execute(
                'INSERT INTO pending_checks (chat_id, day, venue) VALUES (?, ?, ?)', (chat_id, day.isoformat(), venue)
            )
        return PendingCheck(id=cursor.lastrowid, chat_id=chat_id, day=day, venue=venue)

    def pending(self) -> list[PendingCheck]:
        """Незавершённые проверки в порядке запросов."""
        rows = self._db.execute('SELECT id, chat_id, day, venue FROM pending_checks ORDER BY id').fetchall()
        return [
            PendingCheck(id=row_id, chat_id=chat_id, day=date.fromisoformat(day), venue=Venue(venue) if venue else None)
            for row_id, chat_id, day, venue in rows
        ]

    def remove_pending(self, check: PendingCheck) -> None:
        with self._db:
            self._db.execute('DELETE FROM pending_checks WHERE id = ?', (check.id,))


def _month_key(month: date) -> str:
    return f'{month:%Y-%m}'
