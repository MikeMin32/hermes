"""Expiration Registry domain, browsing, add/edit/renew, search, and security."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from bot.callbacks.common import Section
from bot.callbacks.expirations import ExpConfirmCallback, ExpItemCallback, ExpTypeCallback
from bot.keyboards.expirations import type_list_keyboard
from bot.keyboards.main import main_menu_keyboard
from models.expiration import ItemStatus, ItemType, ReminderMode, RenewalUnit
from services.expiration_pending import ExpPendingKind
from services.expiration_service import ExpirationErrorCategory, ExpirationServiceFault
from services.reminder_scheduler import ReminderScheduler
from services.reminder_service import DueReminder
from utils.dates import (
    DateParseError,
    add_calendar_months,
    add_calendar_years,
    parse_user_date,
)
from utils.sensitive import contains_sensitive_markers


async def test_all_six_record_types_exist() -> None:
    assert [t.value for t in ItemType] == [
        "proxy",
        "device",
        "subscription",
        "domain",
        "server",
        "other",
    ]


async def test_type_counts_and_browse_filter(services) -> None:
    svc = services.expiration
    await svc.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=1,
        renewal_period_unit=RenewalUnit.MONTHS,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    await svc.create_record(
        user_id=111,
        item_type=ItemType.DEVICE,
        display_name="Device A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.NONE,
        notes=None,
    )
    counts = {c.item_type: c.count for c in await svc.type_counts()}
    assert counts[ItemType.PROXY] == 1
    assert counts[ItemType.DEVICE] == 1
    proxies, total = await svc.list_by_type(ItemType.PROXY, page=0)
    assert total == 1
    assert proxies[0].item_type is ItemType.PROXY


async def test_archived_excluded_from_counts_and_lists(services) -> None:
    svc = services.expiration
    item = await svc.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    await svc.archive(user_id=111, item_id=item.id)
    counts = {c.item_type: c.count for c in await svc.type_counts()}
    assert counts[ItemType.PROXY] == 0
    rows, total = await svc.list_by_type(ItemType.PROXY, page=0)
    assert total == 0
    assert rows == []


async def test_category_add_button_and_callback_uses_ids() -> None:
    from datetime import datetime

    from models.expiration import ExpirationItem

    item = ExpirationItem(
        id=42,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        status=ItemStatus.ACTIVE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
        created_by=111,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    markup = type_list_keyboard(ItemType.PROXY, [item], page=0, total=1, page_size=8)
    texts = [b.text for row in markup.inline_keyboard for b in row]
    assert any("Add proxy" in (t or "") for t in texts)
    packed = ExpItemCallback(item_id=42).pack()
    assert "Proxy" not in packed
    assert ExpTypeCallback(item_type=ItemType.PROXY, page=0).pack()


async def test_expiring_soon_ordering_and_filters(services, monkeypatch) -> None:
    svc = services.expiration
    today = date(2026, 8, 6)
    monkeypatch.setattr(svc, "today", lambda: today)

    async def create(name, when, item_type=ItemType.PROXY):
        return await svc.create_record(
            user_id=111,
            item_type=item_type,
            display_name=name,
            expiration_date=when,
            renewal_period_value=None,
            renewal_period_unit=RenewalUnit.NONE,
            reminder_mode=ReminderMode.GLOBAL,
            notes=None,
        )

    await create("Expired", today - timedelta(days=2))
    await create("Today", today)
    await create("Week", today + timedelta(days=3))
    await create("Month", today + timedelta(days=20))
    await create("Later Domain", today + timedelta(days=3), ItemType.DOMAIN)
    paused = await create("Paused", today + timedelta(days=1))
    await svc.pause(user_id=111, item_id=paused.id)

    rows, total = await svc.list_expiring_soon(item_type=None, page=0)
    names = [r.display_name for r in rows]
    assert names[0] == "Expired"
    assert "Paused" not in names
    assert total == 5
    assert "Later Domain" in names

    proxy_only, _ = await svc.list_expiring_soon(item_type=ItemType.PROXY, page=0)
    assert all(r.item_type is ItemType.PROXY for r in proxy_only)
    assert svc.urgency_bucket(proxy_only[0]).value == "expired"


async def test_date_parsing_and_rejection() -> None:
    assert parse_user_date("2026-09-18") == date(2026, 9, 18)
    assert parse_user_date("18.09.2026") == date(2026, 9, 18)
    assert parse_user_date("18/09/2026") == date(2026, 9, 18)
    with pytest.raises(DateParseError):
        parse_user_date("2026-02-30")
    with pytest.raises(DateParseError):
        parse_user_date("31/02/2026")
    with pytest.raises(DateParseError):
        parse_user_date("09-18-2026")


async def test_sensitive_input_rejected(services) -> None:
    svc = services.expiration
    assert contains_sensitive_markers("BEGIN PRIVATE KEY")
    assert contains_sensitive_markers("BOT_TOKEN=abc")
    assert contains_sensitive_markers("PASSWORD=secret")
    assert contains_sensitive_markers("host 10.0.0.5")
    with pytest.raises(ExpirationServiceFault) as exc:
        svc.validate_display_name("BOT_TOKEN=x")
    assert exc.value.category is ExpirationErrorCategory.SENSITIVE
    with pytest.raises(ExpirationServiceFault):
        svc.validate_notes("x" * (services.settings.expiration_notes_max_length + 1))


async def test_create_requires_confirmation_store_and_idempotent_consume(services) -> None:
    store = services.expiration_pending
    pending = store.create(
        user_id=111,
        kind=ExpPendingKind.CREATE,
        payload={
            "item_type": "proxy",
            "display_name": "Proxy A",
            "expiration_date": "2026-09-18",
            "renewal_period_value": 1,
            "renewal_period_unit": "months",
            "reminder_mode": "global",
            "notes": None,
        },
    )
    packed = ExpConfirmCallback(action_id=pending.action_id).pack()
    assert "Proxy" not in packed
    assert "2026-09-18" not in packed
    outcome, action = store.consume(action_id=pending.action_id, user_id=111)
    assert outcome.value == "ok"
    assert action is not None
    outcome2, _ = store.consume(action_id=pending.action_id, user_id=111)
    assert outcome2.value == "not_found"


async def test_edit_and_archive_audit_without_notes(services) -> None:
    svc = services.expiration
    item = await svc.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes="private note text",
    )
    await svc.update_field(user_id=111, item_id=item.id, field="display_name", value="Proxy B")
    await svc.archive(user_id=111, item_id=item.id)
    rows = await services.database.fetchall(
        "SELECT action_type, changed_fields, metadata_json FROM audit_events ORDER BY id"
    )
    actions = [r["action_type"] for r in rows]
    assert "record_created" in actions
    assert "record_updated" in actions
    assert "record_archived" in actions
    joined = " ".join(str(r["metadata_json"] or "") + str(r["changed_fields"] or "") for r in rows)
    assert "private note text" not in joined


async def test_renewal_base_and_calendar_math(services, monkeypatch) -> None:
    svc = services.expiration
    today = date(2026, 8, 6)
    monkeypatch.setattr(svc, "today", lambda: today)
    active = await svc.create_record(
        user_id=111,
        item_type=ItemType.SUBSCRIPTION,
        display_name="Sub",
        expiration_date=date(2026, 8, 18),
        renewal_period_value=1,
        renewal_period_unit=RenewalUnit.MONTHS,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    new_date = svc.compute_renewal_date(active, mode="saved")
    assert new_date == date(2026, 9, 18)

    expired = await svc.create_record(
        user_id=111,
        item_type=ItemType.SUBSCRIPTION,
        display_name="Old",
        expiration_date=date(2026, 7, 1),
        renewal_period_value=1,
        renewal_period_unit=RenewalUnit.MONTHS,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    from_today = svc.compute_renewal_date(expired, mode="saved")
    assert from_today == add_calendar_months(today, 1)

    leap = date(2024, 2, 29)
    assert add_calendar_years(leap, 1) == date(2025, 2, 28)

    renewed = await svc.renew(user_id=111, item_id=active.id, new_expiration=new_date)
    assert renewed.expiration_date == new_date


async def test_reminder_modes_disable(services) -> None:
    svc = services.expiration
    item = await svc.create_record(
        user_id=111,
        item_type=ItemType.DOMAIN,
        display_name="Dom",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.NONE,
        notes=None,
    )
    assert await svc.effective_rules(item) is None
    assert services.reminders.reminders_enabled(item) is False


async def test_scheduler_start_stop_and_dedup(services, monkeypatch) -> None:
    from services.reminder_service import DueDigest

    sent: list[DueDigest] = []

    async def deliver(digest: DueDigest) -> None:
        claimed = await services.reminders.claim_digest(digest)
        if claimed:
            sent.append(digest)

    scheduler = ReminderScheduler(
        reminder_service=services.reminders,
        interval_seconds=60,
        deliver=deliver,
    )
    await scheduler.start()
    assert scheduler.running
    await scheduler.stop()
    assert not scheduler.running

    today = date(2026, 8, 6)
    monkeypatch.setattr(services.expiration, "today", lambda: today)
    monkeypatch.setattr(services.reminders, "today", lambda: today)
    monkeypatch.setattr(services.reminders, "_is_digest_window_open", lambda *_a, **_k: True)

    item = await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=today + timedelta(days=3),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes="secret notes must not appear in reminders",
    )
    due = await services.reminders.collect_due()
    assert due
    assert {d.recipient_user_id for d in due} == {111, 222}
    for entry in due:
        await deliver(entry)
    first_count = len(sent)
    for entry in due:
        await deliver(entry)
    assert len(sent) == first_count

    from bot.views.expirations import render_reminder_digest_parts, render_reminder_message

    text = render_reminder_message(item, services.expiration)
    assert "secret notes" not in text
    assert "Notes" not in text
    assert f"id={item.id}" not in text
    digest_text = "\n".join(
        render_reminder_digest_parts(
            [
                __import__("services.reminder_service", fromlist=["DigestEntry"]).DigestEntry(
                    item=item, days_until=3
                )
            ]
        )
    )
    assert "secret notes" not in digest_text
    assert "Proxy A" in digest_text


async def test_failed_delivery_not_marked_success(services) -> None:
    today = date(2026, 8, 6)
    item = await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=today,
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    from services.reminder_service import utc_date_key

    due = DueReminder(
        item=item,
        kind=__import__("models.expiration", fromlist=["ReminderKind"]).ReminderKind.DAILY,
        offset=utc_date_key(today),
        recipient_user_id=111,
    )
    assert await services.reminders.mark_sent(due)
    await services.reminders.unmark_sent(due)
    assert not await services.reminder_repo.was_sent(
        item_id=item.id,
        expiration_date=item.expiration_date,
        reminder_kind=due.kind,
        reminder_offset=due.offset,
        recipient_user_id=111,
    )


async def test_snooze_idempotent_and_recipient_specific(services, monkeypatch) -> None:
    monkeypatch.setattr(services.reminders, "today", lambda: date(2026, 8, 6))
    item = await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=date(2026, 8, 10),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    assert await services.reminders.snooze_tomorrow(user_id=111, item_id=item.id)
    assert await services.reminders.snooze_tomorrow(user_id=111, item_id=item.id)
    rows = await services.database.fetchall("SELECT * FROM reminder_snoozes")
    assert len(rows) == 1
    assert await services.reminders.snooze_tomorrow(user_id=222, item_id=item.id)
    rows = await services.database.fetchall("SELECT * FROM reminder_snoozes")
    assert len(rows) == 2


async def test_search_pagination_and_injection_safe(services) -> None:
    svc = services.expiration
    await svc.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Alpha Proxy",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes="needle in notes",
    )
    await svc.create_record(
        user_id=111,
        item_type=ItemType.DEVICE,
        display_name="Other",
        expiration_date=date(2026, 9, 18),
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    by_name, total = await svc.search("alpha", page=0)
    assert total == 1
    assert by_name[0].display_name == "Alpha Proxy"
    by_notes, _ = await svc.search("needle", page=0)
    assert len(by_notes) == 1
    # SQL injection text treated as plain input
    rows, total = await svc.search("alpha' OR '1'='1", page=0)
    assert total == 0
    assert rows == []
    with pytest.raises(ExpirationServiceFault):
        await svc.search("x", page=0)


async def test_main_menu_has_expirations() -> None:
    texts = [b.text for row in main_menu_keyboard().inline_keyboard for b in row]
    assert texts == ["📊 Server Status", "🖥 Virtual Machines", "⏳ Expirations"]
    assert Section.EXPIRATIONS.value == "exp"


async def test_renew_clears_old_reminder_state(services, monkeypatch) -> None:
    svc = services.expiration
    today = date(2026, 8, 6)
    monkeypatch.setattr(svc, "today", lambda: today)
    item = await svc.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name="Proxy A",
        expiration_date=today + timedelta(days=3),
        renewal_period_value=30,
        renewal_period_unit=RenewalUnit.DAYS,
        reminder_mode=ReminderMode.GLOBAL,
        notes=None,
    )
    from models.expiration import ReminderKind
    from services.reminder_service import utc_date_key

    await services.reminder_repo.mark_sent(
        item_id=item.id,
        expiration_date=item.expiration_date,
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=utc_date_key(today),
        recipient_user_id=111,
    )
    new_date = today + timedelta(days=33)
    await svc.renew(user_id=111, item_id=item.id, new_expiration=new_date)
    assert not await services.reminder_repo.was_sent(
        item_id=item.id,
        expiration_date=today + timedelta(days=3),
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=utc_date_key(today),
        recipient_user_id=111,
    )


def test_no_permanent_delete_in_telegram_callbacks() -> None:
    from bot.callbacks import expirations as cb

    values = [m.value for m in cb.ExpItemAction]
    assert "delete" not in values
    assert "destroy" not in values
