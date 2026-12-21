"""Очередь к API одного источника: у reservi — общая для `/courts` и слежения за месяцем."""

import asyncio
from collections.abc import Callable
from datetime import date


class ApiQueue:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def call[T](self, method: Callable[[date], T], arg: date) -> T:
        """Единственный путь к API: по одной проверке за раз, в потоке — клиент синхронный и блокировал бы бота."""
        async with self._lock:
            return await asyncio.to_thread(method, arg)
