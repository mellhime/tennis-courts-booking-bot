"""HTTP-клиент API бронирования Lunda: подпись запроса, ошибки API.

Разбор ответов — в responses.py, устройство API — в docs/lunda.md.
"""

import hashlib
import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime
from email.utils import format_datetime

from tennis_booking.models import Club, Slot
from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda.responses import Json, parse_max_date, parse_offers, parse_slot_times

BASE_URL = 'https://app.lundapadel.ru/api/booking2/'
# Соль подписи из JS виджета. Сменят — все запросы получат HTTP 400; где искать новую — в docs/lunda.md
SALT = 'test-salt'
CLUB = Club(id='00000000-0000-4000-8000-000000000001', title='Стадион «Связист»')
DURATION_MIN = 60  # слоты на час, как у «Спартака»
HEADERS = {'Content-Type': 'application/json', 'Accept-Language': 'ru-RU'}  # без ru-RU категории придут по-английски

log = logging.getLogger(__name__)


def signed_headers(now: datetime) -> dict[str, str]:
    """Подпись, как у виджета: X-Date — время запроса, X-Api-Token — sha256 от него и соли. `now` — с часовым поясом."""
    stamp = format_datetime(now.astimezone(UTC), usegmt=True)
    return {'X-Date': stamp, 'X-Api-Token': hashlib.sha256((stamp + SALT).encode()).hexdigest()}


class LundaApi:
    def __init__(self, request_delay: float = 0.2) -> None:
        self.request_delay = request_delay  # пауза после запроса: на день — запрос на каждое свободное время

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
        request = urllib.request.Request(
            BASE_URL + method, data=json.dumps(body).encode(), headers=headers, method='POST'
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:  # 400 — в том числе неверная подпись
            log.warning('Lunda %s: HTTP %d: %s', method, error.code, error.read()[:300])
            raise ApiError(f'Lunda ответила HTTP {error.code}') from error
        except http.client.HTTPException as error:  # оборванный ответ, битый HTTP; это не OSError
            raise ApiError(f'ответ Lunda оборвался: {error!r}') from error
        try:
            data = json.loads(raw.decode())
        except ValueError as error:  # вместо JSON — например, HTML-страница прокси
            raise ApiError(f'ответ Lunda — не JSON: {error!r}') from error
        log.debug('Lunda %s %s: %.1f с', method, params, time.monotonic() - started)
        time.sleep(self.request_delay)
        return data
