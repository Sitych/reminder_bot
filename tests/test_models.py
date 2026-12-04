"""Тесты схемы payments (раздел 4 PRD + Data Model спеки 0001)."""

import datetime

import aiosqlite
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import create_engine as create_app_engine
from app.db import init_db
from app.models import Payment, PaymentCategory, PaymentPeriodicity, PaymentType

D_FIRST = datetime.date(2026, 1, 5)
D_NEXT = datetime.date(2026, 12, 5)
D_LATE = datetime.date(2027, 12, 5)

EXPECTED_COLUMNS = {
    "id",
    "name",
    "category",
    "type",
    "periodicity",
    "ndays",
    "amount",
    "first_due_date",
    "next_due_date",
    "last_reminded_for_date",
    "remaining_balance",
    "remaining_count",
    "end_date",
    "active",
}


def valid_payment(**overrides):
    """Корректный платеж: конечный, раз в месяц."""
    payload = {
        "name": "Ипотека Сбер",
        "category": PaymentCategory.MORTGAGE,
        "type": PaymentType.FINITE,
        "periodicity": PaymentPeriodicity.MONTH,
        "amount": 25_000,
        "first_due_date": D_FIRST,
        "next_due_date": D_NEXT,
        "remaining_balance": 275_000,
        "remaining_count": 11,
        "end_date": D_NEXT,
        "active": True,
    }
    payload.update(overrides)
    return payload


async def add_and_commit(engine, payload):
    async with async_sessionmaker(engine)() as session:
        session.add(Payment(**payload))
        await session.commit()


@pytest.fixture
async def db_path(tmp_path):
    """Временный файл базы."""
    return tmp_path / "reminder.db"


@pytest.fixture
async def db_engine(db_path):
    """Движок с примененной схемой на временном файле; закрывается после теста."""
    engine = create_app_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    yield engine
    await engine.dispose()


async def test_schema_has_exactly_prd_fields(db_engine):
    """Таблица payments содержит ровно поля раздела 4 PRD, включая last_reminded_for_date."""
    async with aiosqlite.connect(db_engine.url.database) as conn:
        async with conn.execute("PRAGMA table_info(payments)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
    assert columns == EXPECTED_COLUMNS


async def test_indexes_include_active_next_due(db_engine):
    """Индекс (active, next_due_date) создан (под скан напоминаний, тикет 07)."""
    async with aiosqlite.connect(db_engine.url.database) as conn:
        async with conn.execute("PRAGMA index_list(payments)") as cursor:
            indexes = {row[1] for row in await cursor.fetchall()}
        async with conn.execute(
            "PRAGMA index_info(ix_payments_active_next_due)"
        ) as cursor:
            indexed = [row[2] for row in await cursor.fetchall()]
    assert "ix_payments_active_next_due" in indexes
    assert indexed == ["active", "next_due_date"]


async def test_valid_finite_payment_is_accepted(db_engine):
    """Корректный конечный платеж сохраняется."""
    await add_and_commit(db_engine, valid_payment())
    async with async_sessionmaker(db_engine)() as session:
        result = await session.execute(sa.select(sa.func.count()).select_from(Payment))
        count = result.scalar_one()
    assert count == 1


async def test_last_reminded_for_date_is_nullable(db_engine):
    """Бесконечный платеж без напоминаний сохраняется (поля finite обязательны NULL)."""
    async with async_sessionmaker(db_engine)() as session:
        session.add(
            Payment(
                name="Интернет",
                category=PaymentCategory.SHARED_EXPENSES,
                type=PaymentType.INFINITE,
                periodicity=PaymentPeriodicity.MONTH,
                amount=700,
                first_due_date=datetime.date(2026, 1, 1),
                next_due_date=datetime.date(2027, 1, 1),
                active=True,
            )
        )
        await session.commit()


@pytest.mark.parametrize(
    "overrides",
    [
        # категория вне четырех значений PRD
        {"category": "подписки"},
        {"category": "ипотека "},
        # тип и периодичность вне своих значений
        {"type": "loan"},
        {"periodicity": "quarterly"},
        # сумма меньше 1
        {"amount": 0},
        {"amount": -100},
        # ndays вне 1..365 при periodicity='ndays'
        {"periodicity": PaymentPeriodicity.NDAYS, "ndays": 0},
        {"periodicity": PaymentPeriodicity.NDAYS, "ndays": 366},
        {"periodicity": PaymentPeriodicity.NDAYS, "ndays": None},
        # ndays задан, хотя периодичность не ndays
        {"ndays": 10},
        # поля конечного платежа у бесконечного
        {"type": PaymentType.INFINITE, "remaining_balance": 1000},
        {"type": PaymentType.INFINITE, "remaining_count": 5},
        {"type": PaymentType.INFINITE, "end_date": D_LATE},
    ],
)
async def test_check_constraints_reject_invalid_values(db_engine, overrides):
    async with async_sessionmaker(db_engine)() as session:
        session.add(Payment(**valid_payment(**overrides)))
        with pytest.raises(sa.exc.IntegrityError):
            await session.commit()


async def test_engine_creates_missing_database_directory(tmp_path):
    """Движок сам создает каталог для файла базы (например ./data при первом старте)."""
    nested = tmp_path / "data" / "sub"
    engine = create_app_engine(f"sqlite+aiosqlite:///{nested}/reminder.db")
    await init_db(engine)
    assert (nested / "reminder.db").exists()
    await engine.dispose()


async def test_wal_mode_and_busy_timeout(db_engine):
    """PRAGMA journal_mode = wal и busy_timeout = 5000 на соединении приложения (AC7)."""
    async with db_engine.connect() as conn:
        journal_mode = (await conn.execute(sa.text("PRAGMA journal_mode"))).scalar()
        busy_timeout = (await conn.execute(sa.text("PRAGMA busy_timeout"))).scalar()
    assert journal_mode == "wal"
    assert busy_timeout == 5000
