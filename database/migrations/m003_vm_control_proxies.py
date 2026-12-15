"""Add a stable VM Control link and allow an unknown expiration date.

Existing rows are copied unchanged. ``external_source`` and ``external_id``
stay null for records that were created inside Hermes. ``expiration_date``
becomes nullable so a VM Control proxy with no renewal date is not stored as
a past date.
"""

from __future__ import annotations

import aiosqlite

_NEW_TABLE = """
CREATE TABLE expiration_items_v3 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    expiration_date TEXT,
    renewal_period_value INTEGER,
    renewal_period_unit TEXT NOT NULL DEFAULT 'none',
    status TEXT NOT NULL DEFAULT 'active',
    reminder_mode TEXT NOT NULL DEFAULT 'global',
    notes TEXT,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT,
    external_source TEXT,
    external_id TEXT
)
"""

_COPY = """
INSERT INTO expiration_items_v3 (
    id, item_type, display_name, expiration_date,
    renewal_period_value, renewal_period_unit, status, reminder_mode,
    notes, created_by, created_at, updated_at, archived_at,
    external_source, external_id
)
SELECT
    id, item_type, display_name, expiration_date,
    renewal_period_value, renewal_period_unit, status, reminder_mode,
    notes, created_by, created_at, updated_at, archived_at,
    NULL, NULL
FROM expiration_items
"""

_INDEXES = (
    """
    CREATE INDEX IF NOT EXISTS idx_exp_items_type_status
        ON expiration_items(item_type, status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_exp_items_expiration
        ON expiration_items(expiration_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_exp_items_status_exp
        ON expiration_items(status, expiration_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_exp_items_name
        ON expiration_items(display_name)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_exp_items_external
        ON expiration_items(external_source, external_id)
        WHERE external_source IS NOT NULL AND external_id IS NOT NULL
    """,
)


async def _tables(conn: aiosqlite.Connection) -> set[str]:
    cursor = await conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    return {str(row[0]) for row in await cursor.fetchall()}


async def _columns(conn: aiosqlite.Connection, table: str) -> set[str]:
    cursor = await conn.execute(f"PRAGMA table_info({table})")
    return {str(row[1]) for row in await cursor.fetchall()}


async def _count(conn: aiosqlite.Connection, table: str) -> int:
    cursor = await conn.execute(f"SELECT COUNT(*) FROM {table}")
    row = await cursor.fetchone()
    return int(row[0]) if row else 0


async def upgrade(conn: aiosqlite.Connection) -> None:
    # PRAGMA foreign_keys is ignored inside a transaction.
    await conn.commit()
    await conn.execute("PRAGMA foreign_keys = OFF")
    try:
        tables = await _tables(conn)
        if "expiration_items" in tables and "expiration_items_v3" not in tables:
            columns = await _columns(conn, "expiration_items")
            if "external_source" not in columns:
                await conn.execute(_NEW_TABLE)
                await conn.execute(_COPY)
                old_count = await _count(conn, "expiration_items")
                new_count = await _count(conn, "expiration_items_v3")
                if old_count != new_count:
                    await conn.execute("DROP TABLE expiration_items_v3")
                    raise RuntimeError("expiration migration row count mismatch")
                await conn.execute("DROP TABLE expiration_items")
                await conn.execute(
                    "ALTER TABLE expiration_items_v3 RENAME TO expiration_items"
                )
        elif "expiration_items_v3" in tables and "expiration_items" not in tables:
            await conn.execute(
                "ALTER TABLE expiration_items_v3 RENAME TO expiration_items"
            )

        for statement in _INDEXES:
            await conn.execute(statement)

        cursor = await conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM expiration_items"
        )
        row = await cursor.fetchone()
        max_id = int(row[0]) if row else 0
        # sqlite_sequence has no UNIQUE constraint, so update the existing row.
        existing = await conn.execute(
            "SELECT 1 FROM sqlite_sequence WHERE name = 'expiration_items'"
        )
        if await existing.fetchone():
            await conn.execute(
                "UPDATE sqlite_sequence SET seq = ? WHERE name = 'expiration_items'",
                (max_id,),
            )
        else:
            await conn.execute(
                "INSERT INTO sqlite_sequence(name, seq) VALUES ('expiration_items', ?)",
                (max_id,),
            )
        await conn.commit()
    finally:
        await conn.execute("PRAGMA foreign_keys = ON")
