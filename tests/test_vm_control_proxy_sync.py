"""VM Control proxy sync and renewal, using a fake HTTP transport."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

import pytest

from database.connection import Database
from database.migrations.m001_initial import upgrade as upgrade_001
from database.migrations.m002_daily_digest_reminders import upgrade as upgrade_002
from database.migrations.m003_vm_control_proxies import upgrade as upgrade_003
from models.expiration import ItemStatus, ItemType, ReminderMode, RenewalUnit
from services.expiration_service import ExpirationErrorCategory, ExpirationServiceFault
from services.reminder_scheduler import ReminderScheduler
from services.vm_control_proxy_client import VmControlProxyClient
from services.vm_control_proxy_sync import EXTERNAL_SOURCE, VmControlProxySync

PROXY_ID = "11111111-1111-4111-8111-111111111111"
OTHER_ID = "22222222-2222-4222-8222-222222222222"


class FakeHttp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.proxies: list[dict] = []
        self.fail: str | None = None

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, dict(headers), body))
        if method == "GET" and self.fail == "list":
            return 503, b""
        if method == "PATCH" and self.fail == "patch":
            return 503, b'{"error":"down"}'
        if method == "GET":
            return 200, json.dumps(self.proxies).encode()
        if method == "PATCH":
            return 200, body or b"{}"
        return 404, b""


def _proxy(**overrides: object) -> dict:
    row = {
        "id": PROXY_ID,
        "ip": "203.0.113.10",
        "provider": "North",
        "country": "DE",
        "renewalDate": "2026-08-12",
        "billingStatus": "ACTIVE",
        "availability": "ASSIGNED",
        "monthlyCost": 12,
        "currency": "USD",
        "notes": None,
        "updatedAt": "2026-08-01T00:00:00.000Z",
        "assignment": {
            "machineId": "33333333-3333-4333-8333-333333333333",
            "vmid": 101,
            "displayName": "web",
            "serverName": "pve1",
            "company": "Acme",
            "internalIp": "10.0.0.5",
        },
    }
    row.update(overrides)
    return row


def _sync(services, http: FakeHttp) -> VmControlProxySync:
    client = VmControlProxyClient(
        "http://vm-control.invalid",
        "test-token",
        transport=http,
    )
    sync = VmControlProxySync(services.expiration_repo, client)
    services.expiration.bind_renewal_publisher(sync.publish_renewal)
    return sync


async def _local_domain(services, name: str = "Local domain") -> None:
    await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.DOMAIN,
        display_name=name,
        expiration_date=date(2026, 8, 10),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )


async def test_pull_upserts_proxy_and_keeps_local_records(services) -> None:
    http = FakeHttp()
    http.proxies = [_proxy()]
    sync = _sync(services, http)
    await _local_domain(services)
    await sync.pull()

    method, url, headers, body = http.calls[0]
    assert method == "GET"
    assert url == "http://vm-control.invalid/api/integrations/hermes/proxies"
    assert headers["Authorization"] == "Bearer test-token"
    assert "Sec-Fetch-Site" not in headers
    assert body is None

    item = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert item is not None
    assert item.item_type is ItemType.PROXY
    assert item.display_name == "203.0.113.10 · North · VM 101/pve1"
    assert item.expiration_date == date(2026, 8, 12)
    assert item.status is ItemStatus.ACTIVE
    assert item.external_source == EXTERNAL_SOURCE

    http.proxies = [_proxy(renewalDate="2026-09-01", assignment=None, provider="South")]
    await sync.pull()
    updated = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert updated is not None
    assert updated.id == item.id
    assert updated.expiration_date == date(2026, 9, 1)
    assert updated.display_name == "203.0.113.10 · South"
    assert updated.status is ItemStatus.ACTIVE

    locals_ = await services.expiration_repo.list_by_type(ItemType.DOMAIN, offset=0, limit=10)
    assert [row.display_name for row in locals_] == ["Local domain"]
    assert locals_[0].external_source is None


async def test_null_renewal_is_paused_and_not_notified(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    monkeypatch.setattr(services.reminders, "today", lambda: today)
    monkeypatch.setattr(services.expiration, "today", lambda: today)
    monkeypatch.setattr(services.reminders, "_is_digest_window_open", lambda *_a, **_k: True)

    http = FakeHttp()
    http.proxies = [
        _proxy(renewalDate=None, assignment=None),
        _proxy(id=OTHER_ID, ip="203.0.113.11", renewalDate="2026-08-10", assignment=None),
    ]
    sync = _sync(services, http)
    await _local_domain(services, "Due domain")
    await services.expiration_repo.update_fields(
        (await services.expiration_repo.list_by_type(ItemType.DOMAIN, offset=0, limit=1))[0].id,
        expiration_date=today + timedelta(days=1),
    )
    await sync.pull()

    quiet = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert quiet is not None
    assert quiet.expiration_date is None
    assert quiet.status is ItemStatus.PAUSED

    digests = await services.reminders.collect_due_digests()
    names = {entry.item.display_name for digest in digests for entry in digest.entries}
    assert "203.0.113.10 · North" not in names
    assert "203.0.113.11 · North" in names
    assert "Due domain" in names


async def test_missing_proxy_archives_only_the_linked_item(services) -> None:
    http = FakeHttp()
    http.proxies = [_proxy(), _proxy(id=OTHER_ID, ip="203.0.113.11")]
    sync = _sync(services, http)
    await _local_domain(services)
    local_proxy = await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Desk proxy",
        expiration_date=date(2026, 10, 1),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    await sync.pull()
    http.proxies = [_proxy()]
    await sync.pull()

    gone = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, OTHER_ID)
    assert gone is not None
    assert gone.status is ItemStatus.ARCHIVED
    kept = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert kept is not None
    assert kept.status is ItemStatus.ACTIVE
    local = await services.expiration_repo.get_by_id(local_proxy.id)
    assert local is not None
    assert local.status is ItemStatus.ACTIVE
    domain = await services.expiration_repo.list_by_type(ItemType.DOMAIN, offset=0, limit=5)
    assert domain[0].status is not ItemStatus.ARCHIVED


async def test_list_failure_does_not_archive(services) -> None:
    http = FakeHttp()
    http.proxies = [_proxy()]
    sync = _sync(services, http)
    await sync.pull()
    http.fail = "list"
    http.proxies = []
    await sync.pull()
    item = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert item is not None
    assert item.status is ItemStatus.ACTIVE


async def test_renew_patches_before_local_save(services) -> None:
    http = FakeHttp()
    http.proxies = [_proxy(renewalDate="2026-08-01", assignment=None)]
    sync = _sync(services, http)
    await sync.pull()
    item = await services.expiration_repo.get_by_external(EXTERNAL_SOURCE, PROXY_ID)
    assert item is not None

    renewed = await services.expiration.renew(
        user_id=111,
        item_id=item.id,
        new_expiration=date(2026, 9, 15),
    )
    assert renewed.expiration_date == date(2026, 9, 15)
    patches = [call for call in http.calls if call[0] == "PATCH"]
    assert len(patches) == 1
    assert patches[0][1].endswith(f"/api/integrations/hermes/proxies/{PROXY_ID}")
    assert json.loads(patches[0][3]) == {"renewalDate": "2026-09-15"}
    assert patches[0][2]["Authorization"] == "Bearer test-token"

    http.fail = "patch"
    with pytest.raises(ExpirationServiceFault) as caught:
        await services.expiration.renew(
            user_id=111,
            item_id=item.id,
            new_expiration=date(2026, 10, 1),
        )
    assert caught.value.message_key == "sync_failed"
    assert caught.value.category is ExpirationErrorCategory.INTERNAL
    current = await services.expiration_repo.get_by_id(item.id)
    assert current is not None
    assert current.expiration_date == date(2026, 9, 15)


async def test_scheduler_runs_prepare_on_tick(services) -> None:
    seen: list[str] = []

    async def prepare() -> None:
        seen.append("pull")

    async def deliver(_digest) -> None:
        seen.append("deliver")

    scheduler = ReminderScheduler(
        reminder_service=services.reminders,
        interval_seconds=60,
        deliver=deliver,
        prepare=prepare,
    )
    await scheduler.tick()
    assert seen == ["pull"]


async def test_migration_preserves_existing_rows(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "database.connection.MIGRATIONS",
        [(1, upgrade_001), (2, upgrade_002)],
    )
    path = tmp_path / "legacy.db"
    db = Database(path)
    await db.initialize()
    await db.execute(
        """
        INSERT INTO expiration_items (
            item_type, display_name, expiration_date, renewal_period_unit,
            status, reminder_mode, created_by, created_at, updated_at
        ) VALUES (
            'domain', 'Kept domain', '2026-09-18', 'none',
            'active', 'global', 111, datetime('now'), datetime('now')
        )
        """
    )
    await db.commit()
    created = await db.fetchone(
        "SELECT id FROM expiration_items WHERE display_name = ?",
        ("Kept domain",),
    )
    assert created is not None
    await db.execute(
        """
        INSERT INTO sent_reminders (
            item_id, expiration_date, reminder_kind, reminder_offset,
            recipient_user_id, sent_at
        ) VALUES (?, '2026-09-18', 'daily', 20260918, 111, datetime('now'))
        """,
        (int(created["id"]),),
    )
    await db.execute(
        """
        INSERT INTO expiration_items (
            item_type, display_name, expiration_date, renewal_period_unit,
            status, reminder_mode, created_by, created_at, updated_at
        ) VALUES (
            'proxy', 'Local proxy', '2026-10-01', 'none',
            'active', 'global', 111, datetime('now'), datetime('now')
        )
        """
    )
    await db.commit()

    await upgrade_003(db.require_connection())
    kept = await db.fetchone(
        "SELECT * FROM expiration_items WHERE display_name = ?",
        ("Kept domain",),
    )
    local = await db.fetchone(
        "SELECT * FROM expiration_items WHERE display_name = ?",
        ("Local proxy",),
    )
    assert kept is not None and local is not None
    assert kept["expiration_date"] == "2026-09-18"
    assert kept["external_source"] is None
    assert kept["external_id"] is None
    assert local["external_source"] is None
    reminder = await db.fetchone(
        "SELECT item_id FROM sent_reminders WHERE item_id = ?",
        (int(created["id"]),),
    )
    assert reminder is not None
    problems = await db.fetchall("PRAGMA foreign_key_check")
    assert problems == []

    await db.execute(
        """
        INSERT INTO expiration_items (
            item_type, display_name, expiration_date, renewal_period_unit,
            status, reminder_mode, created_by, created_at, updated_at,
            external_source, external_id
        ) VALUES (
            'proxy', 'Linked', NULL, 'none', 'paused', 'global', 0,
            datetime('now'), datetime('now'), 'vm-control', ?
        )
        """,
        (PROXY_ID,),
    )
    await db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute(
            """
            INSERT INTO expiration_items (
                item_type, display_name, expiration_date, renewal_period_unit,
                status, reminder_mode, created_by, created_at, updated_at,
                external_source, external_id
            ) VALUES (
                'proxy', 'Duplicate', '2026-11-01', 'none', 'active', 'global', 0,
                datetime('now'), datetime('now'), 'vm-control', ?
            )
            """,
            (PROXY_ID,),
        )
    await db.close()
