"""Ссылка на запись в виджете «Спартака»; откуда взят формат — в docs/reservi.md, раздел «Ссылка на запись»."""

from datetime import date
from urllib.parse import quote

from tennis_booking.models import Court


def booking_url(court: Court, day: date) -> str:
    """Сетка дня `day` для клуба и тарифа `court`. Для всех кортов клуба адрес один: до корта он не сужается."""
    params = {
        'club_id': court.club.id,
        'type': 'rent',
        'service_id': court.service.id,
        'show_type': 'day',  # без него `day` роняет API клуба
        'day': day.isoformat(),
    }
    # После #, а не ?: на ?day= сайт отвечает 404
    fragment = '&'.join(f'{name}={quote(value, safe="")}' for name, value in params.items())
    return f'https://tenniscentre-spartak.ru/arenda/#{fragment}'
