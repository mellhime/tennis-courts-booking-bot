"""Точка входа бота `courts-bot`: собирает зависимости и запускает long polling."""

import logging

from tennis_booking.api_client import CalendarApi
from tennis_booking.config import api_settings, load_env_file, telegram_settings
from tennis_booking.court_service import CourtService
from tennis_booking.telegram_bot import CourtsBot


def main() -> None:
    logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s', level=logging.INFO)
    logging.getLogger('httpx').setLevel(logging.WARNING)  # httpx пишет в INFO URL запросов, а в них токен бота
    load_env_file()
    telegram = telegram_settings()
    bot = CourtsBot(CourtService(CalendarApi(api_settings())), telegram.owner_chat_id)
    bot.application(telegram.token).run_polling()


if __name__ == '__main__':
    main()
