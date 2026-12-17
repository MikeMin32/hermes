"""Apply the Hermes subscription migration to a rehearsal copy of SQLite.

The command refuses the production database. It creates the two subscription
link tables and does not change expiration items or sent reminders.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from database.connection import Database

PRODUCTION = Path("/var/lib/hermes-relay/hermes.db")
COUNTED = ("expiration_items", "sent_reminders")
LINK_TABLES = ("vm_control_links", "subscription_create_intents")


class RehearsalRefusal(Exception):
    """The requested database is not an isolated rehearsal copy."""


def assert_rehearsal_sqlite(path: Path) -> Path:
    if not path.is_absolute():
        raise RehearsalRefusal("Refusing a relative Hermes database path")
    resolved = path.resolve()
    if resolved == PRODUCTION:
        raise RehearsalRefusal("Refusing the production Hermes database")
    if "rehearsal" not in resolved.parts:
        raise RehearsalRefusal("Refusing a database path outside the rehearsal directory")
    if not resolved.is_file():
        raise RehearsalRefusal("Rehearsal database copy does not exist")
    return resolved


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _versions(path: Path) -> set[int]:
    con = _connect(path)
    try:
        found = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if found is None:
            return set()
        rows = con.execute("SELECT version FROM schema_migrations").fetchall()
        return {int(row[0]) for row in rows}
    finally:
        con.close()


def _count(path: Path, table: str) -> int | None:
    if table not in COUNTED and table not in LINK_TABLES:
        raise RehearsalRefusal("Refusing an unexpected table count")
    con = _connect(path)
    try:
        found = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if found is None:
            return None
        row = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0]) if row else 0
    finally:
        con.close()


async def migrate_copy(path: Path) -> dict[str, object]:
    resolved = assert_rehearsal_sqlite(path)
    applied = _versions(resolved)
    before_version = max(applied) if applied else 0
    before = {name: _count(resolved, name) for name in COUNTED}
    if before["expiration_items"] is None or before["sent_reminders"] is None:
        raise RehearsalRefusal("Rehearsal copy is missing the expiration tables")
    if not {1, 2, 3} <= applied:
        raise RehearsalRefusal(
            "Refusing because the proxy-sync migrations are not all recorded"
        )
    database = Database(resolved)
    try:
        await database.initialize()
        after_version = await database.current_version()
    finally:
        await database.close()
    after = {name: _count(resolved, name) for name in COUNTED}
    if after != before:
        raise RehearsalRefusal("Rehearsal migration changed expiration or reminder rows")
    return {
        "schema_version_before": before_version,
        "schema_version_after": after_version,
        "expiration_items": after["expiration_items"],
        "sent_reminders": after["sent_reminders"],
        "rows_unchanged": True,
        "vm_control_links": _count(resolved, "vm_control_links"),
        "subscription_create_intents": _count(resolved, "subscription_create_intents"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate a rehearsal copy of Hermes SQLite")
    parser.add_argument("database")
    args = parser.parse_args(argv)
    try:
        report = asyncio.run(migrate_copy(Path(args.database)))
    except RehearsalRefusal as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except sqlite3.Error:
        print("Could not read the rehearsal database", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
