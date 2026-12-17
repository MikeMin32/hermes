"""The SQLite rehearsal migrates a copy and refuses the production file."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts.rehearse_sqlite_migrate import main, migrate_copy


def _versioned_copy(path: Path, version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE expiration_items (id INTEGER PRIMARY KEY, display_name TEXT)")
    con.execute("CREATE TABLE sent_reminders (id INTEGER PRIMARY KEY)")
    con.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)")
    con.execute("INSERT INTO expiration_items (display_name) VALUES ('secret customer')")
    con.execute("INSERT INTO sent_reminders (id) VALUES (1)")
    con.executemany(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, '2026-12-17')",
        [(item,) for item in range(1, version + 1)],
    )
    con.commit()
    con.close()


def test_refuses_production_path() -> None:
    assert main(["/var/lib/hermes-relay/hermes.db"]) == 2


def test_refuses_path_outside_rehearsal(tmp_path: Path) -> None:
    database = tmp_path / "hermes.db"
    database.write_text("")
    assert main([str(database)]) == 2


def test_old_schema_is_not_rewritten(tmp_path: Path) -> None:
    database = tmp_path / "rehearsal" / "hermes.db"
    _versioned_copy(database, 2)
    assert main([str(database)]) == 2
    con = sqlite3.connect(database)
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    con.close()
    assert "vm_control_links" not in tables


async def test_subscription_migration_keeps_rows(tmp_path: Path) -> None:
    database = tmp_path / "rehearsal" / "hermes.db"
    _versioned_copy(database, 3)
    report = await migrate_copy(database)
    assert report["schema_version_before"] == 3
    assert report["schema_version_after"] == 4
    assert report["expiration_items"] == 1
    assert report["sent_reminders"] == 1
    assert report["rows_unchanged"] is True
    assert report["vm_control_links"] == 0
    assert report["subscription_create_intents"] == 0
    again = await migrate_copy(database)
    assert again["schema_version_before"] == 4
    assert again["expiration_items"] == 1
    assert again["sent_reminders"] == 1
    encoded = str(report)
    assert "secret customer" not in encoded
