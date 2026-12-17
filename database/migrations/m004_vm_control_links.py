"""Record which VM Control record each linked Hermes row belongs to."""

from __future__ import annotations

import aiosqlite


async def upgrade(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vm_control_links (
            external_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            remote_updated_at TEXT
        )
        """
    )
    await conn.commit()
