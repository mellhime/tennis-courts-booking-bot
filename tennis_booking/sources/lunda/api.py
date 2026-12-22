"""HTTP-клиент API бронирования Lunda: подпись запроса, ошибки API.

Разбор ответов — в responses.py, устройство API — в docs/lunda.md.
"""

import hashlib
import json
import logging
import time
from datetime import UTC, date, datetime
from email.utils import format_datetime

import httpx

from tennis_booking.models import Club, Slot
from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda.responses import Json, parse_max_date, parse_offers, parse_slot_times

BASE_URL = 'https://app.lundapadel.ru/api/booking2/'
# Соль подписи из JS виджета. Сменят — все запросы получат HTTP 400; где искать новую — в docs/lunda.md
SALT = 'test-salt'
CLUB = Club(id='00000000-0000-4000-8000-000000000001', title='Стадион «Связист»')
DURATION_MIN = 60  # слоты на час, как у «Спартака»
HEADERS = {'Content-Type': 'application/json', 'Accept-Language': 'ru-RU'}  # без ru-RU категории придут по-английски
# TLS-рукопожатие с Lunda изредка виснет (22.12 с VPS: 1 на ~110 соединений). Повторяется только установка соединения —
# запрос ещё не отправлен, дублей нет; паузы httpcore — 0 и 0,5 с
CONNECT_RETRIES = 2
TIMEOUT = httpx.Timeout(30, connect=10)

log = logging.getLogger(__name__)


def signed_headers(now: datetime) -> dict[str, str]:
    """Подпись, как у виджета: X-Date — время запроса, X-Api-Token — sha256 от него и соли. `now` — с часовым поясом."""
    stamp = format_datetime(now.astimezone(UTC), usegmt=True)
    return {'X-Date': stamp, 'X-Api-Token': hashlib.sha256((stamp + SALT).encode()).hexdigest()}


class LundaApi:
    def __init__(self, request_delay: float = 0.2, transport: httpx.BaseTransport | None = None) -> None:
        self.request_delay = request_delay  # пауза после запроса: на день — запрос на каждое свободное время
        # Соединение живёт между запросами: проверка дня — десятки запросов подряд, и рукопожатие на каждый — это и
        # время, и лишний шанс зависнуть. Клиент потокобезопасен: календарь и проверки зовут API из разных потоков
        self.client = httpx.Client(transport=transport or httpx.HTTPTransport(retries=CONNECT_RETRIES), timeout=TIMEOUT)

    def max_date(self) -> date:
        """Последний день, на который открыта запись."""
        return parse_max_date(self._call('available-dates', {'preferredClubs': [CLUB.id]}))

    def slot_times(self, day: date) -> list[datetime]:
        """Время начала свободных часовых слотов на `day`."""
        params = {'clubUids': [CLUB.id], 'date': day.isoformat()}
        return parse_slot_times(self._call('available-slots', params), CLUB, day)

    def offers(self, starts_at: datetime) -> list[Slot]:
        """Свободные на `starts_at` категории кортов с ценой часа."""
        params = {'clubUid': CLUB.id, 'slot': starts_at.isoformat()}
        return parse_offers(self._call('offers', params), CLUB, starts_at, DURATION_MIN)

    def _call(self, method: str, params: Json) -> Json:
        body = {
            'parameters': {
                'system': 'WIDGET',
                'sportType': 'TENNIS',
                'courtsCount': 1,
                'duration': DURATION_MIN,
                **params,
            }
        }
        headers = HEADERS | signed_headers(datetime.now(UTC))
        started = time.monotonic()
        try:
            response = self.client.post(BASE_URL + method, content=json.dumps(body).encode(), headers=headers)
        except httpx.TransportError as error:  # нет соединения, таймаут, оборванный ответ
            raise ApiError(f'Lunda не ответила: {str(error) or type(error).__name__}') from error
        if response.is_error:  # 400 — в том числе неверная подпись
            log.warning('Lunda %s: HTTP %d: %s', method, response.status_code, response.text[:300])
            raise ApiError(f'Lunda ответила HTTP {response.status_code}')
        try:
            data = response.json()
        except ValueError as error:  # вместо JSON — например, HTML-страница прокси
            raise ApiError(f'ответ Lunda — не JSON: {error!r}') from error
        log.debug('Lunda %s %s: %.1f с', method, params, time.monotonic() - started)
        time.sleep(self.request_delay)
        return data
