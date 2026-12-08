"""Точка входа бота `courts-bot`: собирает зависимости и запускает long polling."""

from tennis_booking.api_client import CalendarApi
from tennis_booking.config import api_settings, configure_logging, load_env_file, telegram_settings
from tennis_booking.court_service import CourtService
from tennis_booking.telegram_bot import CourtsBot


def main() -> None:
    load_env_file()
    configure_logging()
    telegram = telegram_settings()
    bot = CourtsBot(CourtService(CalendarApi(api_settings())), telegram.owner_chat_id)
    bot.application(telegram.token).run_polling()


if __name__ == '__main__':
    main()
