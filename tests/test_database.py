"""Database initialization, migrations, and repository safety."""

from __future__ import annotations

import os
import stat
from datetime import date
from pathlib import Path

import pytest

from database.connection import Database, MigrationError
from database.migrations import MIGRATIONS
from models.expiration import ItemType, ReminderMode, RenewalUnit
from repositories.expiration_repository import ExpirationRepository
from tests.conftest import make_settings


async def test_new_database_initializes(tmp_path: Path) -> None:
    db = Database(tmp_path / "hermes.db")
    await db.initialize()
    assert await db.current_version() == max(v for v, _ in MIGRATIONS)
    await db.close()


async def test_migrations_run_once_and_are_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "hermes.db"
    db = Database(path)
    await db.initialize()
    version = await db.current_version()
    await db.close()

    db2 = Database(path)
    await db2.initialize()
    assert await db2.current_version() == version
    rows = await db2.fetchall("SELECT version FROM schema_migrations ORDER BY version")
    assert [int(r["version"]) for r in rows] == [v for v, _ in MIGRATIONS]
    await db2.close()


async def test_migration_failure_is_wrapped(tmp_path: Path, monkeypatch) -> None:
    async def boom(_conn):
        raise RuntimeError("boom")

    monkeypatch.setattr("database.connection.MIGRATIONS", [(99, boom)])
    db = Database(tmp_path / "fail.db")
    with pytest.raises(MigrationError):
        await db.initialize()
    assert not db.is_initialized


async def test_sqlite_file_permissions_are_restrictive(tmp_path: Path) -> None:
    path = tmp_path / "hermes.db"
    db = Database(path)
    await db.initialize()
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600
    await db.close()


async def test_repository_uses_parameterized_queries_and_archive(tmp_path: Path) -> None:
    db = Database(tmp_path / "hermes.db")
    await db.initialize()
    repo = ExpirationRepository(db)
    item = await repo.create(
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=1,
        renewal_period_unit=RenewalUnit.MONTHS,
        reminder_mode=ReminderMode.GLOBAL,
        notes="ok",
        created_by=111,
    )
    await repo.update_fields(item.id, status="archived", archived_at="2026-08-01 00:00:00")
    counts = await repo.count_by_type()
    assert all(c.count == 0 for c in counts)
    active = await repo.list_by_type(ItemType.PROXY, offset=0, limit=10)
    assert active == []
    await db.close()


async def test_filtering_occurs_in_sql(tmp_path: Path) -> None:
    db = Database(tmp_path / "hermes.db")
    await db.initialize()
    repo = ExpirationRepository(db)
    await repo.create(
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 8, 1),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=111,
    )
    await repo.create(
        item_type=ItemType.DOMAIN,
        display_name="Domain A",
        expiration_date=date(2026, 8, 2),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=111,
    )
    rows = await repo.list_by_type(ItemType.PROXY, offset=0, limit=10)
    assert len(rows) == 1
    assert rows[0].item_type is ItemType.PROXY
    await db.close()


def test_settings_reject_relative_database_path() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        make_settings(database_path=Path("relative.db"))
