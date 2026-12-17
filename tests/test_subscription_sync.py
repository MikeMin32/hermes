"""Subscription synchronization, using a fake HTTP transport."""

from __future__ import annotations

import contextlib
import json
import socket
import threading
from datetime import date

import pytest

from models.expiration import ItemStatus, ItemType, ReminderMode, RenewalUnit
from services.sqlite_backup import backup_sqlite
from services.subscription_inventory import inventory_path
from services.vm_control_proxy_client import (
    VmControlProxyClient,
    VmControlProxyError,
    urllib_transport,
)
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
async def test_lost_acknowledgement_uses_the_saved_remote_date(services) -> None:
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "Mail",
        "category": "DOMAIN",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "reminderMode": "global",
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    sync = _sync(services, http)
    await sync.pull()
    http.status = 409
    http.rows[0]["expirationDate"] = "2027-01-01"
    http.rows[0]["updatedAt"] = "2026-12-17T12:00:00.000Z"
    await sync.publish_date(SUBSCRIPTION_ID, date(2027, 1, 1))
    current = await services.expiration_repo.get_by_external("vm-control", SUBSCRIPTION_ID)
    assert current is not None
    assert current.expiration_date == date(2027, 1, 1)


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
    assert report["synchronizedProxies"] == 0
    assert report["linkedSubscriptions"] == 0
    assert report["duplicateCandidates"] == []
    assert report["manualReview"] == []


@pytest.mark.asyncio
async def test_restart_reuses_the_same_subscription_id(services) -> None:
    first = await services.expiration_repo.reserve_subscription_id(
        user_id=7, item_type="domain", display_name="example.test", expiration_date="2026-12-20"
    )
    second = await services.expiration_repo.reserve_subscription_id(
        user_id=7, item_type="domain", display_name="example.test", expiration_date="2026-12-20"
    )
    assert first == second


@pytest.mark.asyncio
async def test_pull_keeps_a_reminder_on_the_same_row(services) -> None:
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
    await services.database.execute(
        """
        INSERT INTO sent_reminders (
            item_id, expiration_date, reminder_kind, reminder_offset, recipient_user_id, sent_at
        ) VALUES (?, '2026-12-20', 'daily', 20261220, 7, datetime('now'))
        """,
        (local.id,),
    )
    await services.database.commit()
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "example.test",
        "category": "DOMAIN",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "reminderMode": "global",
        "hermesItemId": local.id,
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    await _sync(services, http).pull()
    row = await services.database.fetchone(
        "SELECT item_id FROM sent_reminders WHERE item_id = ?", (local.id,)
    )
    assert row is not None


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


@pytest.mark.asyncio
async def test_http_timeout_fails_before_a_local_write() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def hang() -> None:
        connection, _address = listener.accept()
        connection.settimeout(2)
        with contextlib.suppress(OSError):
            connection.recv(64)
        connection.close()

    threading.Thread(target=hang, daemon=True).start()

    def transport(method, url, headers, body):
        return urllib_transport(method, url, headers, body, timeout=0.2)

    client = VmControlProxyClient(f"http://127.0.0.1:{port}", "test-token", transport=transport)
    with pytest.raises(VmControlProxyError):
        await client.list_subscriptions()
    listener.close()


@pytest.mark.asyncio
async def test_imported_subscription_stays_editable_from_telegram(services) -> None:
    from models.expiration import ReminderKind
    from repositories.reminder_repository import ReminderRepository
    from services.expiration_service import ExpirationService, ExpirationServiceFault

    local = await services.expiration.create_record(
        user_id=7,
        item_type=ItemType.SERVER,
        display_name="Shelf",
        expiration_date=date(2026, 12, 20),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    http = SubscriptionHttp()
    http.rows = [{
        "id": SUBSCRIPTION_ID,
        "displayName": "Shelf",
        "category": "SERVER",
        "status": "ACTIVE",
        "expirationDate": "2026-12-20",
        "hermesItemId": local.id,
        "updatedAt": "2026-12-17T10:00:00.000Z",
    }]
    sync = _sync(services, http)
    reminders = ReminderRepository(services.database)
    expiration = ExpirationService(
        services.settings,
        services.expiration_repo,
        reminders,
        renewal_publisher=sync.publish_date,
        name_publisher=sync.publish_name,
        status_publisher=sync.publish_status,
    )
    expiration.bind_imported_linker(sync.ensure_imported_link)
    await reminders.mark_sent(
        item_id=local.id,
        expiration_date=date(2026, 12, 20),
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=20261217,
        recipient_user_id=7,
    )

    http.fail = True
    with pytest.raises(ExpirationServiceFault):
        await expiration.renew(user_id=7, item_id=local.id, new_expiration=date(2027, 1, 4))
    unchanged = await services.expiration_repo.get_by_id(local.id)
    assert unchanged is not None
    assert unchanged.expiration_date == date(2026, 12, 20)
    assert unchanged.external_id is None
    assert await reminders.was_sent(
        item_id=local.id,
        expiration_date=date(2026, 12, 20),
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=20261217,
        recipient_user_id=7,
    )

    http.fail = False
    updated = await expiration.renew(user_id=7, item_id=local.id, new_expiration=date(2027, 1, 4))
    assert updated.external_id == SUBSCRIPTION_ID
    assert updated.expiration_date == date(2027, 1, 4)
    assert not await reminders.was_sent(
        item_id=local.id,
        expiration_date=date(2026, 12, 20),
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=20261217,
        recipient_user_id=7,
    )
    assert not await reminders.was_sent(
        item_id=local.id,
        expiration_date=date(2027, 1, 4),
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=20261217,
        recipient_user_id=7,
    )
    patches = [body for method, _url, body in http.calls if method == "PATCH" and body]
    sent = json.loads(patches[-1])
    assert sent["expirationDate"] == "2027-01-04"

    renamed = await expiration.update_field(
        user_id=7, item_id=local.id, field="display_name", value="Shelf renamed"
    )
    assert renamed.display_name == "Shelf renamed"
    archived = await expiration.archive(user_id=7, item_id=local.id)
    assert archived.status is ItemStatus.ARCHIVED
    restored = await expiration.resume(user_id=7, item_id=local.id)
    assert restored.status is ItemStatus.ACTIVE

    http.rows[0]["displayName"] = "Shelf renamed"
    http.rows[0]["expirationDate"] = "2027-01-04"
    http.rows[0]["status"] = "ACTIVE"
    http.rows[0]["updatedAt"] = "2026-12-17T11:00:00.000Z"
    await _sync(services, http).pull()
    rows = await services.expiration_repo.list_by_external_source("vm-control")
    assert len(rows) == 1
    assert rows[0].id == local.id
    assert rows[0].display_name == "Shelf renamed"
    assert rows[0].expiration_date == date(2027, 1, 4)

