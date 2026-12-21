"""Источники расписания: у каждого клуба своё API, бот спрашивает их через общий протокол `Source`."""

from datetime import date
from typing import Protocol

from tennis_booking.models import Slot


class ApiError(Exception):
    """API вернуло ответ, которому нельзя доверять."""


class NotOpenYet(Exception):
    """Запись на день ещё не открыта: дальше `last_day` её нет. Открыта ли она до `last_day`, зависит от клуба."""

    def __init__(self, last_day: date) -> None:
        super().__init__(f'запись пока не открыта дальше {last_day:%d.%m.%Y}')
        self.last_day = last_day


class Source(Protocol):
    def slots_on(self, day: date) -> list[Slot]:
        """Свободные слоты на `day`, ещё не начавшиеся, по времени.

        ValueError — `day` уже прошёл, с текстом для пользователя; NotOpenYet — запись на `day` ещё не открыта;
        ApiError — ответу API нельзя доверять.
        """
        ...
