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
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subscription_create_intents (
            user_id INTEGER NOT NULL,
            item_type TEXT NOT NULL,
            display_name TEXT NOT NULL,
            expiration_date TEXT NOT NULL,
            subscription_id TEXT NOT NULL,
            PRIMARY KEY (user_id, item_type, display_name, expiration_date)
        )
        """
    )
    await conn.commit()
