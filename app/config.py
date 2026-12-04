"""Конфигурация через .env: чтение и fail-fast валидация (R1)."""

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки бота. Читаются из окружения (docker compose env_file) и .env.

    Любое отсутствующее или неверное значение — ошибка запуска (fail fast).
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    bot_token: str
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
            raise ValueError(
                "OWNER_TELEGRAM_ID должен быть целым положительным числом "
                f"(Telegram ID владельца), получено: {value!r}"
            ) from None
        if number <= 0:
            raise ValueError(
                "OWNER_TELEGRAM_ID должен быть целым положительным числом "
                f"(Telegram ID владельца), получено: {value!r}"
            )
        return number


def load_settings() -> Settings:
    """Прочитать настройки; при ошибке завершить запуск с понятным текстом."""
    return Settings()  # type: ignore[call-arg]
