import io
import json
from datetime import date
from typing import Any

import pytest

from tennis_booking import api_client
from tennis_booking.api_client import CalendarApi
from tennis_booking.config import ApiSettings
from tennis_booking.responses import ApiError
from tests.samples import HARD, HARD_COURT_1, HARD_FROM_4, load_fixture


@pytest.fixture
def api_responses(monkeypatch: pytest.MonkeyPatch):
    """Заменяет HTTP-вызов: отдаёт заданные ответы по очереди и записывает отправленные запросы."""
    queue: list[dict[str, Any]] = []
    sent: list = []

    def urlopen(request, timeout):
        sent.append(request)
        return io.BytesIO(json.dumps(queue.pop(0)).encode())

    monkeypatch.setattr(api_client.urllib.request, 'urlopen', urlopen)

    def respond_with(*responses: dict[str, Any]) -> list:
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

    assert (week.first_day, len(week.slots)) == (
        date(2026, 12, 13),
        5,
    )  # ответ разобран, подробности — в test_responses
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
    assert sorted(club.title for club in clubs) == ['КРЫТЫЕ КОРТЫ ГРУНТ', 'КРЫТЫЕ КОРТЫ ХАРД']


def test_clubs_raises_on_is_error(api, api_responses):
    sent = api_responses({'isError': True, 'Message': 'Неверный ключ'})

    with pytest.raises(ApiError, match='Неверный ключ'):
        api.clubs()
    assert len(sent) == 1  # повторяется только недоступность 1С


def test_clubs_retries_once_when_1c_is_unavailable(api, api_responses):
    sent = api_responses(load_fixture('error_1c_unavailable.json'), load_fixture('default_response.json'))

    clubs = api.clubs()

    assert len(sent) == 2
    assert sent[0].data == sent[1].data
    assert sorted(club.title for club in clubs) == ['КРЫТЫЕ КОРТЫ ГРУНТ', 'КРЫТЫЕ КОРТЫ ХАРД']


def test_clubs_raises_when_1c_is_still_unavailable_after_retry(api, api_responses):
    sent = api_responses(load_fixture('error_1c_unavailable.json'), load_fixture('error_1c_unavailable.json'))

    with pytest.raises(ApiError, match='Сервер временно не доступен'):
        api.clubs()
    assert len(sent) == 2
