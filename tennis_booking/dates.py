"""Московское время и границы месяцев: общие для источников расписания и бота."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo('Europe/Moscow')


def moscow_now() -> datetime:
    """Текущее московское время без часового пояса — в том же виде, что время слотов из API."""
    return datetime.now(MOSCOW).replace(tzinfo=None)


def next_month(day: date) -> date:
    """Первое число месяца после `day`."""
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)
