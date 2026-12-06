"""Shared async SQLAlchemy 2.1 primitives for Repody services."""

import enum
import typing
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from sqlalchemy import DateTime, Enum, MetaData, String, event, func, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

DEFAULT_TYPE_ANNOTATION_MAP: dict[Any, Any] = {
    str: String(),
    typing.Literal: Enum(enum.Enum, native_enum=False, create_constraint=True, length=None),
}

UtcDateTime = Annotated[datetime, mapped_column(DateTime(timezone=True))]
CreatedAt = Annotated[datetime, mapped_column(DateTime(timezone=True), server_default=func.now())]
UpdatedAt = Annotated[
    datetime,
    mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
]


def make_metadata() -> MetaData:
    """Create an isolated ``MetaData`` instance with Repody's constraint naming convention."""
    return MetaData(naming_convention=NAMING_CONVENTION)


def make_async_engine(
    database_url: str,
    *,
    pool_size: int,
    max_overflow: int,
    on_connect: Callable[[Any, Any], None] | None = None,
) -> AsyncEngine:
    """Create a UTC-configured async SQLAlchemy engine safe behind transaction poolers."""
    engine = create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "server_settings": {"timezone": "UTC"},
        },
    )
    if on_connect is not None:
        event.listen(engine.sync_engine, "connect", on_connect)
    return engine


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create the standard async session factory with ``expire_on_commit=False``."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def set_local_tenant(
    session: AsyncSession,
    *,
    tenant_id: str | None,
    is_platform_admin: bool = False,
) -> None:
    """Bind transaction-local RLS context variables (``SET LOCAL`` via ``set_config(..., true)``).

    Must be called inside an open transaction on Postgres. Safe when called repeatedly in the
    same transaction; automatically cleared on COMMIT or ROLLBACK.
    """
    await session.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.is_platform_admin', :is_admin, true)"
        ),
        {
            "tenant_id": tenant_id or "",
            "is_admin": "true" if is_platform_admin else "false",
        },
    )
