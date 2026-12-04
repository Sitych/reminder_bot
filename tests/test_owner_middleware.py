"""Тесты middleware-фильтра владельца (R2: чужие апдейты молча пропускаются)."""

import logging

import pytest

from app.middlewares.owner import OwnerMiddleware


class FakeHandler:
    """Записывает, был ли вызван следующий за middleware обработчик."""

    def __init__(self):
        self.called = False

    async def __call__(self, event, data):
        self.called = True
        return "handled"


class FakeUser:
    def __init__(self, user_id):
        self.id = user_id


OWNER_ID = 42


def make_data(user_id=None):
    """data, какой его собирает aiogram: event_from_user есть не у всех апдейтов."""
    data = {}
    if user_id is not None:
        data["event_from_user"] = FakeUser(user_id)
    return data


@pytest.fixture
def middleware():
    return OwnerMiddleware(OWNER_ID)


async def test_owner_update_passes_to_handler(middleware):
    handler = FakeHandler()
    result = await middleware(handler, object(), make_data(OWNER_ID))
    assert handler.called
    assert result == "handled"


async def test_foreign_user_update_is_silently_dropped(middleware, caplog):
    handler = FakeHandler()
    with caplog.at_level(logging.DEBUG):
        result = await middleware(handler, object(), make_data(999_999))
    assert not handler.called
    assert result is None
    # молча: DEBUG, но не ERROR и не WARNING
    assert caplog.records
    assert all(record.levelno == logging.DEBUG for record in caplog.records)


async def test_update_without_user_is_silently_dropped(middleware, caplog):
    """Апдейты без пользователя (посты каналов, групповые события) пропускаются."""
    handler = FakeHandler()
    with caplog.at_level(logging.DEBUG):
        result = await middleware(handler, object(), make_data(None))
    assert not handler.called
    assert result is None
    assert all(record.levelno == logging.DEBUG for record in caplog.records)


async def test_no_exception_on_any_update_shape(middleware):
    """Ни одна форма апдейта не вызывает исключений."""
    handler = FakeHandler()
    for data in ({}, {"event_from_user": None}, make_data(OWNER_ID), make_data(1)):
        await middleware(handler, object(), data)  # не должно поднять
