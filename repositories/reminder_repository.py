"""Reminder rules, delivery state, and snoozes."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from database.connection import Database
from models.expiration import ReminderKind, ReminderRuleSet
from utils.dates import format_date_iso


def _parse_dt(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    text = raw.replace("Z", "+00:00")
    if "T" in text:
        return datetime.fromisoformat(text)
    return datetime.fromisoformat(text.replace(" ", "T"))


class ReminderRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def get_global_rules(self) -> ReminderRuleSet | None:
        row = await self._db.fetchone(
            "SELECT * FROM reminder_rules WHERE scope = 'global' AND item_id IS NULL"
        )
        return self._row_to_rules(row) if row else None

    async def get_item_rules(self, item_id: int) -> ReminderRuleSet | None:
        row = await self._db.fetchone(
            "SELECT * FROM reminder_rules WHERE scope = 'item' AND item_id = ?",
            (item_id,),
        )
        return self._row_to_rules(row) if row else None

    async def upsert_global_rules(
        self,
        *,
        offsets: tuple[int, ...],
        daily_after_expiration: bool,
    ) -> ReminderRuleSet:
        existing = await self.get_global_rules()
        payload = json.dumps(list(offsets))
        daily = 1 if daily_after_expiration else 0
        if existing is None:
            await self._db.execute(
                """
                INSERT INTO reminder_rules (
                    scope, item_id, offsets_json, daily_after_expiration, updated_at
                ) VALUES ('global', NULL, ?, ?, datetime('now'))
                """,
                (payload, daily),
            )
        else:
            await self._db.execute(
                """
                UPDATE reminder_rules
                SET offsets_json = ?, daily_after_expiration = ?, updated_at = datetime('now')
                WHERE scope = 'global' AND item_id IS NULL
                """,
                (payload, daily),
            )
        await self._db.commit()
        rules = await self.get_global_rules()
        assert rules is not None
        return rules

    async def upsert_item_rules(
        self,
        item_id: int,
        *,
        offsets: tuple[int, ...],
        daily_after_expiration: bool,
    ) -> ReminderRuleSet:
        existing = await self.get_item_rules(item_id)
        payload = json.dumps(list(offsets))
        daily = 1 if daily_after_expiration else 0
        if existing is None:
            await self._db.execute(
                """
                INSERT INTO reminder_rules (
                    scope, item_id, offsets_json, daily_after_expiration, updated_at
                ) VALUES ('item', ?, ?, ?, datetime('now'))
                """,
                (item_id, payload, daily),
            )
        else:
            await self._db.execute(
                """
                UPDATE reminder_rules
                SET offsets_json = ?, daily_after_expiration = ?, updated_at = datetime('now')
                WHERE scope = 'item' AND item_id = ?
                """,
                (payload, daily, item_id),
            )
        await self._db.commit()
        rules = await self.get_item_rules(item_id)
        assert rules is not None
        return rules

    async def delete_item_rules(self, item_id: int) -> None:
        await self._db.execute(
            "DELETE FROM reminder_rules WHERE scope = 'item' AND item_id = ?",
            (item_id,),
        )
        await self._db.commit()

    async def list_item_overrides(self, *, offset: int, limit: int) -> list[ReminderRuleSet]:
        rows = await self._db.fetchall(
            """
            SELECT * FROM reminder_rules
            WHERE scope = 'item' AND item_id IS NOT NULL
            ORDER BY item_id ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return [self._row_to_rules(row) for row in rows if row]

    async def count_item_overrides(self) -> int:
        rows = await self._db.fetchall(
            "SELECT COUNT(*) AS cnt FROM reminder_rules WHERE scope = 'item'"
        )
        return int(rows[0]["cnt"]) if rows else 0

    async def was_sent(
        self,
        *,
        item_id: int,
        expiration_date: date,
        reminder_kind: ReminderKind,
        reminder_offset: int,
        recipient_user_id: int,
    ) -> bool:
        row = await self._db.fetchone(
            """
            SELECT 1 FROM sent_reminders
            WHERE item_id = ?
              AND expiration_date = ?
              AND reminder_kind = ?
              AND reminder_offset = ?
              AND recipient_user_id = ?
            """,
            (
                item_id,
                format_date_iso(expiration_date),
                reminder_kind.value,
                reminder_offset,
                recipient_user_id,
            ),
        )
        return row is not None

    async def mark_sent(
        self,
        *,
        item_id: int,
        expiration_date: date,
        reminder_kind: ReminderKind,
        reminder_offset: int,
        recipient_user_id: int,
    ) -> bool:
        """Insert delivery state. Returns False if already recorded (unique)."""
        try:
            await self._db.execute(
                """
                INSERT INTO sent_reminders (
                    item_id, expiration_date, reminder_kind,
                    reminder_offset, recipient_user_id, sent_at
                ) VALUES (?, ?, ?, ?, ?, datetime('now'))
                """,
                (
                    item_id,
                    format_date_iso(expiration_date),
                    reminder_kind.value,
                    reminder_offset,
                    recipient_user_id,
                ),
            )
            await self._db.commit()
            return True
        except Exception:
            # Unique constraint — already sent.
            return False

    async def unmark_sent(
        self,
        *,
        item_id: int,
        expiration_date: date,
        reminder_kind: ReminderKind,
        reminder_offset: int,
        recipient_user_id: int,
    ) -> None:
        """Remove a delivery claim after a failed send so retries remain possible."""
        await self._db.execute(
            """
            DELETE FROM sent_reminders
            WHERE item_id = ?
              AND expiration_date = ?
              AND reminder_kind = ?
              AND reminder_offset = ?
              AND recipient_user_id = ?
            """,
            (
                item_id,
                format_date_iso(expiration_date),
                reminder_kind.value,
                reminder_offset,
                recipient_user_id,
            ),
        )
        await self._db.commit()

    async def clear_for_expiration_cycle(self, item_id: int, old_expiration: date) -> None:
        """Invalidate delivery state for a superseded expiration cycle."""
        await self._db.execute(
            """
            DELETE FROM sent_reminders
            WHERE item_id = ? AND expiration_date = ?
            """,
            (item_id, format_date_iso(old_expiration)),
        )
        await self._db.commit()

    async def create_snooze(
        self,
        *,
        item_id: int,
        recipient_user_id: int,
        remind_on: date,
    ) -> bool:
        """Create a snooze. Returns False if a duplicate already exists."""
        try:
            await self._db.execute(
                """
                INSERT INTO reminder_snoozes (
                    item_id, recipient_user_id, remind_on, created_at, consumed_at
                ) VALUES (?, ?, ?, datetime('now'), NULL)
                """,
                (item_id, recipient_user_id, format_date_iso(remind_on)),
            )
            await self._db.commit()
            return True
        except Exception:
            return False

    async def due_snoozes(self, on_date: date) -> list[dict[str, Any]]:
        rows = await self._db.fetchall(
            """
            SELECT * FROM reminder_snoozes
            WHERE consumed_at IS NULL AND remind_on <= ?
            ORDER BY id ASC
            """,
            (format_date_iso(on_date),),
        )
        return [dict(row) for row in rows]

    async def active_snoozes_after(self, today: date) -> list[dict[str, Any]]:
        """Unconsumed snoozes that still suppress digests (remind_on after today)."""
        rows = await self._db.fetchall(
            """
            SELECT * FROM reminder_snoozes
            WHERE consumed_at IS NULL AND remind_on > ?
            ORDER BY id ASC
            """,
            (format_date_iso(today),),
        )
        return [dict(row) for row in rows]

    async def consume_snooze(self, snooze_id: int) -> None:
        await self._db.execute(
            """
            UPDATE reminder_snoozes
            SET consumed_at = datetime('now')
            WHERE id = ? AND consumed_at IS NULL
            """,
            (snooze_id,),
        )
        await self._db.commit()

    async def consume_due_snoozes_for(
        self,
        *,
        item_id: int,
        recipient_user_id: int,
        on_or_before: date,
    ) -> None:
        await self._db.execute(
            """
            UPDATE reminder_snoozes
            SET consumed_at = datetime('now')
            WHERE item_id = ?
              AND recipient_user_id = ?
              AND consumed_at IS NULL
              AND remind_on <= ?
            """,
            (item_id, recipient_user_id, format_date_iso(on_or_before)),
        )
        await self._db.commit()

    async def get_setting(self, key: str) -> str | None:
        row = await self._db.fetchone("SELECT value FROM app_settings WHERE key = ?", (key,))
        return str(row["value"]) if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await self._db.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = datetime('now')
            """,
            (key, value),
        )
        await self._db.commit()

    def _row_to_rules(self, row: Any) -> ReminderRuleSet:
        offsets = tuple(int(x) for x in json.loads(row["offsets_json"]))
        return ReminderRuleSet(
            scope=str(row["scope"]),
            item_id=int(row["item_id"]) if row["item_id"] is not None else None,
            offsets=offsets,
            daily_after_expiration=bool(row["daily_after_expiration"]),
            updated_at=_parse_dt(row["updated_at"]) or datetime.utcnow(),
        )
