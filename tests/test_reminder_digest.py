"""UTC daily digest reminder behaviour."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bot.views.expirations import render_reminder_digest_parts
from models.expiration import ItemType, ReminderKind, ReminderMode, RenewalUnit
from services.reminder_scheduler import ReminderScheduler
from services.reminder_service import (
    DigestEntry,
    DueDigest,
    DueReminder,
    digest_status_label,
    sort_digest_entries,
    utc_date_key,
)
from tests.conftest import make_settings


async def _item(
    services,
    *,
    name: str,
    expires: date,
    mode: ReminderMode = ReminderMode.GLOBAL,
    status: str = "active",
):
    item = await services.expiration.create_record(
        user_id=111,
        item_type=ItemType.PROXY,
        display_name=name,
        expiration_date=expires,
        renewal_period_value=None,
        renewal_period_unit=RenewalUnit.NONE,
        reminder_mode=mode,
        notes=None,
    )
    if status == "paused":
        item = await services.expiration.pause(user_id=111, item_id=item.id)
    elif status == "archived":
        item = await services.expiration.archive(user_id=111, item_id=item.id)
    return item


def _force_digest_window(services, monkeypatch, today: date) -> None:
    monkeypatch.setattr(services.reminders, "today", lambda: today)
    monkeypatch.setattr(services.expiration, "today", lambda: today)
    monkeypatch.setattr(services.reminders, "_is_digest_window_open", lambda *_a, **_k: True)


async def test_eight_days_left_excluded(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="Far", expires=today + timedelta(days=8))
    digests = await services.reminders.collect_due_digests()
    assert digests == []


@pytest.mark.parametrize("days", [7, 6, 1, 0, -1, -4])
async def test_window_and_overdue_included(services, monkeypatch, days: int) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name=f"D{days}", expires=today + timedelta(days=days))
    digests = await services.reminders.collect_due_digests()
    assert len(digests) == 2  # recipients 111 and 222
    names = {e.item.display_name for e in digests[0].entries}
    assert f"D{days}" in names


async def test_paused_archived_disabled_excluded(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="Paused", expires=today + timedelta(days=3), status="paused")
    await _item(services, name="Archived", expires=today + timedelta(days=3), status="archived")
    await _item(
        services,
        name="Quiet",
        expires=today + timedelta(days=3),
        mode=ReminderMode.NONE,
    )
    digests = await services.reminders.collect_due_digests()
    assert digests == []


async def test_renew_beyond_and_within_window(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    item = await _item(services, name="RenewMe", expires=today)
    digests = await services.reminders.collect_due_digests()
    assert digests
    await services.expiration.renew(
        user_id=111, item_id=item.id, new_expiration=today + timedelta(days=40)
    )
    digests = await services.reminders.collect_due_digests()
    assert digests == []

    item2 = await _item(services, name="NearRenew", expires=today)
    await services.expiration.renew(
        user_id=111, item_id=item2.id, new_expiration=today + timedelta(days=5)
    )
    digests = await services.reminders.collect_due_digests()
    names = {e.item.display_name for d in digests for e in d.entries}
    assert "NearRenew" in names
    assert all(e.days_until == 5 for d in digests for e in d.entries if e.item.id == item2.id)


async def test_one_digest_multiple_records_and_empty(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="A", expires=today - timedelta(days=2))
    await _item(services, name="B", expires=today)
    await _item(services, name="C", expires=today + timedelta(days=3))
    digests = await services.reminders.collect_due_digests()
    assert len(digests) == 2
    assert len(digests[0].entries) == 3
    ordered = [e.item.display_name for e in digests[0].entries]
    assert ordered == ["A", "B", "C"]

    # No eligible → nothing.
    for item in await services.expiration_repo.list_active_for_reminders():
        await services.expiration.pause(user_id=111, item_id=item.id)
    assert await services.reminders.collect_due_digests() == []


async def test_dedup_same_day_and_restart(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="Once", expires=today + timedelta(days=2))
    first = await services.reminders.collect_due_digests()
    assert first
    for digest in first:
        claimed = await services.reminders.claim_digest(digest)
        assert claimed
    second = await services.reminders.collect_due_digests()
    assert second == []


async def test_recipients_independent(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="Shared", expires=today + timedelta(days=1))
    digests = await services.reminders.collect_due_digests()
    by_user = {d.recipient_user_id: d for d in digests}
    assert set(by_user) == {111, 222}
    await services.reminders.claim_digest(by_user[111])
    again = await services.reminders.collect_due_digests()
    assert [d.recipient_user_id for d in again] == [222]


async def test_catchup_same_day_not_historical(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    monkeypatch.setattr(services.reminders, "today", lambda: today)
    monkeypatch.setattr(services.expiration, "today", lambda: today)
    await _item(services, name="Catch", expires=today)

    # Before 07:30 UTC → closed.
    monkeypatch.setattr(
        services.reminders,
        "_is_digest_window_open",
        lambda day, _time: False,
    )
    assert await services.reminders.collect_due_digests() == []

    # After 07:30 same day → open.
    monkeypatch.setattr(services.reminders, "_is_digest_window_open", lambda day, _time: True)
    digests = await services.reminders.collect_due_digests()
    assert digests
    for digest in digests:
        await services.reminders.claim_digest(digest)

    # Jump several days later: only today's (new) digest key matters; no replay of 08-08.
    later = today + timedelta(days=5)
    monkeypatch.setattr(services.reminders, "today", lambda: later)
    monkeypatch.setattr(services.expiration, "today", lambda: later)
    digests = await services.reminders.collect_due_digests()
    assert digests
    assert all(d.digest_date == later for d in digests)
    later_key = utc_date_key(later)
    earlier_key = utc_date_key(today)
    for digest in digests:
        for entry in digest.entries:
            # Historical same-UTC-day claim may still exist — that is fine.
            assert await services.reminder_repo.was_sent(
                item_id=entry.item.id,
                expiration_date=entry.item.expiration_date,
                reminder_kind=ReminderKind.DAILY,
                reminder_offset=earlier_key,
                recipient_user_id=digest.recipient_user_id,
            )
            # Today's (later) digest has not been claimed yet — no historical replay.
            assert not await services.reminder_repo.was_sent(
                item_id=entry.item.id,
                expiration_date=entry.item.expiration_date,
                reminder_kind=ReminderKind.DAILY,
                reminder_offset=later_key,
                recipient_user_id=digest.recipient_user_id,
            )


async def test_sorting_and_status_labels() -> None:
    today = date(2026, 8, 8)

    class _Item:
        def __init__(self, name: str, expires: date):
            self.display_name = name
            self.expiration_date = expires
            self.item_type = ItemType.PROXY

    entries = [
        DigestEntry(item=_Item("Future", today + timedelta(days=5)), days_until=5),  # type: ignore[arg-type]
        DigestEntry(item=_Item("Today", today), days_until=0),  # type: ignore[arg-type]
        DigestEntry(item=_Item("Old", today - timedelta(days=3)), days_until=-3),  # type: ignore[arg-type]
        DigestEntry(item=_Item("Yday", today - timedelta(days=1)), days_until=-1),  # type: ignore[arg-type]
        DigestEntry(item=_Item("Soon", today + timedelta(days=2)), days_until=2),  # type: ignore[arg-type]
    ]
    ordered = [e.item.display_name for e in sort_digest_entries(entries)]
    assert ordered == ["Old", "Yday", "Today", "Soon", "Future"]
    assert digest_status_label(7) == "7 days left"
    assert digest_status_label(1) == "Expires tomorrow"
    assert digest_status_label(0) == "Expires today"
    assert digest_status_label(-1) == "Expired 1 day ago"
    assert digest_status_label(-2) == "Expired 2 days ago"


async def test_utc_boundary_not_local_tz(services, monkeypatch) -> None:
    """Reminder 'today' follows configured timezone (UTC), not a Kyiv shift."""
    # 2026-08-08 22:30 UTC == 2026-08-09 01:30 Europe/Kyiv
    fixed = datetime(2026, 8, 8, 22, 30, tzinfo=timezone.utc)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed.replace(tzinfo=None)
            return fixed.astimezone(tz)

    monkeypatch.setattr("utils.dates.datetime", _FixedDatetime)
    settings = make_settings(timezone="UTC")
    from utils.dates import today_in_timezone

    assert today_in_timezone("UTC") == date(2026, 8, 8)
    assert today_in_timezone("Europe/Kyiv") == date(2026, 8, 9)
    # Service uses settings timezone (UTC).
    svc_today = today_in_timezone(settings.timezone)
    assert svc_today == date(2026, 8, 8)


async def test_digest_split_when_too_large(services) -> None:
    today = date(2026, 8, 8)
    template = await _item(services, name="Sample", expires=today)
    entries = [
        DigestEntry(
            item=replace(
                template,
                id=i + 1,
                display_name=f"Very Long Name {i} " + ("X" * 80),
                expiration_date=today + timedelta(days=i % 5),
            ),
            days_until=i % 5,
        )
        for i in range(80)
    ]
    parts = render_reminder_digest_parts(entries, limit=800)
    assert len(parts) > 1
    assert all(len(part) <= 800 for part in parts)
    assert "Expiration reminders" in parts[0]
    assert "need attention" in parts[-1]


async def test_snooze_suppresses_without_duplicate(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    item = await _item(services, name="Snoozy", expires=today + timedelta(days=2))
    await services.reminders.snooze_tomorrow(user_id=111, item_id=item.id)
    digests = await services.reminders.collect_due_digests()
    for digest in digests:
        if digest.recipient_user_id == 111:
            assert all(e.item.id != item.id for e in digest.entries)
        else:
            assert any(e.item.id == item.id for e in digest.entries)

    # Next day: snooze no longer suppresses; still only one digest stream.
    tomorrow = today + timedelta(days=1)
    _force_digest_window(services, monkeypatch, tomorrow)
    digests = await services.reminders.collect_due_digests()
    user111 = next(d for d in digests if d.recipient_user_id == 111)
    assert any(e.item.id == item.id for e in user111.entries)
    await services.reminders.claim_digest(user111)
    again = await services.reminders.collect_due_digests()
    assert all(d.recipient_user_id != 111 for d in again)


async def test_scheduler_delivers_digest_once(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    _force_digest_window(services, monkeypatch, today)
    await _item(services, name="Sched", expires=today)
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
    await scheduler.tick()
    first = len(sent)
    assert first == 2
    await scheduler.tick()
    assert len(sent) == first


async def test_legacy_mark_sent_helpers(services) -> None:
    today = date(2026, 8, 8)
    item = await _item(services, name="Legacy", expires=today)
    due = DueReminder(
        item=item,
        kind=ReminderKind.DAILY,
        offset=utc_date_key(today),
        recipient_user_id=111,
    )
    assert await services.reminders.mark_sent(due)
    await services.reminders.unmark_sent(due)
    assert not await services.reminder_repo.was_sent(
        item_id=item.id,
        expiration_date=item.expiration_date,
        reminder_kind=ReminderKind.DAILY,
        reminder_offset=utc_date_key(today),
        recipient_user_id=111,
    )


async def test_migration_v2_applies(tmp_path) -> None:
    from database.connection import Database
    from database.migrations import MIGRATIONS

    db = Database(tmp_path / "mig.db")
    await db.initialize()
    assert await db.current_version() == max(v for v, _ in MIGRATIONS)
    # Create via settings path (ensure_global_rules seeds the new default window):
    settings = make_settings(database_path=tmp_path / "mig2.db")
    from services.container import build_services

    container = build_services(settings)
    await container.database.initialize()
    await container.expiration.ensure_global_rules()
    rules = await container.reminder_repo.get_global_rules()
    assert rules is not None
    assert rules.offsets == (7,)
    assert rules.daily_after_expiration is True
    await container.database.close()
    await db.close()


async def test_digest_window_uses_catchup_hours(services, monkeypatch) -> None:
    today = date(2026, 8, 8)
    monkeypatch.setattr(services.reminders, "today", lambda: today)
    target = datetime(2026, 8, 8, 7, 30, tzinfo=ZoneInfo("UTC"))

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            value = target + timedelta(hours=10)
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr("services.reminder_service.datetime", _Now)
    assert services.reminders._is_digest_window_open(today, "07:30") is True

    class _Late(datetime):
        @classmethod
        def now(cls, tz=None):
            value = target + timedelta(hours=40)
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr("services.reminder_service.datetime", _Late)
    assert services.reminders._is_digest_window_open(today, "07:30") is False
