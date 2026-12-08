import logging

import pytest

from tennis_booking import config


@pytest.fixture
def basic_config(monkeypatch):
    """Перехватывает logging.basicConfig, чтобы тест не менял настройку логов всего процесса."""
    calls = []
    monkeypatch.setattr(config.logging, 'basicConfig', lambda **kwargs: calls.append(kwargs))
    return calls


def test_configure_logging_uses_log_level(basic_config, monkeypatch):
    monkeypatch.setenv('LOG_LEVEL', 'debug')

    config.configure_logging()

    assert basic_config[0]['level'] == 'DEBUG'
    assert all(logging.getLogger(name).level == logging.WARNING for name in config.QUIET_LOGGERS)


def test_configure_logging_defaults_to_info(basic_config, monkeypatch):
    monkeypatch.delenv('LOG_LEVEL', raising=False)

    config.configure_logging()

    assert basic_config[0]['level'] == 'INFO'


def test_secrets_are_masked_in_messages_and_tracebacks(basic_config, monkeypatch):
    monkeypatch.setenv('TG_TOKEN', '123:secret-token')
    monkeypatch.setenv('API_KEY', 'secret-api-key')
    config.configure_logging()
    [handler] = basic_config[0]['handlers']
    try:
        raise RuntimeError('ключ secret-api-key не подошёл')
    except RuntimeError as error:
        record = logging.LogRecord(
            'telegram.ext.ExtBot',
            logging.DEBUG,
            __file__,
            1,
            'Set Bot API URL: https://api.telegram.org/bot%s',
            ('123:secret-token',),
            (type(error), error, error.__traceback__),
        )

    text = handler.format(record)

    assert 'https://api.telegram.org/bot***' in text
    assert 'ключ *** не подошёл' in text
    assert '123:secret-token' not in text and 'secret-api-key' not in text
