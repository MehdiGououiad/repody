"""Async SQLAlchemy 2.1 engine, sessions, and declarative base for ``repody_core``."""

import typing
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import cache
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Session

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
    "account_session",
    "bind_rls_context",
    "get_engine",
    "get_session_factory",
    "system_session",
]


class Base(DeclarativeBase):
    """Base model with explicit naming conventions and strict Literal CHECK constraints."""

    metadata = make_metadata()
    type_annotation_map: typing.ClassVar = dict(DEFAULT_TYPE_ANNOTATION_MAP)


def bind_rls_context(
    session: AsyncSession, *, tenant_id: str | None, is_platform_admin: bool
) -> None:
    """Attach transaction-local RLS context so every transaction on ``session`` sets ``SET LOCAL``."""
    session.info["rls_tenant_id"] = tenant_id or ""
    session.info["rls_is_platform_admin"] = "true" if is_platform_admin else "false"


@event.listens_for(Session, "after_begin")
def _apply_rls_on_begin(session: Session, _transaction: Any, connection: Any) -> None:
    if "rls_is_platform_admin" not in session.info:
        return
    connection.execute(
        text(
            "SELECT set_config('app.tenant_id', :tenant_id, true), "
            "set_config('app.is_platform_admin', :is_admin, true)"
        ),
        {
            "tenant_id": str(session.info.get("rls_tenant_id", "")),
            "is_admin": str(session.info.get("rls_is_platform_admin", "false")),
        },
    )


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


@asynccontextmanager
async def system_session() -> AsyncGenerator[AsyncSession]:
    """Yield a platform-admin session, for upkeep across every account (crons, recovery).

    Work for one case uses :func:`account_session` instead.
    """
    async with get_session_factory()() as session:
        bind_rls_context(session, tenant_id=None, is_platform_admin=True)
        yield session


@asynccontextmanager
async def account_session(account_id: str | None) -> AsyncGenerator[AsyncSession]:
    """Yield a session limited by RLS to one account's rows, for work done on that account's behalf.

    A case without an account (single tenancy, or a platform admin's tenant-less case) is visible
    only to the platform-admin context, as in the API, so it gets the system identity.
    """
    async with get_session_factory()() as session:
        bind_rls_context(session, tenant_id=account_id, is_platform_admin=account_id is None)
        yield session
