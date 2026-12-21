import hashlib
import io
import json
import urllib.error
from datetime import UTC, date, datetime
from typing import Any

import pytest

from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda import api as api_client
from tennis_booking.sources.lunda.api import CLUB, SALT, LundaApi, signed_headers
from tennis_booking.sources.lunda.responses import parse_offers, parse_slot_times
from tests.sources.lunda.samples import load_fixture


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


def test_signature_matches_the_widget():
    # Пара, снятая с запроса виджета в браузере 15.12
    assert signed_headers(datetime(2026, 12, 15, 18, 35, 58, tzinfo=UTC)) == {
        'X-Date': 'Tue, 15 Dec 2026 18:35:58 GMT',
        'X-Api-Token': '93c93cc64ffc5860151278d78ce77e93f2d084adc609521e77e47c074e000122',
    }


def test_slot_times_sends_signed_widget_request(api_responses):
    sent = api_responses(load_fixture('available-slots-2026-12-18.json'))

    times = LundaApi(request_delay=0).slot_times(date(2026, 12, 18))

    assert times == parse_slot_times(load_fixture('available-slots-2026-12-18.json'), CLUB, date(2026, 12, 18))
    [request] = sent
    assert request.full_url == 'https://app.lundapadel.ru/api/booking2/available-slots'
    assert request.get_method() == 'POST'
    assert request.get_header('Content-type') == 'application/json'
    assert request.get_header('Accept-language') == 'ru-RU'
    stamp = request.get_header('X-date')
    assert request.get_header('X-api-token') == hashlib.sha256((stamp + SALT).encode()).hexdigest()
    assert json.loads(request.data) == {
        'parameters': {
            'system': 'WIDGET',
            'sportType': 'TENNIS',
            'courtsCount': 1,
            'duration': 60,
            'clubUids': [CLUB.id],
            'date': '2026-12-18',
        }
    }


def test_max_date_asks_available_dates_of_the_club(api_responses):
    sent = api_responses(load_fixture('available-dates.json'))

    assert LundaApi(request_delay=0).max_date() == date(2026, 12, 31)
    [request] = sent
    assert request.full_url == 'https://app.lundapadel.ru/api/booking2/available-dates'
    assert json.loads(request.data)['parameters']['preferredClubs'] == [CLUB.id]


def test_offers_requests_one_start_time(api_responses):
    sent = api_responses(load_fixture('offers-2026-12-18T08-00.json'))
    starts_at = datetime(2026, 12, 18, 8)

    slots = LundaApi(request_delay=0).offers(starts_at)

    assert slots == parse_offers(load_fixture('offers-2026-12-18T08-00.json'), CLUB, starts_at, 60)
    [request] = sent
    assert request.full_url == 'https://app.lundapadel.ru/api/booking2/offers'
    assert json.loads(request.data)['parameters'] == {
        'system': 'WIDGET',
        'sportType': 'TENNIS',
        'courtsCount': 1,
        'duration': 60,
        'clubUid': CLUB.id,
        'slot': '2026-12-18T08:00:00',
    }


def test_http_error_is_api_error_and_logged(api_responses, caplog):
    body = b'{"developerErrorMessage":"no mandatory result found"}'
    api_responses(urllib.error.HTTPError('https://x', 400, 'Bad Request', {}, io.BytesIO(body)))

    with pytest.raises(ApiError, match='HTTP 400'):
        LundaApi(request_delay=0).slot_times(date(2026, 12, 18))
    assert 'no mandatory result found' in caplog.text


def test_not_json_is_api_error(api_responses):
    api_responses(b'<html>502 Bad Gateway</html>')

    with pytest.raises(ApiError, match='не JSON'):
        LundaApi(request_delay=0).slot_times(date(2026, 12, 18))
