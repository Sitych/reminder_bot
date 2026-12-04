"""Тесты fail-fast конфигурации (R1: понятная ошибка вместо запуска)."""

import pytest

from app.config import Settings


def make_env(**overrides):
    env = {
        "BOT_TOKEN": "123:abc",
        "OWNER_TELEGRAM_ID": "42",
        "TZ": "",
        "DATABASE_URL": "",
        "REDIS_URL": "",
    }
    env.update(overrides)
    return {key: value for key, value in env.items() if value != ""}


def test_valid_env_loads_with_defaults():
    settings = Settings(**make_env())
    # SecretStr: значение доступно только через get_secret_value()
    assert settings.bot_token.get_secret_value() == "123:abc"
    assert "123:abc" not in str(settings.bot_token)
    assert settings.owner_telegram_id == 42
    assert settings.tz == "Europe/Moscow"
    assert settings.database_url == "sqlite+aiosqlite:////data/reminder.db"
    assert settings.redis_url == "redis://redis:6379/0"


def test_missing_token_fails_fast():
    with pytest.raises(Exception) as exc_info:
        Settings(**make_env(BOT_TOKEN=None))
    assert "bot_token" in str(exc_info.value).lower()


def test_empty_token_fails_fast():
    with pytest.raises(Exception) as exc_info:
        Settings(**make_env(BOT_TOKEN=""))
    assert "bot_token" in str(exc_info.value).lower()


@pytest.mark.parametrize("bad_id", ["not-a-number", "0", "-5"])
def test_bad_owner_id_fails_fast_with_clear_text(bad_id):
    with pytest.raises(Exception) as exc_info:
        Settings(**make_env(OWNER_TELEGRAM_ID=bad_id))
    message = str(exc_info.value)
    assert "OWNER_TELEGRAM_ID" in message
    # текст ошибки называет поле и объясняет, что нужно
    assert "положительн" in message
