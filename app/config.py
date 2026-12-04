"""Конфигурация через .env: чтение и fail-fast валидация (R1)."""

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Единый текст ошибки OWNER_TELEGRAM_ID (нечисловой и неположительный случаи).
OWNER_ID_ERROR = (
    "OWNER_TELEGRAM_ID должен быть целым положительным числом "
    "(Telegram ID владельца), получено: {value!r}"
)


class Settings(BaseSettings):
    """Настройки бота. Читаются из окружения (docker compose env_file) и .env.

    Любое отсутствующее или неверное значение — ошибка запуска (fail fast).
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # SecretStr: токен не попадает в repr/логи (N3 — секреты только через env).
    bot_token: SecretStr
    owner_telegram_id: int
    tz: str = "Europe/Moscow"
    database_url: str = "sqlite+aiosqlite:////data/reminder.db"
    redis_url: str = "redis://redis:6379/0"

    @field_validator("bot_token", mode="before")
    @classmethod
    def token_must_not_be_empty(cls, value):
        """Пустой или отсутствующий токен — понятная ошибка запуска (AC4)."""
        if value is None or not str(value).strip():
            raise ValueError(
                "BOT_TOKEN обязателен: токен бота от @BotFather не задан"
            )
        return value

    @field_validator("owner_telegram_id", mode="before")
    @classmethod
    def owner_id_must_be_positive_number(cls, value):
        """Нечисловой или неположительный ID владельца — понятная ошибка (AC4)."""
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError(OWNER_ID_ERROR.format(value=value)) from None
        if number <= 0:
            raise ValueError(OWNER_ID_ERROR.format(value=value))
        return number


def load_settings() -> Settings:
    """Прочитать настройки; при ошибке завершить запуск с понятным текстом."""
    return Settings()  # type: ignore[call-arg]
