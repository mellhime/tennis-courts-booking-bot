"""Project configuration loaded from environment and the local .env file."""
import os
from pathlib import Path
from typing import Optional


def _load_env_file() -> None:
    env_file = Path(__file__).with_name('.env')
    if not env_file.is_file():
        return

    for raw_line in env_file.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue

        key, separator, value = line.partition('=')
        if not separator:
            continue

        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_env_file()


def api_settings() -> tuple[str, str]:
    api_url = os.environ.get('API_URL')
    api_key = os.environ.get('API_KEY')
    if not api_url or not api_key:
        raise RuntimeError('API_URL и API_KEY должны быть заданы в .env или окружении')
    return api_url, api_key


def telegram_settings() -> tuple[Optional[str], Optional[str]]:
    return os.environ.get('TG_TOKEN'), os.environ.get('TG_CHAT_ID')
