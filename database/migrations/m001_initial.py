"""Initial Expiration Registry schema."""

from __future__ import annotations

import aiosqlite

UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expiration_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    expiration_date TEXT NOT NULL,
    renewal_period_value INTEGER,
    renewal_period_unit TEXT NOT NULL DEFAULT 'none',
    status TEXT NOT NULL DEFAULT 'active',
    reminder_mode TEXT NOT NULL DEFAULT 'global',
    notes TEXT,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_exp_items_type_status
    ON expiration_items(item_type, status);
CREATE INDEX IF NOT EXISTS idx_exp_items_expiration
    ON expiration_items(expiration_date);
CREATE INDEX IF NOT EXISTS idx_exp_items_status_exp
    ON expiration_items(status, expiration_date);
CREATE INDEX IF NOT EXISTS idx_exp_items_name
    ON expiration_items(display_name);

CREATE TABLE IF NOT EXISTS reminder_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    item_id INTEGER,
    offsets_json TEXT NOT NULL,
    daily_after_expiration INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    UNIQUE(scope, item_id),
    FOREIGN KEY(item_id) REFERENCES expiration_items(id)
);

CREATE TABLE IF NOT EXISTS sent_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    expiration_date TEXT NOT NULL,
    reminder_kind TEXT NOT NULL,
    reminder_offset INTEGER NOT NULL,
    recipient_user_id INTEGER NOT NULL,
    sent_at TEXT NOT NULL,
    UNIQUE(
        item_id,
        expiration_date,
        reminder_kind,
        reminder_offset,
        recipient_user_id
    ),
    FOREIGN KEY(item_id) REFERENCES expiration_items(id)
);

CREATE INDEX IF NOT EXISTS idx_sent_reminders_item
    ON sent_reminders(item_id, expiration_date);

CREATE TABLE IF NOT EXISTS reminder_snoozes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    recipient_user_id INTEGER NOT NULL,
    remind_on TEXT NOT NULL,
    created_at TEXT NOT NULL,
    consumed_at TEXT,
    UNIQUE(item_id, recipient_user_id, remind_on),
    FOREIGN KEY(item_id) REFERENCES expiration_items(id)
);

CREATE INDEX IF NOT EXISTS idx_snoozes_due
    ON reminder_snoozes(remind_on, consumed_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    user_id INTEGER,
    action_type TEXT NOT NULL,
    record_id INTEGER,
    record_type TEXT,
    result_category TEXT NOT NULL,
    changed_fields TEXT,
    metadata_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_events_ts
    ON audit_events(timestamp);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


async def upgrade(connection: aiosqlite.Connection) -> None:
    await connection.executescript(UPGRADE_SQL)
