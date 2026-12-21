"""HTTP-клиент API календаря 1С:Фитнес: запрос, повтор, ошибки API.

Разбор ответов — в responses.py, устройство API — в docs/reservi.md.
"""

import http.client
import json
import logging
import time
import urllib.request

from tennis_booking.config import ApiSettings
from tennis_booking.models import Club, Court, Service, Week
from tennis_booking.sources import ApiError
from tennis_booking.sources.reservi.responses import Json, parse_clubs, parse_courts, parse_services, parse_week

HEADERS = {
    'Content-Type': 'text/plain;charset=UTF-8',
    'Origin': 'https://tenniscentre-spartak.ru',
    'Referer': 'https://tenniscentre-spartak.ru/',
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36'
    ),
}

log = logging.getLogger(__name__)


def calendar_request(
    api_key: str, club_id: str = '', week: int = 0, service_id: str | None = None, room_id: str | None = None
) -> Json:
    """Тело запроса getFitCalendar, как у виджета. Без service_id и room_id API подставит первые тариф и корт."""
    params = {
        'salonId': club_id,
        'calendarType': 'rent',
        'getAll': 'N',
        'one_list': True,
        'week_current': week,
        'service_id': service_id,
        'room_id': room_id,
    }
    return {
        'method': 'getFitCalendar',
        'params': {name: value for name, value in params.items() if value is not None},
        'lang': 'ru',
        'host_type': '',
        'api_key': api_key,
    }


class CalendarApi:
    def __init__(self, settings: ApiSettings, request_delay: float = 0.5, retry_delay: float = 60) -> None:
        self.settings = settings
        self.request_delay = request_delay
        self.retry_delay = retry_delay  # пауза перед повтором, когда 1С временно недоступна

    def clubs(self) -> list[Club]:
        return parse_clubs(self._call())

    def services(self, club: Club) -> list[Service]:
        return parse_services(self._call(club.id), club)

    def courts(self, club: Club, service: Service) -> list[Court]:
        """Корты клуба, доступные по тарифу `service`; по нему же потом запрашиваются слоты."""
        return parse_courts(self._call(club.id, service_id=service.id), club, service)

    def free_slots(self, court: Court, week: int) -> Week:
        """Свободные слоты корта за неделю `week` от сегодняшнего дня (0 — текущая)."""
        return parse_week(self._call(court.club.id, week, court.service.id, court.id), court)

    def _call(
        self, club_id: str = '', week: int = 0, service_id: str | None = None, room_id: str | None = None
    ) -> Json:
        body = calendar_request(self.settings.key, club_id, week, service_id, room_id)
        data = self._post(body)
        if data.get('error'):  # «1С: Сервер временно не доступен, повторите попытку через минуту» — один повтор
            log.warning('%s — повтор через %.0f с', data.get('Message'), self.retry_delay)
            time.sleep(self.retry_delay)
            data = self._post(body)

        if data.get('isError') or data.get('error'):
            raise ApiError(data.get('Message') or 'unknown API error')
        return data

    def _post(self, body: Json) -> Json:
        started = time.monotonic()
        request = urllib.request.Request(
            self.settings.url, data=json.dumps(body).encode(), headers=HEADERS, method='POST'
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except http.client.HTTPException as error:  # оборванный ответ, битый HTTP; это не OSError
            raise ApiError(f'ответ API оборвался: {error!r}') from error
        try:
            data = json.loads(raw.decode())
        except ValueError as error:  # вместо JSON — например, HTML-страница прокси
            raise ApiError(f'ответ API — не JSON: {error!r}') from error
        log.debug('getFitCalendar %s: %.1f с', body['params'], time.monotonic() - started)  # без api_key
        time.sleep(self.request_delay)
        return data
