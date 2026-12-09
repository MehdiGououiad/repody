"""The migrated database matches the models: tables, columns, indexes and CHECK constraints."""

import asyncio
import re
import subprocess
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

from repody_core.infra import models

_CORE = Path(__file__).resolve().parents[1]


async def test_alembic_finds_nothing_to_migrate(database: None) -> None:
    check = [sys.executable, "-m", "alembic", "check"]
    result = await asyncio.to_thread(
        subprocess.run, check, cwd=_CORE, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


async def test_an_older_release_leaves_a_newer_schema_alone(owner_session: AsyncSession) -> None:
    """A rollback: the database is at a revision a newer release added and this one doesn't have."""
    version = text("SELECT version_num FROM alembic_version")
    current = (await owner_session.execute(version)).scalar_one()
    await owner_session.execute(
        text("UPDATE alembic_version SET version_num = '9999_from_a_newer_release'")
    )
    await owner_session.commit()
    try:
        upgrade = [sys.executable, "-m", "alembic", "upgrade", "head"]
        result = await asyncio.to_thread(
            subprocess.run, upgrade, cwd=_CORE, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "9999_from_a_newer_release, newer than this release" in result.stderr
        assert (await owner_session.execute(version)).scalar_one() == "9999_from_a_newer_release"
    finally:
        await owner_session.execute(
            text("UPDATE alembic_version SET version_num = :current"), {"current": current}
        )
        await owner_session.commit()


async def test_every_model_check_constraint_exists(db_session: AsyncSession) -> None:
    """Alembic's autogenerate doesn't compare CHECK constraints: compare them here."""
    dialect = postgresql.dialect()
    declared = {
        (table.name, match.group(1))
        for table in models.Base.metadata.sorted_tables
        for match in re.finditer(
            r"CONSTRAINT (\S+) CHECK", str(CreateTable(table).compile(dialect=dialect))
        )
    }
    rows = await db_session.execute(
        text(
            "SELECT conrelid::regclass::text, conname FROM pg_constraint "
            "WHERE contype = 'c' AND conrelid <> 0"
        )
    )
    assert declared == {(table, name) for table, name in rows}
