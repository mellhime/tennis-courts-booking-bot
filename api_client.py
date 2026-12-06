"""HTTP client for the 1C:Fitness rental calendar API."""
import json
import time
import urllib.request

from config import api_settings


HEADERS = {
    'Content-Type': 'text/plain;charset=UTF-8',
    'Origin': 'https://tenniscentre-spartak.ru',
    'Referer': 'https://tenniscentre-spartak.ru/',
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36',
}
REQUEST_DELAY = 0.5


class ApiError(Exception):
    """Raised when the calendar API returns an unusable response."""


def call_calendar(club_id='', week=0, service_id=None, room_id=None):
    api_url, api_key = api_settings()
    params = {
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
        'api_key': api_key,
    }
    request = urllib.request.Request(
        api_url,
        data=json.dumps(body).encode(),
        headers=HEADERS,
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode())
    time.sleep(REQUEST_DELAY)

    if data.get('isError'):
        raise ApiError(data.get('Message') or 'unknown API error')
    if data.get('_debug') is None:
        raise ApiError('в ответе нет _debug — похоже, отладочный вывод отключили, нужен разбор SLIDER.LIST')
    return data


def debug_data(response, key):
    calls = response['_debug'].get(key)
    if not calls or not calls[0]['data_resp'].get('result'):
        return []
    return calls[0]['data_resp'].get('data') or []


def slot_key(slot):
    return f"{slot['club_id']}|{slot['room_id']}|{slot['date_time']}"


def collect_slots(weeks, surface=None, log=print):
    """Return free slots across courts for the requested number of weeks."""
    clubs = call_calendar()['arClub']
    slots = {}

    for club in clubs.values():
        if surface and surface.lower() not in club['title'].lower():
            continue
        services = debug_data(call_calendar(club['id']), 'rental_services')
        if not services:
            log(f"  {club['title']}: нет услуг аренды")
            continue

        rooms = {}
        for service in services:
            for room in debug_data(call_calendar(club['id'], service_id=service['id']), 'rental_rooms'):
                entry = rooms.setdefault(room['id'], {'room': room, 'service': service, 'services': []})
                entry['services'].append(f"{service['title'].strip()} — {service['price']}₽")

        log(f"  {club['title']}: {len(rooms)} кортов, {len(services)} услуг")
        for room_id, entry in rooms.items():
            room, service = entry['room'], entry['service']
            for week in range(weeks):
                response = call_calendar(club['id'], week, service['id'], room_id)
                for slot in debug_data(response, 'rental_times'):
                    if slot.get('is_busy'):
                        continue
                    free_slot = {
                        'club': club['title'],
                        'court': room['title'],
                        'date_time': slot['date_time'],
                        'length_min': slot['seance_length'],
                        'price': slot['price'],
                        'services': entry['services'],
                        'service_id': service['id'],
                        'room_id': room_id,
                        'club_id': club['id'],
                    }
                    slots[slot_key(free_slot)] = free_slot

    return sorted(slots.values(), key=lambda slot: (slot['date_time'], slot['club'], slot['court']))
