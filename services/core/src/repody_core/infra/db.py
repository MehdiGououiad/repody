"""Async SQLAlchemy 2.1 engine, sessions, and declarative base for ``repody_core``."""

import typing
from functools import cache

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from repody_common.db import (
    DEFAULT_TYPE_ANNOTATION_MAP,
    NAMING_CONVENTION,
    CreatedAt,
    UpdatedAt,
    UtcDateTime,
    make_async_engine,
    make_metadata,
    make_session_factory,
)
from repody_core.settings import get_settings

__all__ = [
    "NAMING_CONVENTION",
    "Base",
    "CreatedAt",
    "UpdatedAt",
    "UtcDateTime",
    "get_engine",
    "get_session_factory",
]


class Base(DeclarativeBase):
    """Base model with explicit naming conventions and strict Literal CHECK constraints."""

    metadata = make_metadata()
    type_annotation_map: typing.ClassVar = dict(DEFAULT_TYPE_ANNOTATION_MAP)


@cache
def get_engine() -> AsyncEngine:
    """Create the async engine lazily so schema/tests import cleanly without Postgres."""
    settings = get_settings()
    return make_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


@cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the shared async session factory."""
    return make_session_factory(get_engine())
