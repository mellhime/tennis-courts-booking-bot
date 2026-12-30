"""Ссылка на запись в виджете Lunda; формат — в docs/lunda.md, раздел «Ссылка на запись»."""

from urllib.parse import quote

from tennis_booking.models import Club


def booking_url(club: Club) -> str:
    """Запись на теннисные корты `club`. Дня в адресе нет: виджет его не читает, день выбирают в нём самом."""
    params = {
        'preferredClubs': club.id,
        'sportType': 'TENNIS',  # у клуба есть и зал ОФП
    }
    query = '&'.join(f'{name}={quote(value, safe="")}' for name, value in params.items())
    return f'https://app.lundapadel.ru/create-booking-web?{query}'
