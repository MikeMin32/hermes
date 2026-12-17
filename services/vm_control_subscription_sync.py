"""Pull and publish every non-inventory subscription.

Inventory proxies stay on the proxy sync. A failed list does not archive.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import date, datetime
from typing import Any

from models.expiration import ItemStatus, ItemType, ReminderMode, RenewalUnit, safe_proxy_name
from repositories.expiration_repository import ExpirationRepository
from services.vm_control_proxy_client import VmControlProxyClient, VmControlProxyError

EXTERNAL_SOURCE = "vm-control"
_SYSTEM_USER_ID = 0

_CATEGORY_TYPE = {
    "SERVER": ItemType.SERVER,
    "DOLPHIN": ItemType.SUBSCRIPTION,
    "DEVICE": ItemType.DEVICE,
    "DOMAIN": ItemType.DOMAIN,
    "GENERIC": ItemType.SUBSCRIPTION,
    "OTHER": ItemType.OTHER,
    "PROXY_RECORD": ItemType.PROXY,
}

_TYPE_CATEGORY = {
    ItemType.SERVER: "SERVER",
    ItemType.DEVICE: "DEVICE",
    ItemType.DOMAIN: "DOMAIN",
    ItemType.SUBSCRIPTION: "GENERIC",
    ItemType.OTHER: "OTHER",
    ItemType.PROXY: "PROXY_RECORD",
}


class VmControlSubscriptionSync:
    def __init__(
        self,
        items: ExpirationRepository,
        client: VmControlProxyClient | None,
    ) -> None:
        self._items = items
        self._client = client
        self._sync_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def pull(self) -> None:
        client = self._client
        if client is None:
            return
        async with self._sync_lock:
            raw = await client.list_subscriptions()
            parsed = [row for row in (_parse(item) for item in raw) if row is not None]
            if len(parsed) != len(raw):
                raise VmControlProxyError(None)
            for row in parsed:
                await self._upsert(row)
            await self._archive_missing({row["id"] for row in parsed})

    async def ensure_imported_link(self, hermes_item_id: int) -> str | None:
        """Attach a VM Control subscription that was imported for this local row.

        The lookup uses the stable Hermes id. It does not match names, and it
        does not change the local expiration until a later publish succeeds.
        """
        client = self._client
        if client is None:
            return None
        async with self._sync_lock:
            local = await self._items.get_by_id(hermes_item_id)
            if local is None:
                return None
            if local.external_source == EXTERNAL_SOURCE and local.external_id:
                return local.external_id
            raw = await client.list_subscriptions()
            external_id = next(
                (
                    row["id"]
                    for row in raw
                    if row.get("hermesItemId") == hermes_item_id and isinstance(row.get("id"), str)
                ),
                None,
            )
            if not isinstance(external_id, str):
                return None
            if local.external_id is None:
                await self._items.attach_external(local.id, EXTERNAL_SOURCE, external_id)
            updated = next(
                (
                    row.get("updatedAt")
                    for row in raw
                    if row.get("id") == external_id and isinstance(row.get("updatedAt"), str)
                ),
                None,
            )
            await self._items.remember_link(
                external_id,
                "subscription",
                updated if isinstance(updated, str) else None,
            )
            return external_id

    async def create(
        self, subscription_id: str, item_type: ItemType, name: str, expires: date, user_id: int
    ):
        client = self._client
        category = _TYPE_CATEGORY.get(item_type)
        if client is None or category is None:
            raise VmControlProxyError(None)
        async with self._sync_lock:
            saved = await client.create_subscription(
                subscription_id, name, category, expires.isoformat()
            )
            return await self._upsert(
                _parse(saved) or {
                    "id": subscription_id,
                    "name": name,
                    "item_type": item_type,
                    "expiration_date": expires,
                    "status": ItemStatus.ACTIVE,
                    "reminder_mode": "global",
                    "updated_at": saved.get("updatedAt"),
                },
                created_by=user_id,
            )

    async def publish_name(self, external_id: str, name: str) -> None:
        await self._publish(
            external_id,
            {"displayName": name},
            lambda item: item.display_name == name,
        )

    async def publish_date(self, external_id: str, new_expiration: date) -> None:
        await self._publish(
            external_id,
            {"expirationDate": new_expiration.isoformat()},
            lambda item: item.expiration_date == new_expiration,
        )

    async def publish_status(self, external_id: str, status: str) -> None:
        remote = {"active": "ACTIVE", "paused": "PAUSED", "archived": "ARCHIVED"}.get(status)
        if remote is None:
            raise VmControlProxyError(None)
        expected = ItemStatus(status)
        await self._publish(
            external_id, {"status": remote}, lambda item: item.status is expected
        )

    async def publish_reminder(self, external_id: str, mode: str) -> None:
        if mode not in {"global", "custom", "none"}:
            raise VmControlProxyError(None)
        await self._publish(
            external_id,
            {"reminderMode": mode},
            lambda item: item.reminder_mode.value == mode,
        )

    async def _publish(self, external_id: str, fields: dict[str, Any], matches) -> None:
        try:
            await self._patch(external_id, fields)
        except VmControlProxyError as exc:
            if exc.status != 409:
                raise
            await self.pull()
            current = await self._items.get_by_external(EXTERNAL_SOURCE, external_id)
            if current is not None and matches(current):
                return
            raise

    async def _patch(self, external_id: str, fields: dict[str, Any]) -> None:
        client = self._client
        if client is None:
            raise VmControlProxyError(None)
        async with self._sync_lock:
            revision = await self._items.remote_updated_at(external_id)
            body = dict(fields)
            if revision:
                body["updatedAt"] = revision
            saved = await client.patch_subscription(external_id, body)
            updated = saved.get("updatedAt")
            if isinstance(updated, str):
                await self._items.remember_link(external_id, "subscription", updated)

    async def _upsert(self, row: dict[str, Any], *, created_by: int = _SYSTEM_USER_ID):
        external_id = row["id"]
        existing = await self._items.get_by_external(EXTERNAL_SOURCE, external_id)
        if existing is None and isinstance(row.get("hermes_item_id"), int):
            local = await self._items.get_by_id(row["hermes_item_id"])
            if local is not None and local.external_id is None:
                linked = await self._items.attach_external(
                    local.id, EXTERNAL_SOURCE, external_id
                )
                existing = linked or local
        if existing is None:
            try:
                existing = await self._items.create(
                    item_type=row["item_type"],
                    display_name=row["name"],
                    expiration_date=row["expiration_date"],
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode(row.get("reminder_mode") or "global"),
                    notes=None,
                    created_by=created_by,
                    status=row["status"],
                    external_source=EXTERNAL_SOURCE,
                    external_id=external_id,
                )
            except sqlite3.IntegrityError:
                existing = await self._items.get_by_external(EXTERNAL_SOURCE, external_id)
                if existing is None:
                    raise
        else:
            existing = await self._items.update_fields(
                existing.id,
                display_name=row["name"],
                expiration_date=row["expiration_date"],
                status=row["status"],
                reminder_mode=ReminderMode(row.get("reminder_mode") or "global"),
                archived_at=None if row["status"] is not ItemStatus.ARCHIVED else datetime.utcnow(),
            )
        await self._items.remember_link(external_id, "subscription", row.get("updated_at"))
        return existing

    async def _archive_missing(self, seen: set[str]) -> None:
        linked = await self._items.list_by_external_source(EXTERNAL_SOURCE)
        now = datetime.utcnow().replace(microsecond=0)
        for item in linked:
            if (
                not item.external_id
                or item.external_id in seen
                or item.status == ItemStatus.ARCHIVED
            ):
                continue
            if await self._items.link_kind(item.external_id) != "subscription":
                continue
            await self._items.update_fields(
                item.id, status=ItemStatus.ARCHIVED, archived_at=now
            )


def _parse(raw: dict[str, Any]) -> dict[str, Any] | None:
    subscription_id = raw.get("id")
    category = raw.get("category")
    name = raw.get("displayName")
    if not isinstance(subscription_id, str) or category not in _CATEGORY_TYPE:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if category == "PROXY_RECORD" and not safe_proxy_name(name):
        name = "Proxy"
    expiration = raw.get("expirationDate")
    if expiration is not None and not isinstance(expiration, str):
        return None
    remote_status = raw.get("status")
    if remote_status == "PAUSED":
        status = ItemStatus.PAUSED
    elif remote_status in {"ARCHIVED", "CANCELLED"}:
        status = ItemStatus.ARCHIVED
    else:
        status = ItemStatus.ACTIVE
    if not isinstance(expiration, str):
        parsed_date = None
    else:
        try:
            parsed_date = date.fromisoformat(expiration)
        except ValueError:
            return None
    reminder = raw.get("reminderMode")
    if reminder not in {"global", "custom", "none"}:
        reminder = "global"
    updated = raw.get("updatedAt")
    hermes_item_id = raw.get("hermesItemId")
    return {
        "id": subscription_id,
        "name": name.strip()[:120],
        "item_type": _CATEGORY_TYPE[category],
        "expiration_date": parsed_date,
        "status": status,
        "reminder_mode": reminder,
        "updated_at": updated if isinstance(updated, str) else None,
        "hermes_item_id": hermes_item_id if isinstance(hermes_item_id, int) else None,
    }
