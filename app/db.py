"""Доступ к SQLite: async engine, PRAGMA WAL + busy_timeout, create_all при старте (R3)."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.models import Base

BUSY_TIMEOUT_MS = 5000


def create_engine(database_url: str) -> AsyncEngine:
    """Создать async engine; каждому соединению назначаются PRAGMA (раздел 5 PRD)."""
    engine = create_async_engine(database_url)

    # каталог под файл базы (например ./data) создается при первом старте
    database_path = engine.url.database
    if database_path and database_path != ":memory:":
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)

    from sqlalchemy import event

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cursor.close()

    return engine


async def init_db(engine: AsyncEngine) -> None:
    """Создать схему идемпотентно (create_all) — тикет 09 добавит events тем же механизмом."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
