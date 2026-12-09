"""Состояние, которое должно пережить перезапуск: отправленные уведомления о месяцах и незавершённые проверки дня."""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS notified_months (
    month TEXT PRIMARY KEY,     -- YYYY-MM
    notified_at TEXT NOT NULL   -- московское время, YYYY-MM-DD HH:MM:SS
);
CREATE TABLE IF NOT EXISTS pending_checks (  -- /courts, на который ещё не ответили; строка живёт только до ответа
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    day TEXT NOT NULL           -- YYYY-MM-DD
);
"""
TIMESTAMP = '%Y-%m-%d %H:%M:%S'


@dataclass(frozen=True)
class PendingCheck:
    id: int
    chat_id: int
    day: date


class Storage:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path)
        with self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def notified_at(self, month: date) -> datetime | None:
        """Когда отправлено уведомление об открытии записи на `month` (любое число месяца); None — ещё не отправлено."""
        row = self._db.execute(
            'SELECT notified_at FROM notified_months WHERE month = ?', (_month_key(month),)
        ).fetchone()
        return datetime.strptime(row[0], TIMESTAMP) if row else None

    def mark_notified(self, month: date, at: datetime) -> None:
        """Запоминает отправку уведомления; повторная отметка того же месяца ничего не меняет."""
        with self._db:
            self._db.execute(
                'INSERT OR IGNORE INTO notified_months (month, notified_at) VALUES (?, ?)',
                (_month_key(month), f'{at:{TIMESTAMP}}'),
            )

    def add_pending(self, chat_id: int, day: date) -> PendingCheck:
        with self._db:
            cursor = self._db.execute(
                'INSERT INTO pending_checks (chat_id, day) VALUES (?, ?)', (chat_id, day.isoformat())
            )
        return PendingCheck(id=cursor.lastrowid, chat_id=chat_id, day=day)

    def pending(self) -> list[PendingCheck]:
        """Незавершённые проверки в порядке запросов."""
        rows = self._db.execute('SELECT id, chat_id, day FROM pending_checks ORDER BY id').fetchall()
        return [PendingCheck(id=row_id, chat_id=chat_id, day=date.fromisoformat(day)) for row_id, chat_id, day in rows]

    def remove_pending(self, check: PendingCheck) -> None:
        with self._db:
            self._db.execute('DELETE FROM pending_checks WHERE id = ?', (check.id,))


def _month_key(month: date) -> str:
    return f'{month:%Y-%m}'
