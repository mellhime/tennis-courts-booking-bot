"""Состояние, которое должно пережить перезапуск: за какие месяцы уже отправлено уведомление об открытии записи."""

import sqlite3
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS notified_months (
    month TEXT PRIMARY KEY,     -- YYYY-MM
    notified_at TEXT NOT NULL   -- московское время, YYYY-MM-DD HH:MM:SS
)
"""
TIMESTAMP = '%Y-%m-%d %H:%M:%S'


class Storage:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path)
        with self._db:
            self._db.execute(SCHEMA)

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


def _month_key(month: date) -> str:
    return f'{month:%Y-%m}'
