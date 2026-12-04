"""Тесты бота: ответ-заглушка владельцу, сборка dispatcher'а, fail-fast запуска."""

import pytest

from app import bot
from app.config import Settings
from app.middlewares.owner import OwnerMiddleware


class FakeMessage:
    """Минимальный двойник Message: записывает ответы."""

    def __init__(self):
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))


def make_settings(**overrides):
    defaults = {"bot_token": "123:test-token", "owner_telegram_id": 42}
    defaults.update(overrides)
    return Settings(**defaults)


async def test_any_owner_message_gets_plain_reply():
    """Любое сообщение владельца получает текст «Бот на связи», без кнопок (Q3)."""
    message = FakeMessage()
    await bot.handle_any_message(message)
    assert message.answers == [("Бот на связи", {})]


def test_dispatcher_uses_redis_fsm_and_owner_filter():
    """FSM-хранилище — Redis (раздел 3.1 PRD); фильтр владельца — на все апдейты."""
    dp = bot.build_dispatcher(make_settings())
    assert type(dp.storage).__name__ == "RedisStorage"
    outer = list(dp.update.outer_middleware)
    assert any(isinstance(m, OwnerMiddleware) for m in outer)


def test_main_fails_fast_on_bad_config(monkeypatch, caplog):
    """Неверная конфигурация: понятная ошибка в логах и завершение без запуска (AC4)."""
    monkeypatch.setenv("BOT_TOKEN", "")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "abc")
    with pytest.raises(SystemExit) as exc_info:
        bot.main()
    assert exc_info.value.code == 1
    assert "Неверная конфигурация" in caplog.text
