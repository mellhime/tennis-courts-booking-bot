import http.client
import io
import json
import logging
from typing import Any

import pytest

from tennis_booking.config import ApiSettings
from tennis_booking.sources import ApiError
from tennis_booking.sources.reservi import api as api_client
from tennis_booking.sources.reservi.api import CalendarApi
from tennis_booking.sources.reservi.responses import parse_clubs, parse_week
from tests.sources.reservi.samples import HARD, HARD_COURT_1, HARD_FROM_4, load_fixture


@pytest.fixture
def api_responses(monkeypatch: pytest.MonkeyPatch):
    """Заменяет HTTP-вызов: отдаёт заданные ответы по очереди и записывает отправленные запросы."""
    queue: list[dict[str, Any] | bytes | Exception] = []  # bytes — сырое тело, Exception — сбой HTTP
    sent: list = []

    def urlopen(request, timeout):
        sent.append(request)
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(response if isinstance(response, bytes) else json.dumps(response).encode())

    monkeypatch.setattr(api_client.urllib.request, 'urlopen', urlopen)

    def respond_with(*responses: dict[str, Any] | bytes | Exception) -> list:
        queue.extend(responses)
        return sent

    return respond_with


@pytest.fixture
def api() -> CalendarApi:
    return CalendarApi(
        ApiSettings(url='https://api.example.test/json/v2/', key='test-key'), request_delay=0, retry_delay=0
    )


def test_free_slots_sends_widget_request(api, api_responses):
    sent = api_responses(load_fixture('hard_week1_free_slots.json'))

    week = api.free_slots(HARD_COURT_1, week=1)

    assert week == parse_week(load_fixture('hard_week1_free_slots.json'), HARD_COURT_1)  # разбор — в test_responses
    [request] = sent
    assert request.full_url == 'https://api.example.test/json/v2/'
    assert request.get_method() == 'POST'
    assert request.get_header('Content-type') == 'text/plain;charset=UTF-8'
    assert json.loads(request.data) == {
        'method': 'getFitCalendar',
        'params': {
            'salonId': HARD.id,
            'calendarType': 'rent',
            'getAll': 'N',
            'one_list': True,
            'week_current': 1,
            'service_id': HARD_FROM_4.id,
            'room_id': HARD_COURT_1.id,
        },
        'lang': 'ru',
        'host_type': '',
        'api_key': 'test-key',
    }


def test_clubs_requests_without_club_service_and_room(api, api_responses):
    sent = api_responses(load_fixture('default_response.json'))

    clubs = api.clubs()

    params = json.loads(sent[0].data)['params']
    assert params['salonId'] == ''
    assert 'service_id' not in params
    assert 'room_id' not in params
    assert clubs == parse_clubs(load_fixture('default_response.json'))


def test_clubs_raises_on_is_error(api, api_responses):
    sent = api_responses({'isError': True, 'Message': 'Неверный ключ'})

    with pytest.raises(ApiError, match='Неверный ключ'):
        api.clubs()
    assert len(sent) == 1  # повторяется только недоступность 1С


def test_clubs_retries_once_when_1c_is_unavailable(api, api_responses, caplog):
    sent = api_responses(load_fixture('error_1c_unavailable.json'), load_fixture('default_response.json'))

    clubs = api.clubs()

    assert len(sent) == 2
    assert sent[0].data == sent[1].data
    assert clubs == parse_clubs(load_fixture('default_response.json'))
    assert [r.levelname for r in caplog.records] == ['WARNING']
    assert 'Сервер временно не доступен' in caplog.text and 'повтор' in caplog.text


def test_requests_are_logged_at_debug_without_api_key(api, api_responses, caplog):
    caplog.set_level(logging.DEBUG, logger='tennis_booking')
    api_responses(load_fixture('hard_week1_free_slots.json'))

    api.free_slots(HARD_COURT_1, week=1)

    assert HARD_COURT_1.id in caplog.text and "'week_current': 1" in caplog.text
    assert 'test-key' not in caplog.text


def test_clubs_raises_when_1c_is_still_unavailable_after_retry(api, api_responses):
    sent = api_responses(load_fixture('error_1c_unavailable.json'), load_fixture('error_1c_unavailable.json'))

    with pytest.raises(ApiError, match='Сервер временно не доступен'):
        api.clubs()
    assert len(sent) == 2


@pytest.mark.parametrize(
    ('response', 'error'),
    [
        (b'<html>502 Bad Gateway</html>', 'не JSON'),
        (b'\xff\xfe', 'не JSON'),
        (http.client.IncompleteRead(b'{"arClub"', 100), 'оборвался'),
    ],
)
def test_unreadable_response_is_api_error(api, api_responses, response, error):
    api_responses(response)

    with pytest.raises(ApiError, match=error):
        api.clubs()
