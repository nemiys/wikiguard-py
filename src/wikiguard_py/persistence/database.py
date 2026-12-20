"""Async SQLAlchemy setup — the Postgres connection every model builds on."""

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from wikiguard_py.settings import settings

engine = create_async_engine(settings.database_url)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


# Shared with models.py, which declares the constraint for a new database.
FIRED_ALERT_UNIQUE_NAME = "uq_fired_alerts_rule_event"

# create_all only creates missing tables; it never changes one that already exists. The project
# has no migration tool, so a database created before ADR-0008 gets the event_id column and its
# unique index here. Both statements are no-ops on a database that already has them, including
# one that create_all has just built (the constraint's index carries the same name).
_UPGRADE_STATEMENTS = (
    "ALTER TABLE fired_alerts ADD COLUMN IF NOT EXISTS event_id VARCHAR",
    f"CREATE UNIQUE INDEX IF NOT EXISTS {FIRED_ALERT_UNIQUE_NAME} "
    "ON fired_alerts (rule_type, rule_id, event_id)",
)


class Base(DeclarativeBase):
    pass


async def create_tables() -> None:
    # Local import: a model only registers itself onto Base.metadata once its
    # module has actually been imported somewhere. Importing it here — not at
    # the top of this file, which would be circular (models.py imports Base
    # from here) — guarantees create_all sees every model, regardless of
    # what the caller happened to import first.
    from wikiguard_py.persistence import models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for statement in _UPGRADE_STATEMENTS:
            await conn.execute(text(statement))


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session
