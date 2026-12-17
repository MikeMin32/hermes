"""Parameterized SQL access for expiration records."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from database.connection import Database
from models.expiration import (
    ExpirationItem,
    ItemStatus,
    ItemType,
    ReminderMode,
    RenewalUnit,
    TypeCount,
)
from utils.dates import format_date_iso


def _parse_dt(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    # SQLite datetime('now') and ISO forms.
    text = raw.replace("Z", "+00:00")
    if "T" in text:
        return datetime.fromisoformat(text)
    return datetime.fromisoformat(text.replace(" ", "T"))


def _expiration_date(raw: object) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return date.fromisoformat(text)


def _optional_text(row: Any, key: str) -> str | None:
    try:
        value = row[key]
    except (KeyError, IndexError):
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _row_to_item(row: Any) -> ExpirationItem:
    return ExpirationItem(
        id=int(row["id"]),
        item_type=ItemType(row["item_type"]),
        display_name=str(row["display_name"]),
        expiration_date=_expiration_date(row["expiration_date"]),
        renewal_period_value=(
            int(row["renewal_period_value"]) if row["renewal_period_value"] is not None else None
        ),
        renewal_period_unit=RenewalUnit(row["renewal_period_unit"]),
        status=ItemStatus(row["status"]),
        reminder_mode=ReminderMode(row["reminder_mode"]),
        notes=row["notes"],
        created_by=int(row["created_by"]),
        created_at=_parse_dt(row["created_at"]) or datetime.utcnow(),
        updated_at=_parse_dt(row["updated_at"]) or datetime.utcnow(),
        archived_at=_parse_dt(row["archived_at"]),
        external_source=_optional_text(row, "external_source"),
        external_id=_optional_text(row, "external_id"),
    )


class ExpirationRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def create(
        self,
        *,
        item_type: ItemType,
        display_name: str,
        expiration_date: date | None,
        renewal_period_value: int | None,
        renewal_period_unit: RenewalUnit,
        reminder_mode: ReminderMode,
        notes: str | None,
        created_by: int,
        status: ItemStatus = ItemStatus.ACTIVE,
        external_source: str | None = None,
        external_id: str | None = None,
    ) -> ExpirationItem:
        cursor = await self._db.execute(
            """
            INSERT INTO expiration_items (
                item_type, display_name, expiration_date,
                renewal_period_value, renewal_period_unit,
                status, reminder_mode, notes, created_by,
                created_at, updated_at, archived_at,
                external_source, external_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'), NULL, ?, ?)
            """,
            (
                item_type.value,
                display_name,
                format_date_iso(expiration_date) if expiration_date is not None else None,
                renewal_period_value,
                renewal_period_unit.value,
                status.value,
                reminder_mode.value,
                notes,
                created_by,
                external_source,
                external_id,
            ),
        )
        await self._db.commit()
        item_id = int(cursor.lastrowid)
        item = await self.get_by_id(item_id)
        assert item is not None
        return item

    async def get_by_id(self, item_id: int) -> ExpirationItem | None:
        row = await self._db.fetchone(
            "SELECT * FROM expiration_items WHERE id = ?",
            (item_id,),
        )
        return _row_to_item(row) if row else None

    async def get_by_external(self, source: str, external_id: str) -> ExpirationItem | None:
        row = await self._db.fetchone(
            """
            SELECT * FROM expiration_items
            WHERE external_source = ? AND external_id = ?
            """,
            (source, external_id),
        )
        return _row_to_item(row) if row else None

    async def list_by_external_source(self, source: str) -> list[ExpirationItem]:
        rows = await self._db.fetchall(
            """
            SELECT * FROM expiration_items
            WHERE external_source = ?
            ORDER BY id ASC
            """,
            (source,),
        )
        return [_row_to_item(row) for row in rows]

    async def count_by_type(self, *, include_archived: bool = False) -> list[TypeCount]:
        if include_archived:
            sql = """
                SELECT item_type, COUNT(*) AS cnt
                FROM expiration_items
                WHERE status != ?
                GROUP BY item_type
            """
            params: tuple = (ItemStatus.ARCHIVED.value,)
        else:
            # Active browsing counts: active + expired (paused included) except archived.
            sql = """
                SELECT item_type, COUNT(*) AS cnt
                FROM expiration_items
                WHERE status != ?
                GROUP BY item_type
            """
            params = (ItemStatus.ARCHIVED.value,)
        rows = await self._db.fetchall(sql, params)
        counts = {ItemType(row["item_type"]): int(row["cnt"]) for row in rows}
        return [TypeCount(item_type=t, count=counts.get(t, 0)) for t in ItemType]

    async def list_by_type(
        self,
        item_type: ItemType,
        *,
        offset: int,
        limit: int,
    ) -> list[ExpirationItem]:
        rows = await self._db.fetchall(
            """
            SELECT * FROM expiration_items
            WHERE item_type = ? AND status != ?
            ORDER BY expiration_date ASC, display_name COLLATE NOCASE ASC, id ASC
            LIMIT ? OFFSET ?
            """,
            (item_type.value, ItemStatus.ARCHIVED.value, limit, offset),
        )
        return [_row_to_item(row) for row in rows]

    async def count_for_type(self, item_type: ItemType) -> int:
        row = await self._db.fetchall(
            """
            SELECT COUNT(*) AS cnt FROM expiration_items
            WHERE item_type = ? AND status != ?
            """,
            (item_type.value, ItemStatus.ARCHIVED.value),
        )
        return int(row[0]["cnt"]) if row else 0

    async def list_expiring_soon(
        self,
        *,
        today: date,
        until: date,
        item_type: ItemType | None,
        offset: int,
        limit: int,
    ) -> list[ExpirationItem]:
        # Include expired (expiration_date < today) and up through until.
        # Filtering is entirely in SQL.
        type_clause = ""
        params: list[Any] = [
            ItemStatus.ACTIVE.value,
            format_date_iso(until),
        ]
        if item_type is not None:
            type_clause = " AND item_type = ?"
            params.append(item_type.value)
        params.extend([format_date_iso(today), limit, offset])
        rows = await self._db.fetchall(
            f"""
            SELECT * FROM expiration_items
            WHERE status = ?
              AND expiration_date IS NOT NULL
              AND expiration_date <= ?
              {type_clause}
            ORDER BY
              CASE WHEN expiration_date < ? THEN 0 ELSE 1 END ASC,
              expiration_date ASC,
              display_name COLLATE NOCASE ASC,
              id ASC
            LIMIT ? OFFSET ?
            """,
            tuple(params),
        )
        return [_row_to_item(row) for row in rows]

    async def count_expiring_soon(
        self,
        *,
        today: date,
        until: date,
        item_type: ItemType | None,
    ) -> int:
        params: list[Any] = [ItemStatus.ACTIVE.value, format_date_iso(until)]
        type_clause = ""
        if item_type is not None:
            type_clause = " AND item_type = ?"
            params.append(item_type.value)
        rows = await self._db.fetchall(
            f"""
            SELECT COUNT(*) AS cnt FROM expiration_items
            WHERE status = ?
              AND expiration_date IS NOT NULL
              AND expiration_date <= ?
              {type_clause}
            """,
            tuple(params),
        )
        return int(rows[0]["cnt"]) if rows else 0

    async def search(
        self,
        query: str,
        *,
        offset: int,
        limit: int,
    ) -> list[ExpirationItem]:
        pattern = f"%{query}%"
        rows = await self._db.fetchall(
            """
            SELECT * FROM expiration_items
            WHERE status != ?
              AND (
                display_name LIKE ? ESCAPE '\\'
                OR IFNULL(notes, '') LIKE ? ESCAPE '\\'
              )
            ORDER BY expiration_date ASC, display_name COLLATE NOCASE ASC, id ASC
            LIMIT ? OFFSET ?
            """,
            (ItemStatus.ARCHIVED.value, pattern, pattern, limit, offset),
        )
        return [_row_to_item(row) for row in rows]

    async def count_search(self, query: str) -> int:
        pattern = f"%{query}%"
        rows = await self._db.fetchall(
            """
            SELECT COUNT(*) AS cnt FROM expiration_items
            WHERE status != ?
              AND (
                display_name LIKE ? ESCAPE '\\'
                OR IFNULL(notes, '') LIKE ? ESCAPE '\\'
              )
            """,
            (ItemStatus.ARCHIVED.value, pattern, pattern),
        )
        return int(rows[0]["cnt"]) if rows else 0

    async def update_fields(self, item_id: int, **fields: Any) -> ExpirationItem | None:
        if not fields:
            return await self.get_by_id(item_id)
        allowed = {
            "display_name",
            "expiration_date",
            "renewal_period_value",
            "renewal_period_unit",
            "status",
            "reminder_mode",
            "notes",
            "archived_at",
        }
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError("unsupported field")
            assignments.append(f"{key} = ?")
            if isinstance(value, date) and not isinstance(value, datetime):
                params.append(format_date_iso(value))
            elif isinstance(value, (ItemStatus, ReminderMode, RenewalUnit, ItemType)):
                params.append(value.value)
            elif isinstance(value, datetime):
                params.append(value.replace(microsecond=0).isoformat(sep=" "))
            else:
                params.append(value)
        assignments.append("updated_at = datetime('now')")
        params.append(item_id)
        await self._db.execute(
            f"UPDATE expiration_items SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
        await self._db.commit()
        return await self.get_by_id(item_id)

    async def link_kind(self, external_id: str) -> str | None:
        row = await self._db.fetchone(
            "SELECT kind FROM vm_control_links WHERE external_id = ?",
            (external_id,),
        )
        return str(row["kind"]) if row else None

    async def remote_updated_at(self, external_id: str) -> str | None:
        row = await self._db.fetchone(
            "SELECT remote_updated_at FROM vm_control_links WHERE external_id = ?",
            (external_id,),
        )
        if row is None or row["remote_updated_at"] is None:
            return None
        return str(row["remote_updated_at"])

    async def remember_link(
        self, external_id: str, kind: str, remote_updated_at: str | None
    ) -> None:
        await self._db.execute(
            """
            INSERT INTO vm_control_links (external_id, kind, remote_updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(external_id) DO UPDATE SET
                kind = excluded.kind,
                remote_updated_at = COALESCE(
                    excluded.remote_updated_at, vm_control_links.remote_updated_at
                )
            """,
            (external_id, kind, remote_updated_at),
        )
        await self._db.commit()

    async def attach_external(
        self, item_id: int, source: str, external_id: str
    ) -> ExpirationItem | None:
        await self._db.execute(
            """
            UPDATE expiration_items
            SET external_source = ?, external_id = ?, updated_at = datetime('now')
            WHERE id = ? AND external_id IS NULL
            """,
            (source, external_id, item_id),
        )
        await self._db.commit()
        return await self.get_by_id(item_id)

    async def reserve_subscription_id(
        self,
        *,
        user_id: int,
        item_type: str,
        display_name: str,
        expiration_date: str,
    ) -> str:
        """Reuse one VM Control id for the same unconfirmed create."""
        from uuid import uuid4

        key = (user_id, item_type, display_name, expiration_date)
        existing = await self._db.fetchone(
            """
            SELECT subscription_id FROM subscription_create_intents
            WHERE user_id = ? AND item_type = ? AND display_name = ? AND expiration_date = ?
            """,
            key,
        )
        if existing is not None:
            return str(existing["subscription_id"])
        subscription_id = str(uuid4())
        await self._db.execute(
            """
            INSERT OR IGNORE INTO subscription_create_intents (
                user_id, item_type, display_name, expiration_date, subscription_id
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (*key, subscription_id),
        )
        await self._db.commit()
        stored = await self._db.fetchone(
            """
            SELECT subscription_id FROM subscription_create_intents
            WHERE user_id = ? AND item_type = ? AND display_name = ? AND expiration_date = ?
            """,
            key,
        )
        if stored is None:
            raise RuntimeError("subscription intent was not stored")
        return str(stored["subscription_id"])

    async def list_active_for_reminders(self) -> list[ExpirationItem]:
        rows = await self._db.fetchall(
            """
            SELECT * FROM expiration_items
            WHERE status = ?
              AND expiration_date IS NOT NULL
            ORDER BY id ASC
            """,
            (ItemStatus.ACTIVE.value,),
        )
        return [_row_to_item(row) for row in rows]

    async def write_audit(
        self,
        *,
        user_id: int | None,
        action_type: str,
        record_id: int | None,
        record_type: str | None,
        result_category: str,
        changed_fields: tuple[str, ...] = (),
        metadata: dict[str, Any] | None = None,
    ) -> None:
        safe_meta = metadata or {}
        # Never persist notes or free-form content.
        for banned in ("notes", "note", "password", "token", "secret", "sql", "exception"):
            safe_meta.pop(banned, None)
        await self._db.execute(
            """
            INSERT INTO audit_events (
                timestamp, user_id, action_type, record_id, record_type,
                result_category, changed_fields, metadata_json
            ) VALUES (datetime('now'), ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                action_type,
                record_id,
                record_type,
                result_category,
                json.dumps(list(changed_fields)),
                json.dumps(safe_meta) if safe_meta else None,
            ),
        )
        await self._db.commit()
