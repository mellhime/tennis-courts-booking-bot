"""Модели расписания: площадки, клубы, тарифы аренды, корты, свободные слоты и результат проверки месяца."""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


class Venue(StrEnum):
    """Площадка со своим API расписания; значение — аргумент /courts и запись в базе."""

    SPARTAK = 'spartak'
    LUNDA = 'lunda'


@dataclass(frozen=True)
class Club:
    id: str
    title: str


@dataclass(frozen=True)
class Service:
    """Тариф аренды («до 4 человек», «от 4 человек»); свободные времена кортов у тарифов одинаковые, цены разные."""

    id: str
    title: str
    price: int


@dataclass(frozen=True)
class Court:
    club: Club
    id: str
    title: str
    service: Service  # тариф, по которому запрашиваются слоты и цены


@dataclass(frozen=True)
class Slot:
    court: Court
    starts_at: datetime  # московское время, как его отдаёт API
    length_min: int
    price: int

    def to_dict(self) -> dict[str, object]:
        return {
            'club': self.court.club.title,
            'court': self.court.title,
            'date_time': f'{self.starts_at:%Y-%m-%d %H:%M}',
            'length_min': self.length_min,
            'price': self.price,
            'service': self.court.service.title,
            'service_id': self.court.service.id,
            'room_id': self.court.id,
            'club_id': self.court.club.id,
        }


@dataclass(frozen=True)
class Week:
    """Свободные слоты корта за одну неделю API и дни, которые API на самом деле запросил у 1С."""

    first_day: date
    last_day: date
    slots: tuple[Slot, ...]


@dataclass(frozen=True)
class MonthCheck:
    month: date  # первое число месяца
    first_slot: Slot | None  # первый найденный свободный слот месяца

    @property
    def is_open(self) -> bool:
        return self.first_slot is not None
