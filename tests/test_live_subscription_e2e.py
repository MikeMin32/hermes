"""Live HTTP round trip against a local VM Control test server.

Telegram delivery is not involved. The test calls the same service methods
the bot calls, over HTTP, and changes VM Control through its database service
script. Skip unless E2E_VM_CONTROL_URL is set.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from database.connection import Database
from models.expiration import ItemType, ReminderMode, RenewalUnit
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.expiration_service import ExpirationService, ExpirationServiceFault
from services.vm_control_proxy_client import VmControlProxyClient, VmControlProxyError
from services.vm_control_subscription_sync import VmControlSubscriptionSync
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]
VM_ROOT = Path("/home/mikemin/vm-control-hermes-sync")


pytestmark = pytest.mark.skipif(
    not os.environ.get("E2E_VM_CONTROL_URL"),
    reason="E2E_VM_CONTROL_URL is not set",
)


def _vm(*args: str) -> str:
    completed = subprocess.run(
        ["node", "scripts/e2e-vm-write.mjs", *args],
        cwd=VM_ROOT,
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    return completed.stdout.strip()


@pytest.mark.asyncio
async def test_subscription_roundtrip_and_proxy_stays_separate(tmp_path) -> None:
    base = os.environ["E2E_VM_CONTROL_URL"]
    token = os.environ["E2E_TOKEN"]
    database = Database(tmp_path / "hermes.db")
    await database.initialize()
    items = ExpirationRepository(database)
    try:
        await _new_subscription_roundtrip(database, items, base, token, tmp_path)
    finally:
        await database.close()


async def _new_subscription_roundtrip(database, items, base, token, tmp_path) -> None:
    client = VmControlProxyClient(base, token)
    sync = VmControlSubscriptionSync(items, client)
    settings = make_settings(database_path=tmp_path / "hermes.db")
    expiration = ExpirationService(
        settings,
        items,
        ReminderRepository(database),
        renewal_publisher=sync.publish_date,
        name_publisher=sync.publish_name,
        status_publisher=sync.publish_status,
        reminder_publisher=sync.publish_reminder,
    )
    expiration.bind_imported_linker(sync.ensure_imported_link)
    created = {}
    for item_type, name in (
        (ItemType.SUBSCRIPTION, "Generic mail"),
        (ItemType.SERVER, "Shelf server"),
        (ItemType.DEVICE, "Office laptop"),
        (ItemType.DOMAIN, "example.test"),
    ):
        subscription_id = await items.reserve_subscription_id(
            user_id=9,
            item_type=item_type.value,
            display_name=name,
            expiration_date="2026-12-20",
        )
        again = await items.reserve_subscription_id(
            user_id=9,
            item_type=item_type.value,
            display_name=name,
            expiration_date="2026-12-20",
        )
        assert again == subscription_id
        await sync.create(subscription_id, item_type, name, date(2026, 12, 20), 9)
        await sync.create(subscription_id, item_type, name, date(2026, 12, 20), 9)
        created[item_type] = subscription_id

    dolphin_id = await items.reserve_subscription_id(
        user_id=9,
        item_type="subscription",
        display_name="Dolphin team",
        expiration_date="2026-12-18",
    )
    await client.create_subscription(dolphin_id, "Dolphin team", "DOLPHIN", "2026-12-18")
    await sync.pull()
    dolphin = await items.get_by_external("vm-control", dolphin_id)
    assert dolphin is not None and dolphin.display_name == "Dolphin team"

    listed = {row["id"] for row in await client.list_subscriptions()}
    assert set(created.values()) <= listed

    generic = created[ItemType.SUBSCRIPTION]
    _vm("date", generic, "2026-12-28")
    await sync.pull()
    local = await items.get_by_external("vm-control", generic)
    assert local is not None
    assert local.expiration_date == date(2026, 12, 28)

    await expiration.renew(user_id=9, item_id=local.id, new_expiration=date(2027, 1, 4))
    assert _vm("read", generic) == "ACTIVE 2027-01-04"

    _vm("archive", generic)
    await sync.pull()
    archived = await items.get_by_external("vm-control", generic)
    assert archived is not None and archived.status.value == "archived"
    due = await items.list_active_for_reminders()
    assert all(item.id != archived.id for item in due)

    await expiration.resume(user_id=9, item_id=archived.id)
    assert _vm("read", generic).startswith("ACTIVE")
    await sync.pull()
    restored = await items.get_by_external("vm-control", generic)
    assert restored is not None and restored.status.value == "active"

    server = await items.get_by_external("vm-control", created[ItemType.SERVER])
    assert server is not None
    await expiration.update_field(
        user_id=9, item_id=server.id, field="expiration_date", value=date(2027, 2, 2)
    )
    server_detail = json.loads(_vm("detail", created[ItemType.SERVER]))
    assert server_detail["expirationDate"] == "2027-02-02"

    await expiration.pause(user_id=9, item_id=restored.id)
    assert json.loads(_vm("detail", generic))["status"] == "PAUSED"
    await sync.pull()
    paused = await items.get_by_external("vm-control", generic)
    assert paused is not None and paused.status.value == "paused"
    await expiration.update_field(
        user_id=9, item_id=restored.id, field="reminder_mode", value="none"
    )
    await expiration.update_field(
        user_id=9, item_id=restored.id, field="display_name", value="Generic mail renamed"
    )
    renamed = json.loads(_vm("detail", generic))
    assert renamed["reminderMode"] == "none"
    assert renamed["displayName"] == "Generic mail renamed"

    _vm("clear-date", generic)
    await sync.pull()
    unknown = await items.get_by_external("vm-control", generic)
    assert unknown is not None
    assert unknown.expiration_date is None
    assert unknown.status.value == "active"
    due = await items.list_active_for_reminders()
    assert all(item.id != unknown.id for item in due)

    before = int(_vm("count-subscriptions"))
    proxy_id = _vm("proxy")
    proxies = await client.list_proxies()
    assert any(row.get("id") == proxy_id for row in proxies)
    after = int(_vm("count-subscriptions"))
    assert after == before


def _put_import(base: str, token: str, rows: list[dict]) -> dict:
    request = urllib.request.Request(
        f"{base}/api/integrations/hermes/subscriptions",
        data=json.dumps({"rows": rows}).encode(),
        method="PUT",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read())


@pytest.mark.asyncio
async def test_imported_subscription_roundtrip(tmp_path) -> None:
    base = os.environ["E2E_VM_CONTROL_URL"]
    token = os.environ["E2E_TOKEN"]
    database = Database(tmp_path / "hermes.db")
    await database.initialize()
    items = ExpirationRepository(database)
    reminders = ReminderRepository(database)
    before = int(_vm("count-subscriptions"))
    try:
        await _imported_roundtrip(
            database, items, reminders, before, base, token, tmp_path
        )
    finally:
        await database.close()


async def _imported_roundtrip(database, items, reminders, before, base, token, tmp_path) -> None:
    shared = await items.create(
        item_type=ItemType.SERVER,
        display_name="Shared name",
        expiration_date=date(2026, 12, 20),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=9,
    )
    same_name = await items.create(
        item_type=ItemType.DOMAIN,
        display_name="Shared name",
        expiration_date=date(2026, 12, 22),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=9,
    )
    unknown = await items.create(
        item_type=ItemType.DEVICE,
        display_name="Undated phone",
        expiration_date=None,
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=9,
    )
    base_id = 1_000_000 + secrets.randbelow(900_000_000)
    for offset, item in enumerate((shared, same_name, unknown), start=1):
        await database.execute(
            "UPDATE expiration_items SET id = ? WHERE id = ?",
            (base_id + offset, item.id),
        )
    await database.commit()
    shared = await items.get_by_id(base_id + 1)
    same_name = await items.get_by_id(base_id + 2)
    unknown = await items.get_by_id(base_id + 3)
    assert shared is not None and same_name is not None and unknown is not None
    rows = [
        {
            "hermesItemId": shared.id,
            "displayName": "Shared name",
            "category": "SERVER",
            "expirationDate": "2026-12-20",
            "status": "ACTIVE",
        },
        {
            "hermesItemId": same_name.id,
            "displayName": "Shared name",
            "category": "DOMAIN",
            "expirationDate": "2026-12-22",
            "status": "ACTIVE",
        },
        {
            "hermesItemId": unknown.id,
            "displayName": "Undated phone",
            "category": "DEVICE",
            "expirationDate": None,
            "status": "ACTIVE",
        },
    ]
    first = _put_import(base, token, rows)
    assert [row["outcome"] for row in first["results"]] == ["created", "created", "created"]
    subscription_id = first["results"][0]["id"]
    second = _put_import(base, token, rows)
    assert [row["outcome"] for row in second["results"]] == [
        "already-linked",
        "already-linked",
        "already-linked",
    ]
    assert int(_vm("count-subscriptions")) == before + 3
    unknown_detail = json.loads(_vm("detail", first["results"][2]["id"]))
    assert unknown_detail["expirationDate"] is None
    assert unknown_detail["status"] == "ACTIVE"
    conflict = _put_import(
        base,
        token,
        [{**rows[0], "expirationDate": "2028-01-01"}],
    )
    assert conflict["results"][0]["outcome"] == "conflict"
    assert json.loads(_vm("detail", subscription_id))["expirationDate"] == "2026-12-20"

    client = VmControlProxyClient(base, token)
    settings = make_settings(database_path=tmp_path / "hermes.db")
    rejected = ExpirationService(
        settings,
        items,
        reminders,
        renewal_publisher=VmControlSubscriptionSync(
            items, VmControlProxyClient(base, "wrong-token")
        ).publish_date,
    )
    rejected_sync = VmControlSubscriptionSync(
        items, VmControlProxyClient(base, "wrong-token")
    )
    rejected.bind_imported_linker(rejected_sync.ensure_imported_link)
    with pytest.raises(ExpirationServiceFault):
        await rejected.renew(user_id=9, item_id=shared.id, new_expiration=date(2027, 1, 4))
    untouched = await items.get_by_id(shared.id)
    assert untouched is not None
    assert untouched.external_id is None
    assert untouched.expiration_date == date(2026, 12, 20)
    assert json.loads(_vm("detail", subscription_id))["expirationDate"] == "2026-12-20"

    sync = VmControlSubscriptionSync(items, client)
    expiration = ExpirationService(
        settings,
        items,
        reminders,
        renewal_publisher=sync.publish_date,
        name_publisher=sync.publish_name,
        status_publisher=sync.publish_status,
        reminder_publisher=sync.publish_reminder,
    )
    expiration.bind_imported_linker(sync.ensure_imported_link)
    renewed = await expiration.renew(user_id=9, item_id=shared.id, new_expiration=date(2027, 1, 4))
    assert renewed.external_id == subscription_id
    assert _vm("read", subscription_id) == "ACTIVE 2027-01-04"

    _vm("date", subscription_id, "2027-03-03")
    await sync.pull()
    pulled = await items.get_by_id(shared.id)
    assert pulled is not None
    assert pulled.expiration_date == date(2027, 3, 3)

    restarted = VmControlSubscriptionSync(items, client)
    restarted_expiration = ExpirationService(
        settings,
        items,
        reminders,
        renewal_publisher=restarted.publish_date,
        name_publisher=restarted.publish_name,
        status_publisher=restarted.publish_status,
    )
    restarted_expiration.bind_imported_linker(restarted.ensure_imported_link)
    await restarted.pull()
    linked = await items.list_by_external_source("vm-control")
    assert [item.id for item in linked].count(shared.id) == 1
    renamed = await restarted_expiration.update_field(
        user_id=9, item_id=shared.id, field="display_name", value="Shared renamed"
    )
    assert renamed.display_name == "Shared renamed"
    assert json.loads(_vm("detail", subscription_id))["displayName"] == "Shared renamed"
    await restarted_expiration.archive(user_id=9, item_id=shared.id)
    assert json.loads(_vm("detail", subscription_id))["status"] == "ARCHIVED"
    due = await items.list_active_for_reminders()
    assert all(item.id != shared.id for item in due)
    await restarted_expiration.resume(user_id=9, item_id=shared.id)
    assert json.loads(_vm("detail", subscription_id))["status"] == "ACTIVE"
    _vm("archive", subscription_id)
    await restarted.pull()
    archived = await items.get_by_id(shared.id)
    assert archived is not None and archived.status.value == "archived"
    assert int(_vm("count-subscriptions")) == before + 3


@pytest.mark.asyncio
async def test_unavailable_vm_control_is_an_error() -> None:
    client = VmControlProxyClient("http://127.0.0.1:9", os.environ["E2E_TOKEN"])
    with pytest.raises(VmControlProxyError):
        await client.list_subscriptions()
