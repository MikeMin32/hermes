"""Subscription synchronization, using a fake HTTP transport."""

from __future__ import annotations

import json
from datetime import date

import pytest

from models.expiration import ItemStatus, ItemType, ReminderMode, RenewalUnit
from services.sqlite_backup import backup_sqlite
from services.subscription_inventory import inventory_path
from services.vm_control_proxy_client import VmControlProxyClient, VmControlProxyError
from services.vm_control_subscription_sync import VmControlSubscriptionSync

SUBSCRIPTION_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class SubscriptionHttp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.rows: list[dict] = []
        self.fail = False
        self.status = 200

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, body))
        if self.fail:
            return 503, b""
        if method == "GET":
            return 200, json.dumps(self.rows).encode()
        if method == "POST":
            saved = json.loads(body or b"{}")
            saved["updatedAt"] = "2026-12-17T10:00:00.000Z"
            saved["status"] = "ACTIVE" if saved.get("expirationDate") else "PAUSED"
            return 201, json.dumps(saved).encode()
        if method == "PATCH":
            if self.status == 409:
                return 409, b'{"error":"Stale update"}'
            saved = {"id": url.rsplit("/", 1)[-1], **json.loads(body or b"{}")}
            saved["updatedAt"] = "2026-12-17T11:00:00.000Z"
            saved.setdefault("displayName", "Domain")
            saved.setdefault("category", "DOMAIN")
            return 200, json.dumps(saved).encode()
        return 404, b""


def _sync(services, http: SubscriptionHttp) -> VmControlSubscriptionSync:
    client = VmControlProxyClient(
        "http://vm-control.invalid", "test-token", transport=http
    )
    return VmControlSubscriptionSync(services.expiration_repo, client)


@pytest.mark.asyncio
async def test_pull_links_existing_row_instead_of_duplicating(services) -> None:
    local = await services.expiration.create_record(
        user_id=7,
        item_type=ItemType.DOMAIN,
        display_name="example.test",
        expiration_date=date(2026, 12, 20),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "example.test",
        "category": "DOMAIN",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "hermesItemId": local.id,
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    await _sync(services, http).pull()
    linked = await services.expiration_repo.get_by_id(local.id)
    assert linked is not None
    assert linked.external_id == SUBSCRIPTION_ID
    assert linked.expiration_date == date(2026, 12, 20)
    rows = await services.expiration_repo.list_by_external_source("vm-control")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_failed_list_does_not_archive(services) -> None:
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "Mail",
        "category": "GENERIC",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    sync = _sync(services, http)
    await sync.pull()
    http.fail = True
    http.rows = []
    with pytest.raises(VmControlProxyError):
        await sync.pull()
    current = await services.expiration_repo.get_by_external("vm-control", SUBSCRIPTION_ID)
    assert current is not None
    assert current.status is ItemStatus.ACTIVE


@pytest.mark.asyncio
async def test_stale_patch_is_not_stored_locally(services) -> None:
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "Mail",
        "category": "DOMAIN",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    sync = _sync(services, http)
    await sync.pull()
    item = await services.expiration_repo.get_by_external("vm-control", SUBSCRIPTION_ID)
    assert item is not None
    http.status = 409
    with pytest.raises(VmControlProxyError):
        await sync.publish_date(SUBSCRIPTION_ID, date(2027, 1, 1))
    current = await services.expiration_repo.get_by_id(item.id)
    assert current is not None
    assert current.expiration_date == date(2026, 12, 20)


@pytest.mark.asyncio
async def test_inventory_reports_every_row(services, tmp_path) -> None:
    await services.expiration_repo.create(
        item_type=ItemType.SERVER,
        display_name="Shelf",
        expiration_date=None,
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=1,
    )
    report = inventory_path(services.settings.database_path)
    assert report["total"] == 1
    assert report["outcomes"][0]["outcome"] == "create"
    assert report["outcomes"][0]["expirationDate"] is None
    assert report["unknownExpiration"] == 1
    assert report["byCategory"]["SERVER"] == 1


@pytest.mark.asyncio
async def test_sqlite_backup_restores(services, tmp_path) -> None:
    await services.expiration_repo.create(
        item_type=ItemType.DOMAIN,
        display_name="example.test",
        expiration_date=date(2026, 12, 20),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=1,
    )
    dest = tmp_path / "private" / "hermes.db"
    checksum = backup_sqlite(services.settings.database_path, dest)
    assert len(checksum) == 64
    assert dest.stat().st_mode & 0o777 == 0o600

