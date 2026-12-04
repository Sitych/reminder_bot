"""Бот: long polling, фильтр владельца, ответ-заглушка, FSM в Redis (R2)."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import Message
from pydantic import ValidationError

from app.config import Settings, load_settings
from app.db import create_engine, init_db
from app.middlewares.owner import OwnerMiddleware

logger = logging.getLogger(__name__)

ScaffoldReply = "Бот на связи"


async def handle_any_message(message: Message) -> None:
    """Любое сообщение владельца получает короткое подтверждение, без кнопок.

    Тикет 03 заменит его главным меню; тикеты 04 и 11 добавят свои функции.
    """
    await message.answer(ScaffoldReply)


def build_dispatcher(settings: Settings) -> Dispatcher:
    """Dispatcher с FSM в Redis, фильтром владельца на все апдейты и ответ-заглушкой."""
    storage = RedisStorage.from_url(settings.redis_url)
    dp = Dispatcher(storage=storage)

    # внешняя middleware на ВСЕ типы апдейтов: владелец проходит, прочие молча нет
    dp.update.outer_middleware(OwnerMiddleware(settings.owner_telegram_id))
    dp.message.register(handle_any_message)
    return dp


async def run(settings: Settings) -> None:
    """Создать схему, поднять dispatcher с Redis-FSM и уйти в long polling."""
    engine = create_engine(settings.database_url)
    await init_db(engine)
    logger.info("Схема SQLite применена: %s", settings.database_url)

    bot = Bot(token=settings.bot_token.get_secret_value())
    dp = build_dispatcher(settings)

    logger.info("Бот запущен, владелец: id=%s", settings.owner_telegram_id)
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await dp.storage.close()
        await engine.dispose()

def main() -> None:
    """Точка входа: логи на stdout, fail fast при неверной конфигурации (AC4)."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = load_settings()
    except ValidationError as error:
        logger.error("Неверная конфигурация, бот не запускается: %s", error)
        raise SystemExit(1) from error
    asyncio.run(run(settings))
