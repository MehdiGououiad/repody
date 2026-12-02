"""Async SQLAlchemy 2.1 engine, pgvector codec hook, and base model."""

import typing
from functools import cache
from typing import Any

from pgvector.asyncpg import register_vector
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from repody_common.db import (
    DEFAULT_TYPE_ANNOTATION_MAP,
    NAMING_CONVENTION,
    CreatedAt,
    UtcDateTime,
    make_async_engine,
    make_metadata,
    make_session_factory,
)
from repody_fraud.settings import get_settings

__all__ = [
    "NAMING_CONVENTION",
    "Base",
    "CreatedAt",
    "UtcDateTime",
    "get_engine",
    "get_session_factory",
]


class Base(DeclarativeBase):
    """Base ORM model for ``repody_fraud``."""

    metadata = make_metadata()
    type_annotation_map: typing.ClassVar = dict(DEFAULT_TYPE_ANNOTATION_MAP)


def _register_pgvector(dbapi_conn: Any, _record: Any) -> None:
    dbapi_conn.run_async(register_vector)


@cache
def get_engine() -> AsyncEngine:
    """Create the async Postgres + pgvector engine lazily."""
    settings = get_settings()
    return make_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        on_connect=_register_pgvector,
    )


@cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the shared async session factory."""
    return make_session_factory(get_engine())
