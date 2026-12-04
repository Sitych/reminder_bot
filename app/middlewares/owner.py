"""Фильтр владельца: чужие апдейты молча пропускаются (R2, раздел 2 PRD)."""

import logging

from aiogram import BaseMiddleware

logger = logging.getLogger(__name__)


class OwnerMiddleware(BaseMiddleware):
    """Outer middleware на все типы апдейтов: владелец проходит, остальные молча нет.

    Апдейт без пользователя (посты каналов, групповые события) тоже пропускается
    молча: запись уровня DEBUG, без ответа и без ERROR.
    """

    def __init__(self, owner_id: int) -> None:
        self.owner_id = owner_id

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None:
            logger.debug("Update без пользователя пропущен: %r", event)
            return None
        if user.id != self.owner_id:
            logger.debug(
                "Update от постороннего пользователя (id=%s) молча пропущен", user.id
            )
            return None
        return await handler(event, data)
