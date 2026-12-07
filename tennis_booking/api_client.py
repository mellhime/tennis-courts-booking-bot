"""HTTP-клиент API календаря 1С:Фитнес. Устройство API — в docs/api.md."""

import json
import time
import urllib.request
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from tennis_booking.config import ApiSettings
from tennis_booking.models import Club, Court, Service, Slot, Week

HEADERS = {
    'Content-Type': 'text/plain;charset=UTF-8',
    'Origin': 'https://tenniscentre-spartak.ru',
    'Referer': 'https://tenniscentre-spartak.ru/',
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36'
    ),
}

DATE_TIME = '%Y-%m-%d %H:%M'

type Json = dict[str, Any]


class ApiError(Exception):
    """API вернуло ответ, которому нельзя доверять."""


class CalendarApi:
    def __init__(self, settings: ApiSettings, request_delay: float = 0.5) -> None:
        self.settings = settings
        self.request_delay = request_delay

    def clubs(self) -> list[Club]:
        clubs = self._call().get('arClub')
        if not clubs:
            raise ApiError('в ответе нет списка клубов arClub')
        return _parse('клуб', clubs.values(), lambda raw: Club(id=raw['id'], title=raw['title']))

    def services(self, club: Club) -> list[Service]:
        response = self._call(club.id)
        services = _parse('услуга', debug_data(response, 'rental_services', club_id=club.id), _service)
        if not services:
            raise ApiError(f'{club.title}: нет услуг аренды')
        return services

    def courts(self, club: Club, service: Service) -> list[Court]:
        """Корты клуба, доступные по тарифу `service`; по нему же потом запрашиваются слоты."""
        response = self._call(club.id, service_id=service.id)
        rooms = debug_data(response, 'rental_rooms', club_id=club.id, service_id=service.id)
        return _parse('корт', rooms, lambda raw: Court(club=club, id=raw['id'], title=raw['title'], service=service))

    def free_slots(self, court: Court, week: int) -> Week:
        """Свободные слоты корта за неделю `week` от сегодняшнего дня (0 — текущая)."""
        response = self._call(court.club.id, week, court.service.id, court.id)
        expected = {'club_id': court.club.id, 'service_id': court.service.id, 'room_id': court.id}
        times = debug_data(response, 'rental_times', **expected)
        sent = response['_debug']['rental_times'][0]['data_send']  # уже сверен в debug_data
        slots = _parse(
            'слот',
            (raw for raw in times if not raw.get('is_busy')),
            lambda raw: Slot(
                court=court,
                starts_at=datetime.strptime(raw['date_time'], DATE_TIME),
                length_min=int(raw['seance_length']),
                price=int(raw['price']),
            ),
        )
        [(first_day, last_day)] = _parse(
            'окно недели',
            [sent],
            lambda raw: (
                datetime.strptime(raw['start_date'], DATE_TIME).date(),
                datetime.strptime(raw['end_date'], DATE_TIME).date(),
            ),
        )
        return Week(first_day=first_day, last_day=last_day, slots=tuple(slots))

    def _call(
        self, club_id: str = '', week: int = 0, service_id: str | None = None, room_id: str | None = None
    ) -> Json:
        params: Json = {
            'salonId': club_id,
            'calendarType': 'rent',
            'getAll': 'N',
            'one_list': True,
            'week_current': week,
        }
        if service_id:
            params['service_id'] = service_id
        if room_id:
            params['room_id'] = room_id

        body = {
            'method': 'getFitCalendar',
            'params': params,
            'lang': 'ru',
            'host_type': '',
            'api_key': self.settings.key,
        }
        request = urllib.request.Request(
            self.settings.url, data=json.dumps(body).encode(), headers=HEADERS, method='POST'
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode())
        time.sleep(self.request_delay)

        if data.get('isError') or data.get('error'):
            raise ApiError(data.get('Message') or 'unknown API error')
        if data.get('_debug') is None:
            raise ApiError('в ответе нет _debug — похоже, отладочный вывод отключили, нужен разбор SLIDER.LIST')
        return data


def debug_data(response: Json, key: str, **expected: str) -> list[Json]:
    """Возвращает `data` вызова 1С `key`, проверив, что он сделан для ожидаемых ID.

    Для неизвестных ID API молча подставляет значения по умолчанию, поэтому расхождение в `data_send` — ошибка.
    """
    calls = (response.get('_debug') or {}).get(key)
    if not calls:
        raise ApiError(f'в ответе нет _debug.{key}')
    sent = calls[0].get('data_send') or {}
    for name, value in expected.items():
        if sent.get(name) != value:
            raise ApiError(f'{key}: API подставил {name}={sent.get(name)!r} вместо {value!r}')
    api_response = calls[0].get('data_resp') or {}
    if not api_response.get('result'):
        raise ApiError(f'{key}: 1С вернула result={api_response.get("result")!r}')
    return api_response.get('data') or []


def _service(raw: Json) -> Service:
    return Service(id=raw['id'], title=raw['title'].strip(), price=int(raw['price']))


def _parse[Raw, Model](kind: str, items: Iterable[Raw], build: Callable[[Raw], Model]) -> list[Model]:
    try:
        return [build(item) for item in items]
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f'неожиданная структура ответа ({kind}): {error!r}') from error
