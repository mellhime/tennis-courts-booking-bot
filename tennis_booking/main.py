"""Точка входа бота `courts-bot`: собирает зависимости и запускает long polling."""

from tennis_booking.bot.app import CourtsBot
from tennis_booking.config import (
    DB_FILE,
    api_settings,
    configure_logging,
    load_env_file,
    lunda_settings,
    telegram_settings,
)
from tennis_booking.sources.lunda.api import LundaApi
from tennis_booking.sources.lunda.source import LundaSource
from tennis_booking.sources.reservi.api import CalendarApi
from tennis_booking.sources.reservi.source import ReserviSource
from tennis_booking.storage import Storage


def main() -> None:
    load_env_file()
    configure_logging()
    telegram = telegram_settings()
    reservi = ReserviSource(CalendarApi(api_settings()))
    bot = CourtsBot(reservi, LundaSource(LundaApi(lunda_settings())), Storage(DB_FILE), telegram.owner_chat_id)
    bot.application(telegram.token).run_polling()


if __name__ == '__main__':
    main()
