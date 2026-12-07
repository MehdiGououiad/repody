"""Async Unit of Work binding Postgres RLS context to a composed ``SqlCoreStore``."""

from types import TracebackType

from sqlalchemy.ext.asyncio import AsyncSession

from repody_core.infra import db
from repody_core.infra.repository import SqlCoreStore


class SqlUnitOfWork:
    """Manage a request- or task-scoped async SQLAlchemy session with explicit RLS context."""

    def __init__(self, *, tenant_id: str | None = None, is_platform_admin: bool = False) -> None:
        self._tenant_id = tenant_id
        self._is_platform_admin = is_platform_admin
        self._session: AsyncSession | None = None
        self._store: SqlCoreStore | None = None

    async def __aenter__(self) -> SqlCoreStore:
        self._session = db.get_session_factory()()
        db.bind_rls_context(
            self._session,
            tenant_id=self._tenant_id,
            is_platform_admin=self._is_platform_admin,
        )
        self._store = SqlCoreStore(self._session)
        return self._store

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._session is not None:
            if exc_type is not None:
                await self._session.rollback()
            await self._session.close()
            self._session = None
            self._store = None
