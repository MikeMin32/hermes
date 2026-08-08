"""Adapt reminder defaults to the UTC daily-digest model.

Additive only: does not drop tables or delete expiration records. Old
``sent_reminders`` rows remain for history; new sends use kind ``daily``.
"""

from __future__ import annotations

import aiosqlite

UPGRADE_SQL = """
-- Normalize global rules to the single start-window marker used by newer code.
UPDATE reminder_rules
SET offsets_json = '[7]',
    daily_after_expiration = 1,
    updated_at = datetime('now')
WHERE scope = 'global' AND item_id IS NULL;

-- Ensure a notification-time setting exists. Do not overwrite custom values.
INSERT INTO app_settings(key, value, updated_at)
SELECT 'notification_time', '07:30', datetime('now')
WHERE NOT EXISTS (
    SELECT 1 FROM app_settings WHERE key = 'notification_time'
);
"""


async def upgrade(conn: aiosqlite.Connection) -> None:
    await conn.executescript(UPGRADE_SQL)
