"""UTC daily digest reminder evaluation, delivery marking, and snooze handling."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from config.settings import Settings
from models.expiration import ExpirationItem, ItemStatus, ReminderKind, ReminderMode
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.expiration_service import ExpirationService
from utils.dates import add_days, combine_local_time, days_until, today_in_timezone

logger = logging.getLogger(__name__)

TELEGRAM_MESSAGE_LIMIT = 4096
DIGEST_SPLIT_MARGIN = 64


def utc_date_key(day: date) -> int:
    """Stable integer key for a UTC calendar day (YYYYMMDD)."""
    return day.year * 10_000 + day.month * 100 + day.day


def sort_digest_entries(entries: list[DigestEntry]) -> list[DigestEntry]:
    """Sort by urgency: most overdue first, then today, then nearest future."""

    def key(entry: DigestEntry) -> tuple[int, int, str]:
        delta = entry.days_until
        if delta < 0:
            return (0, delta, entry.item.display_name.lower())
        if delta == 0:
            return (1, 0, entry.item.display_name.lower())
        return (2, delta, entry.item.display_name.lower())

    return sorted(entries, key=key)


def digest_status_label(days_until_value: int) -> str:
    if days_until_value < 0:
        overdue = abs(days_until_value)
        return "Expired 1 day ago" if overdue == 1 else f"Expired {overdue} days ago"
    if days_until_value == 0:
        return "Expires today"
    if days_until_value == 1:
        return "Expires tomorrow"
    return f"{days_until_value} days left"


@dataclass(slots=True, frozen=True)
class DigestEntry:
    item: ExpirationItem
    days_until: int


@dataclass(slots=True, frozen=True)
class DueDigest:
    recipient_user_id: int
    digest_date: date
    entries: tuple[DigestEntry, ...]


# Backward-compatible alias used by older tests/helpers during transition.
@dataclass(slots=True, frozen=True)
class DueReminder:
    item: ExpirationItem
    kind: ReminderKind
    offset: int
    recipient_user_id: int
    snooze_id: int | None = None


class ReminderService:
    def __init__(
        self,
        settings: Settings,
        expiration_service: ExpirationService,
        items: ExpirationRepository,
        reminders: ReminderRepository,
    ) -> None:
        self._settings = settings
        self._expiration = expiration_service
        self._items = items
        self._reminders = reminders
        self._retry_backoff: dict[str, datetime] = {}

    def today(self) -> date:
        """UTC calendar date used by the reminder subsystem."""
        return today_in_timezone(self._settings.timezone)

    def reminders_enabled(self, item: ExpirationItem) -> bool:
        return item.reminder_mode != ReminderMode.NONE

    def is_in_reminder_window(self, item: ExpirationItem, today: date | None = None) -> bool:
        if item.expiration_date is None:
            return False
        day = today or self.today()
        return days_until(item.expiration_date, day) <= self._settings.reminder_start_days_before

    async def collect_due_digests(self) -> list[DueDigest]:
        """Build at most one digest per recipient for the current UTC day."""
        await self._expiration.ensure_global_rules()
        today = self.today()
        notification_time = await self.get_notification_time()
        if not self._is_digest_window_open(today, notification_time):
            return []

        recipients = sorted(self._settings.allowed_user_ids)
        date_key = utc_date_key(today)
        snoozed_by_user = await self._active_snoozes_by_user(today)

        eligible: list[DigestEntry] = []
        for item in await self._items.list_active_for_reminders():
            if item.status != ItemStatus.ACTIVE or item.expiration_date is None:
                continue
            if not self.reminders_enabled(item):
                continue
            if not self.is_in_reminder_window(item, today):
                continue
            eligible.append(
                DigestEntry(item=item, days_until=days_until(item.expiration_date, today))
            )

        digests: list[DueDigest] = []
        for user_id in recipients:
            if self._is_backed_off(user_id, date_key):
                continue
            suppressed = snoozed_by_user.get(user_id, set())
            entries: list[DigestEntry] = []
            for entry in eligible:
                if entry.item.id in suppressed:
                    continue
                if await self._reminders.was_sent(
                    item_id=entry.item.id,
                    expiration_date=entry.item.expiration_date,
                    reminder_kind=ReminderKind.DAILY,
                    reminder_offset=date_key,
                    recipient_user_id=user_id,
                ):
                    continue
                entries.append(entry)
            if not entries:
                continue
            digests.append(
                DueDigest(
                    recipient_user_id=user_id,
                    digest_date=today,
                    entries=tuple(sort_digest_entries(entries)),
                )
            )
        return digests

    async def collect_due(self) -> list[DueDigest]:
        """Alias used by the scheduler."""
        return await self.collect_due_digests()

    def _is_digest_window_open(self, today: date, notification_time: str) -> bool:
        """True after today's notification time within the catch-up window.

        Never opens a window for previous UTC days — at most today's digest.
        """
        target_dt = combine_local_time(today, notification_time, self._settings.timezone)
        now = datetime.now(tz=timezone.utc).astimezone(target_dt.tzinfo)
        if now < target_dt:
            return False
        window = timedelta(hours=self._settings.reminder_catchup_window_hours)
        return now - target_dt <= window

    async def _active_snoozes_by_user(self, today: date) -> dict[int, set[int]]:
        """Map recipient → item IDs suppressed until a future remind_on date."""
        rows = await self._reminders.active_snoozes_after(today)
        mapping: dict[int, set[int]] = {}
        for row in rows:
            user_id = int(row["recipient_user_id"])
            item_id = int(row["item_id"])
            mapping.setdefault(user_id, set()).add(item_id)
        return mapping

    def _backoff_key(self, user_id: int, date_key: int) -> str:
        return f"digest:{user_id}:{date_key}"

    def _is_backed_off(self, user_id: int, date_key: int) -> bool:
        until = self._retry_backoff.get(self._backoff_key(user_id, date_key))
        if until is None:
            return False
        return datetime.now(tz=timezone.utc).replace(tzinfo=None) < until

    def record_digest_failure(self, user_id: int, digest_date: date) -> None:
        key = self._backoff_key(user_id, utc_date_key(digest_date))
        self._retry_backoff[key] = datetime.now(tz=timezone.utc).replace(tzinfo=None) + timedelta(
            minutes=30
        )

    def clear_digest_failure(self, user_id: int, digest_date: date) -> None:
        self._retry_backoff.pop(self._backoff_key(user_id, utc_date_key(digest_date)), None)

    async def claim_digest(self, digest: DueDigest) -> list[DigestEntry]:
        """Mark all digest entries as sent; return those successfully claimed."""
        date_key = utc_date_key(digest.digest_date)
        claimed: list[DigestEntry] = []
        for entry in digest.entries:
            inserted = await self._reminders.mark_sent(
                item_id=entry.item.id,
                expiration_date=entry.item.expiration_date,
                reminder_kind=ReminderKind.DAILY,
                reminder_offset=date_key,
                recipient_user_id=digest.recipient_user_id,
            )
            if inserted:
                claimed.append(entry)
        # Consume snoozes that were due today for claimed items.
        for entry in claimed:
            await self._reminders.consume_due_snoozes_for(
                item_id=entry.item.id,
                recipient_user_id=digest.recipient_user_id,
                on_or_before=digest.digest_date,
            )
        return claimed

    async def release_digest(self, digest: DueDigest, entries: list[DigestEntry]) -> None:
        date_key = utc_date_key(digest.digest_date)
        for entry in entries:
            await self._reminders.unmark_sent(
                item_id=entry.item.id,
                expiration_date=entry.item.expiration_date,
                reminder_kind=ReminderKind.DAILY,
                reminder_offset=date_key,
                recipient_user_id=digest.recipient_user_id,
            )

    async def mark_sent(self, due: DueReminder) -> bool:
        """Legacy single-entry claim (tests / compatibility)."""
        inserted = await self._reminders.mark_sent(
            item_id=due.item.id,
            expiration_date=due.item.expiration_date,
            reminder_kind=due.kind,
            reminder_offset=due.offset,
            recipient_user_id=due.recipient_user_id,
        )
        if inserted and due.snooze_id is not None:
            await self._reminders.consume_snooze(due.snooze_id)
        return inserted

    async def unmark_sent(self, due: DueReminder) -> None:
        await self._reminders.unmark_sent(
            item_id=due.item.id,
            expiration_date=due.item.expiration_date,
            reminder_kind=due.kind,
            reminder_offset=due.offset,
            recipient_user_id=due.recipient_user_id,
        )

    async def snooze_tomorrow(self, *, user_id: int, item_id: int) -> bool:
        item = await self._items.get_by_id(item_id)
        if item is None or item.status == ItemStatus.ARCHIVED:
            return False
        tomorrow = add_days(self.today(), 1)
        created = await self._reminders.create_snooze(
            item_id=item_id,
            recipient_user_id=user_id,
            remind_on=tomorrow,
        )
        await self._items.write_audit(
            user_id=user_id,
            action_type="reminder_snoozed",
            record_id=item_id,
            record_type=item.item_type.value if item else None,
            result_category="success" if created else "duplicate",
        )
        return True

    async def get_notification_time(self) -> str:
        stored = await self._reminders.get_setting("notification_time")
        return stored or self._settings.reminder_notification_time

    async def set_notification_time(self, *, user_id: int, value: str) -> str:
        text = value.strip()
        parts = text.split(":")
        if len(parts) != 2:
            raise ValueError("invalid")
        hour, minute = int(parts[0]), int(parts[1])
        if hour < 0 or hour > 23 or minute < 0 or minute > 59:
            raise ValueError("invalid")
        normalised = f"{hour:02d}:{minute:02d}"
        await self._reminders.set_setting("notification_time", normalised)
        await self._items.write_audit(
            user_id=user_id,
            action_type="reminder_settings_updated",
            record_id=None,
            record_type=None,
            result_category="success",
            changed_fields=("notification_time",),
        )
        return normalised

    async def get_expiring_soon_days(self) -> int:
        stored = await self._reminders.get_setting("expiring_soon_days")
        if stored is None:
            return self._settings.expiring_soon_days
        return int(stored)

    async def set_expiring_soon_days(self, *, user_id: int, days: int) -> int:
        if days < 1 or days > 365:
            raise ValueError("invalid")
        await self._reminders.set_setting("expiring_soon_days", str(days))
        await self._items.write_audit(
            user_id=user_id,
            action_type="reminder_settings_updated",
            record_id=None,
            record_type=None,
            result_category="success",
            changed_fields=("expiring_soon_days",),
        )
        return days
