"""Pull VM Control proxies into the expiration registry and push renewals back.

Local registry rows (no external link) are never archived or rewritten.
A failed list request does not archive anything.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from datetime import date, datetime
from typing import Any

from models.expiration import (
    ExpirationItem,
    ItemStatus,
    ItemType,
    ReminderMode,
    RenewalUnit,
    safe_proxy_name,
)
from repositories.expiration_repository import ExpirationRepository
from services.vm_control_proxy_client import VmControlProxyClient, VmControlProxyError

logger = logging.getLogger(__name__)

EXTERNAL_SOURCE = "vm-control"
_SYSTEM_USER_ID = 0
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class VmControlProxySync:
    def __init__(
        self,
        items: ExpirationRepository,
        client: VmControlProxyClient | None,
    ) -> None:
        self._items = items
        self._client = client
        # An in-flight snapshot must finish applying before a renewal is sent.
        self._sync_lock = asyncio.Lock()

    async def pull(self) -> None:
        """Upsert linked proxies. No-op when VM Control is not configured."""
        client = self._client
        if client is None:
            return
        async with self._sync_lock:
            await self._pull_snapshot(client)

    async def _pull_snapshot(self, client: VmControlProxyClient) -> None:
        try:
            raw_rows = await client.list_proxies()
        except Exception:
            logger.error("VM Control proxy list failed")
            return

        parsed: list[dict[str, Any]] = []
        complete = True
        for raw in raw_rows:
            item = _parse_proxy(raw)
            if item is None:
                complete = False
                logger.error("VM Control proxy list contained an invalid item")
                continue
            # Older VM Control versions also return inactive rows.
            if item["active"]:
                parsed.append(item)

        for proxy in parsed:
            try:
                await self._upsert(proxy)
            except Exception:
                complete = False
                logger.error("VM Control proxy upsert failed")

        if not complete:
            return
        await self._archive_missing({str(proxy["id"]) for proxy in parsed})

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def create_draft(
        self, external_id: str, name: str, expires: date, user_id: int
    ) -> ExpirationItem:
        client = self._client
        if client is None or not _UUID_RE.fullmatch(external_id) or not safe_proxy_name(name):
            raise VmControlProxyError(None)
        async with self._sync_lock:
            await client.create_draft(external_id, name, expires.isoformat())
            return await self._upsert({
                "id": external_id, "name": name, "vmid": None, "expiration_date": expires,
            }, created_by=user_id)

    async def publish_name(self, external_id: str, name: str) -> None:
        client = self._client
        if client is None or not _UUID_RE.fullmatch(external_id) or not safe_proxy_name(name):
            raise VmControlProxyError(None)
        async with self._sync_lock:
            await client.patch_name(external_id, name)

    async def publish_renewal(self, external_id: str, new_expiration: date) -> None:
        """PATCH VM Control. Raises when the remote date was not saved."""
        client = self._client
        if client is None or not _UUID_RE.fullmatch(external_id):
            raise VmControlProxyError(None)
        async with self._sync_lock:
            await client.patch_renewal(external_id, new_expiration.isoformat())

    async def _upsert(
        self, proxy: dict[str, Any], *, created_by: int = _SYSTEM_USER_ID
    ) -> ExpirationItem:
        external_id = str(proxy["id"])
        name = _display_name(proxy)
        expires = proxy["expiration_date"]
        desired_status = ItemStatus.ACTIVE if expires is not None else ItemStatus.PAUSED
        existing = await self._items.get_by_external(EXTERNAL_SOURCE, external_id)
        if existing is None:
            try:
                created = await self._items.create(
                    item_type=ItemType.PROXY,
                    display_name=name,
                    expiration_date=expires,
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=None,
                    created_by=created_by,
                    status=desired_status,
                    external_source=EXTERNAL_SOURCE,
                    external_id=external_id,
                )
            except sqlite3.IntegrityError:
                existing = await self._items.get_by_external(EXTERNAL_SOURCE, external_id)
                if existing is None:
                    raise
            else:
                await self._items.remember_link(external_id, "proxy", None)
                return created
        updated = await self._update(existing, name, expires, desired_status)
        await self._items.remember_link(external_id, "proxy", None)
        return updated

    async def _update(
        self,
        item: ExpirationItem,
        name: str,
        expires: date | None,
        desired_status: ItemStatus,
    ) -> ExpirationItem:
        if (
            item.display_name == name
            and item.expiration_date == expires
            and item.status == desired_status
            and item.archived_at is None
        ):
            return item
        updated = await self._items.update_fields(
            item.id,
            display_name=name,
            expiration_date=expires,
            status=desired_status,
            archived_at=None,
        )
        if updated is None:
            raise VmControlProxyError(None)
        return updated

    async def _archive_missing(self, seen: set[str]) -> None:
        linked = await self._items.list_by_external_source(EXTERNAL_SOURCE)
        now = datetime.utcnow().replace(microsecond=0)
        for item in linked:
            if item.external_id in seen or item.status == ItemStatus.ARCHIVED:
                continue
            if item.external_id and await self._items.link_kind(item.external_id) == "subscription":
                continue
            if item.item_type is not ItemType.PROXY:
                continue
            await self._items.update_fields(
                item.id,
                status=ItemStatus.ARCHIVED,
                archived_at=now,
            )


def _parse_proxy(raw: dict[str, Any]) -> dict[str, Any] | None:
    proxy_id = raw.get("id")
    if not isinstance(proxy_id, str) or not _UUID_RE.fullmatch(proxy_id):
        return None
    draft = raw.get("draft") is True
    if draft:
        if not safe_proxy_name(raw.get("reminderName")):
            return None
    else:
        if raw.get("availability") not in ("ASSIGNED", "AVAILABLE", "RETIRED"):
            return None
        if raw.get("billingStatus") not in (
            "ACTIVE", "CANCELLED", "CANCELLATION_PENDING", "UNKNOWN"
        ):
            return None
    if "renewalDate" not in raw:
        return None
    renewal = raw.get("renewalDate")
    if renewal is None:
        expires = None
    elif isinstance(renewal, str) and _DATE_RE.fullmatch(renewal):
        try:
            expires = date.fromisoformat(renewal)
        except ValueError:
            return None
    else:
        return None
    # Use only numeric VMID or a dedicated shared label. Never build Telegram labels
    # from free-form API fields such as addresses, provider or server names.
    assignment = raw.get("assignment")
    vmid = assignment.get("vmid") if isinstance(assignment, dict) else None
    return {
        "id": proxy_id,
        "vmid": vmid if type(vmid) is int and 0 < vmid <= 2_147_483_647 else None,
        "active": draft or (
            raw["availability"] != "RETIRED" and raw["billingStatus"] == "ACTIVE"
        ),
        "name": raw.get("reminderName"),
        "expiration_date": expires,
    }


def _display_name(proxy: dict[str, Any]) -> str:
    if safe_proxy_name(proxy.get("name")):
        return str(proxy["name"])
    if proxy["vmid"] is not None:
        return f"VM {proxy['vmid']}"
    return "Proxy"
