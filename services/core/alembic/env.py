"""Alembic environment for ``repody_core``."""

import asyncio
import logging
from logging.config import fileConfig

from alembic import context
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from repody_core.infra import models  # noqa: F401
from repody_core.infra.db import Base
from repody_core.settings import get_settings

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
log = logging.getLogger("alembic.env")


def get_url() -> str:
    """Return the configured ``repody_core`` database URL."""
    return get_settings().database_url.get_secret_value()


def run_migrations_offline() -> None:
    """Run migrations in offline SQL mode."""
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _newer_revisions(connection: Connection) -> list[str]:
    """Revisions in the database that this release doesn't know: a newer release migrated it."""
    known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
    try:
        current = MigrationContext.configure(connection).get_current_heads()
    finally:
        connection.rollback()  # end the read's implicit transaction: migrations begin their own
    return [revision for revision in current if revision not in known]


def do_run_migrations(connection: Connection) -> None:
    """Apply migrations against an active connection.

    A rollback runs an older release's migrator on a database a newer release already migrated.
    Migrations are expand/contract (a release only removes what the release before it stopped
    using), so the older release runs on the newer schema: leave the schema as it is.
    """
    if newer := _newer_revisions(connection):
        log.warning(
            "The database is at %s, newer than this release (head %s): a rollback. "
            "Leaving the schema as it is.",
            ", ".join(newer),
            ScriptDirectory.from_config(config).get_current_head(),
        )
        return
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run online migrations using asyncpg."""
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = get_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Entry point for online migrations."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
