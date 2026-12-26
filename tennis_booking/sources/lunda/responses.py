"""Разбор ответов API бронирования Lunda в модели: чистые функции без сети. Устройство ответа — в docs/lunda.md."""

from datetime import date, datetime
from typing import Any

from tennis_booking.models import Club, Court, Service, Slot
from tennis_booking.sources import ApiError

type Json = dict[str, Any]


def parse_max_date(response: Json) -> date:
    """Последний день, на который открыта запись, из ответа available-dates."""
    try:
        return date.fromisoformat(response['result']['maxDate'])
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f'неожиданный ответ «Связиста» available-dates: {error!r}') from error


def parse_slot_times(response: Json, club: Club, day: date) -> list[datetime]:
    """Время начала свободных слотов `club` на `day` из ответа available-slots.

    Слоты другого клуба или дня — ApiError: такому ответу нельзя доверять.
    """
    try:
        times: list[datetime] = []
        for club_slots in response['result']['clubSlots']:
            if club_slots['club']['uid'] != club.id:
                raise ApiError(f'«Связист» вернул слоты клуба {club_slots["club"]["uid"]} вместо {club.id}')
            for group in club_slots['slotGroups']:
                times += [datetime.fromisoformat(slot['slot']) for slot in group['slots']]
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f'неожиданный ответ «Связиста» available-slots: {error!r}') from error
    for starts_at in times:
        if starts_at.date() != day:
            raise ApiError(f'«Связист» вернул слот {starts_at:%d.%m %H:%M} на запрос {day:%d.%m}')
    return times


def parse_offers(response: Json, club: Club, starts_at: datetime, length_min: int) -> list[Slot]:
    """Слоты на `starts_at` из ответа offers: по одному на свободную категорию кортов, с её ценой.

    Корт — категория («Крытые одиночные корты»): номеров кортов Lunda не отдаёт. Цена — базовая, без надбавки за
    число игроков; тариф — вариант надбавки с нулевой ценой («Менее 4 человек»), как самый дешёвый тариф у «Спартака».
    """
    try:
        slots: list[Slot] = []
        for offer in response['result']['oneCourtOffers']:
            [category] = offer['categories']  # у цены одна категория; больше — непонятно, к какой она относится
            [base] = [item for item in category['tariffModifier']['items'] if item['price'] == 0]
            service = Service(id=base['uid'], title=base['name'], price=offer['price'])
            court = Court(club=club, id=category['categoryCode'], title=category['categoryName'], service=service)
            slots.append(Slot(court=court, starts_at=starts_at, length_min=length_min, price=offer['price']))
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f'неожиданный ответ «Связиста» offers: {error!r}') from error
    return slots
