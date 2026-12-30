"""Очередь к API одного источника: общая для `/courts` и слежения за датами, у reservi — ещё и за месяцем."""

import asyncio
from collections.abc import Callable
from datetime import date


class ApiQueue:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def call[T](self, method: Callable[[date], T], arg: date) -> T:
        """Путь проверок расписания к API: по одной за раз, в потоке — клиент синхронный и блокировал бы бота.

        Мимо очереди — только последний день записи: для календаря (DayChecks._send_calendar) и для слежения за
        месяцем Lunda (MonthWatch._opened).
        """
        async with self._lock:
            return await asyncio.to_thread(method, arg)
