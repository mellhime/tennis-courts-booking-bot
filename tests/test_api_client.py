import io
import json
from pathlib import Path
from typing import Any

import pytest

import api_client
from api_client import ApiError, call_calendar, debug_data

FIXTURES = Path(__file__).parent / 'fixtures'


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


@pytest.fixture
def fake_api(monkeypatch: pytest.MonkeyPatch):
    """Replace the HTTP call with a canned response and record the sent requests."""
    monkeypatch.setenv('API_URL', 'https://api.example.test/json/v2/')
    monkeypatch.setenv('API_KEY', 'test-key')
    monkeypatch.setattr(api_client, 'REQUEST_DELAY', 0)
    sent = []
    state = {'response': {}}

    def urlopen(request, timeout):
        sent.append(request)
        return io.BytesIO(json.dumps(state['response']).encode())

    monkeypatch.setattr(api_client.urllib.request, 'urlopen', urlopen)

    def respond_with(response: dict[str, Any]) -> list:
        state['response'] = response
        return sent

    return respond_with


def test_call_calendar_sends_widget_request(fake_api):
    sent = fake_api(load_fixture('hard_week1_free_slots.json'))

    call_calendar('club-id', week=1, service_id='service-id', room_id='room-id')

    [request] = sent
    assert request.full_url == 'https://api.example.test/json/v2/'
    assert request.get_method() == 'POST'
    assert request.get_header('Content-type') == 'text/plain;charset=UTF-8'
    assert json.loads(request.data) == {
        'method': 'getFitCalendar',
        'params': {
            'salonId': 'club-id',
            'calendarType': 'rent',
            'getAll': 'N',
            'one_list': True,
            'week_current': 1,
            'service_id': 'service-id',
            'room_id': 'room-id',
        },
        'lang': 'ru',
        'host_type': '',
        'api_key': 'test-key',
    }


def test_call_calendar_omits_service_and_room_when_not_given(fake_api):
    sent = fake_api(load_fixture('default_response.json'))

    call_calendar()

    params = json.loads(sent[0].data)['params']
    assert params['salonId'] == ''
    assert 'service_id' not in params
    assert 'room_id' not in params


def test_call_calendar_returns_parsed_response(fake_api):
    fixture = load_fixture('hard_week1_free_slots.json')
    fake_api(fixture)

    assert call_calendar('club-id') == fixture


def test_call_calendar_raises_on_is_error(fake_api):
    fake_api({'isError': True, 'Message': 'Неверный ключ'})

    with pytest.raises(ApiError, match='Неверный ключ'):
        call_calendar()


def test_call_calendar_raises_when_1c_is_unavailable(fake_api):
    fake_api(load_fixture('error_1c_unavailable.json'))

    with pytest.raises(ApiError):
        call_calendar()


def test_response_lists_all_clubs():
    clubs = load_fixture('default_response.json')['arClub']

    assert sorted(club['title'] for club in clubs.values()) == ['КРЫТЫЕ КОРТЫ ГРУНТ', 'КРЫТЫЕ КОРТЫ ХАРД']


def test_debug_data_returns_services_and_rooms():
    response = load_fixture('hard_week0.json')

    services = debug_data(response, 'rental_services')
    rooms = debug_data(response, 'rental_rooms')

    assert [service['title'].strip() for service in services] == [
        'Крытый корт Хард  от 4 человек',
        'Крытый корт Хард до 4 человек',
    ]
    assert [room['title'] for room in rooms] == [f'Корт №{n}' for n in range(1, 11)]


def test_debug_data_returns_free_slots():
    slots = debug_data(load_fixture('hard_week1_free_slots.json'), 'rental_times')

    assert len(slots) == 5
    assert all(not slot['is_busy'] for slot in slots)
    assert all('2026-12-13' <= slot['date_time'] <= '2026-12-20 23:59' for slot in slots)


def test_debug_data_returns_empty_list_for_week_without_slots():
    assert debug_data(load_fixture('hard_week5_january_empty.json'), 'rental_times') == []
