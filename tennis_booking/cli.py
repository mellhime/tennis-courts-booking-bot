"""CLI для ручной проверки: свободные корты на дату и открыта ли запись на месяц. Параметры — в --help."""

import argparse
import json
import sys
from datetime import date, datetime

from tennis_booking.api_client import CalendarApi
from tennis_booking.config import api_settings, configure_logging, load_env_file
from tennis_booking.court_service import CourtService, moscow_now
from tennis_booking.models import MonthCheck, Slot
from tennis_booking.responses import ApiError

WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']


def format_day(day: date, slots: list[Slot]) -> str:
    header = f'{day:%d.%m} ({WEEKDAYS[day.weekday()]})'
    if not slots:
        return f'{header}: свободных слотов нет.'
    lines = [
        f'{slot.starts_at:%H:%M}  {slot.court.club.title:<24} {slot.court.title:<9} {slot.price}₽' for slot in slots
    ]
    return '\n'.join([f'{header}: {len(slots)} свободных слотов', *lines])


def format_month(result: MonthCheck) -> str:
    if not result.is_open:
        return f'{result.month:%m.%Y}: свободных слотов нет, запись не открыта или всё занято.'
    slot = result.first_slot
    return (
        f'{result.month:%m.%Y}: запись открыта. Первый найденный слот — {slot.starts_at:%d.%m %H:%M}, '
        f'{slot.court.club.title}, {slot.court.title}, {slot.price}₽'
    )


def month_check_dict(result: MonthCheck) -> dict[str, object]:
    return {
        'month': f'{result.month:%Y-%m}',
        'is_open': result.is_open,
        'first_slot': result.first_slot.to_dict() if result.first_slot else None,
    }


def iso_day(value: str) -> date:
    """Тип аргумента: ArgumentTypeError argparse печатает как есть, иначе в ошибке видно имя функции."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'нужна дата YYYY-MM-DD, получено {value!r}') from None


def year_month(value: str) -> date:
    try:
        return datetime.strptime(value, '%Y-%m').date()
    except ValueError:
        raise argparse.ArgumentTypeError(f'нужен месяц YYYY-MM, получено {value!r}') from None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Свободные корты ТЦ «Спартак» по самому дешёвому тарифу клуба')
    parser.add_argument('--json', action='store_true', help='вывести JSON вместо текста')
    commands = parser.add_subparsers(dest='command', required=True)
    day = commands.add_parser('day', help='свободные слоты на дату')
    day.add_argument('day', type=iso_day, help='дата, YYYY-MM-DD')
    month = commands.add_parser('month', help='открыта ли запись на месяц: есть ли в нём хоть один свободный слот')
    month.add_argument('month', type=year_month, help='месяц, YYYY-MM')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file()
    configure_logging()
    print(f'[{moscow_now():%Y-%m-%d %H:%M} МСК] Проверяю…', file=sys.stderr)
    try:
        service = CourtService(CalendarApi(api_settings()))
        if args.command == 'day':
            slots = service.slots_on(args.day)
            output = [slot.to_dict() for slot in slots] if args.json else format_day(args.day, slots)
        else:
            result = service.check_month(args.month)
            output = month_check_dict(result) if args.json else format_month(result)
    except (ApiError, OSError, ValueError, RuntimeError) as e:
        print(f'Ошибка: {e}', file=sys.stderr)
        return 1

    print(json.dumps(output, ensure_ascii=False, indent=2) if args.json else output)
    return 0


if __name__ == '__main__':
    sys.exit(main())
