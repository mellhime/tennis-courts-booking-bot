"""Разбор ответов getFitCalendar в модели: чистые функции без сети. Устройство ответа — в docs/api.md."""

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from tennis_booking.models import Club, Court, Service, Slot, Week

DATE_TIME = '%Y-%m-%d %H:%M'

type Json = dict[str, Any]


class ApiError(Exception):
    """API вернуло ответ, которому нельзя доверять."""


def parse_clubs(response: Json) -> list[Club]:
    clubs = response.get('arClub')
    if not clubs:
        raise ApiError('в ответе нет списка клубов arClub')
    return _parse('клуб', clubs.values(), lambda raw: Club(id=raw['id'], title=raw['title']))


def parse_services(response: Json, club: Club) -> list[Service]:
    services = _parse(
        'услуга',
        debug_data(response, 'rental_services', club_id=club.id),
        lambda raw: Service(id=raw['id'], title=raw['title'].strip(), price=int(raw['price'])),
    )
    if not services:
        raise ApiError(f'{club.title}: нет услуг аренды')
    return services


def parse_courts(response: Json, club: Club, service: Service) -> list[Court]:
    rooms = debug_data(response, 'rental_rooms', club_id=club.id, service_id=service.id)
    courts = _parse('корт', rooms, lambda raw: Court(club=club, id=raw['id'], title=raw['title'], service=service))
    if not courts:
        raise ApiError(f'{club.title}: нет кортов по тарифу «{service.title}»')
    return courts


def parse_week(response: Json, court: Court) -> Week:
    """Свободные слоты корта и дни, которые API на самом деле запросил у 1С."""
    times = debug_data(response, 'rental_times', club_id=court.club.id, service_id=court.service.id, room_id=court.id)
    sent = response['_debug']['rental_times'][0]['data_send']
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


def debug_data(response: Json, key: str, **expected: str) -> list[Json]:
    """Возвращает `data` вызова 1С `key`, проверив, что он сделан для ожидаемых ID.

    Для неизвестных ID API молча подставляет значения по умолчанию, поэтому расхождение в `data_send` — ошибка.
    """
    if response.get('_debug') is None:
        raise ApiError('в ответе нет _debug — похоже, отладочный вывод отключили, нужен разбор SLIDER.LIST')
    calls = response['_debug'].get(key)
    if not calls:
        raise ApiError(f'в ответе нет _debug.{key}')
    sent = calls[0].get('data_send') or {}
    for name, value in expected.items():
        if sent.get(name) != value:
            raise ApiError(f'{key}: API подставил {name}={sent.get(name)!r} вместо {value!r}')
    api_response = calls[0].get('data_resp') or {}
    if not api_response.get('result'):
        raise ApiError(f'{key}: 1С вернула result={api_response.get("result")!r}')
    data = api_response.get('data')
    if not isinstance(data, list):  # пустой ответ 1С — [], а не отсутствие data: иначе ошибка сошла бы за «слотов нет»
        raise ApiError(f'{key}: 1С вернула data типа {type(data).__name__} вместо списка')
    return data


def _parse[Raw, Model](kind: str, items: Iterable[Raw], build: Callable[[Raw], Model]) -> list[Model]:
    try:
        return [build(item) for item in items]
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f'неожиданная структура ответа ({kind}): {error!r}') from error
