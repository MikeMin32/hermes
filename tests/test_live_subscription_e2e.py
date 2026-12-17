"""Live HTTP round trip against a local VM Control test server.

Telegram delivery is not involved. The test calls the same service methods
the bot calls, over HTTP, and changes VM Control through its database service
script. Skip unless E2E_VM_CONTROL_URL is set.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from database.connection import Database
from models.expiration import ItemType
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.expiration_service import ExpirationService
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
    await database.close()


@pytest.mark.asyncio
async def test_unavailable_vm_control_is_an_error() -> None:
    client = VmControlProxyClient("http://127.0.0.1:9", os.environ["E2E_TOKEN"])
    with pytest.raises(VmControlProxyError):
        await client.list_subscriptions()
