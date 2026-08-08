"""Reminder evaluation, delivery marking, and snooze handling."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from config.settings import Settings
from models.expiration import ExpirationItem, ItemStatus, ReminderKind, ReminderMode
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.expiration_service import ExpirationService
from utils.dates import add_days, combine_local_time, days_until, today_in_timezone

logger = logging.getLogger(__name__)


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
        return today_in_timezone(self._settings.timezone)

    async def collect_due(self) -> list[DueReminder]:
        await self._expiration.ensure_global_rules()
        today = self.today()
        notification_time = await self.get_notification_time()
        due: list[DueReminder] = []
        recipients = sorted(self._settings.allowed_user_ids)

        items = await self._items.list_active_for_reminders()
        for item in items:
            if item.status != ItemStatus.ACTIVE:
                continue
            if item.reminder_mode == ReminderMode.NONE:
                continue
            rules = await self._expiration.effective_rules(item)
            if rules is None:
                continue
            for offset in rules.offsets:
                target = add_days(item.expiration_date, -offset)
                if not self._is_due_for_day(target, today, notification_time):
                    continue
                kind = ReminderKind.ON_DAY if offset == 0 else ReminderKind.OFFSET
                for user_id in recipients:
                    if await self._reminders.was_sent(
                        item_id=item.id,
                        expiration_date=item.expiration_date,
                        reminder_kind=kind,
                        reminder_offset=offset,
                        recipient_user_id=user_id,
                    ):
                        continue
                    if self._is_backed_off(item.id, user_id, kind, offset):
                        continue
                    due.append(
                        DueReminder(
                            item=item,
                            kind=kind,
                            offset=offset,
                            recipient_user_id=user_id,
                        )
                    )

            if rules.daily_after_expiration and item.expiration_date < today:
                overdue_days = days_until(item.expiration_date, today) * -1
                # One daily reminder per calendar day after expiration.
                if overdue_days >= 1 and self._is_due_for_day(today, today, notification_time):
                    for user_id in recipients:
                        if await self._reminders.was_sent(
                            item_id=item.id,
                            expiration_date=item.expiration_date,
                            reminder_kind=ReminderKind.DAILY_AFTER,
                            reminder_offset=overdue_days,
                            recipient_user_id=user_id,
                        ):
                            continue
                        if self._is_backed_off(
                            item.id, user_id, ReminderKind.DAILY_AFTER, overdue_days
                        ):
                            continue
                        due.append(
                            DueReminder(
                                item=item,
                                kind=ReminderKind.DAILY_AFTER,
                                offset=overdue_days,
                                recipient_user_id=user_id,
                            )
                        )

        for snooze in await self._reminders.due_snoozes(today):
            item = await self._items.get_by_id(int(snooze["item_id"]))
            if item is None or item.status != ItemStatus.ACTIVE:
                await self._reminders.consume_snooze(int(snooze["id"]))
                continue
            user_id = int(snooze["recipient_user_id"])
            if await self._reminders.was_sent(
                item_id=item.id,
                expiration_date=item.expiration_date,
                reminder_kind=ReminderKind.SNOOZE,
                reminder_offset=0,
                recipient_user_id=user_id,
            ):
                await self._reminders.consume_snooze(int(snooze["id"]))
                continue
            due.append(
                DueReminder(
                    item=item,
                    kind=ReminderKind.SNOOZE,
                    offset=0,
                    recipient_user_id=user_id,
                    snooze_id=int(snooze["id"]),
                )
            )
        return due

    def _is_due_for_day(self, target_day: date, today: date, notification_time: str) -> bool:
        """Return True when the reminder day is today or within the catch-up window."""
        if target_day == today:
            return self._notification_time_reached(notification_time)
        if target_day > today:
            return False
        # Missed reminder catch-up.
        window = timedelta(hours=self._settings.reminder_catchup_window_hours)
        target_dt = combine_local_time(
            target_day,
            notification_time,
            self._settings.timezone,
        )
        now = datetime.now(tz=target_dt.tzinfo)
        return now - target_dt <= window

    def _notification_time_reached(self, notification_time: str) -> bool:
        now = datetime.now(
            tz=combine_local_time(
                self.today(),
                notification_time,
                self._settings.timezone,
            ).tzinfo
        )
        hour_s, minute_s = notification_time.split(":", 1)
        threshold = now.replace(hour=int(hour_s), minute=int(minute_s), second=0, microsecond=0)
        return now >= threshold

    def _backoff_key(self, item_id: int, user_id: int, kind: ReminderKind, offset: int) -> str:
        return f"{item_id}:{user_id}:{kind.value}:{offset}"

    def _is_backed_off(self, item_id: int, user_id: int, kind: ReminderKind, offset: int) -> bool:
        key = self._backoff_key(item_id, user_id, kind, offset)
        until = self._retry_backoff.get(key)
        if until is None:
            return False
        return datetime.utcnow() < until

    def record_failure(self, item_id: int, user_id: int, kind: ReminderKind, offset: int) -> None:
        key = self._backoff_key(item_id, user_id, kind, offset)
        # Bounded retry: wait 30 minutes before retrying the same delivery.
        self._retry_backoff[key] = datetime.utcnow() + timedelta(minutes=30)

    def clear_failure(self, item_id: int, user_id: int, kind: ReminderKind, offset: int) -> None:
        self._retry_backoff.pop(self._backoff_key(item_id, user_id, kind, offset), None)

    async def mark_sent(self, due: DueReminder) -> bool:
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
        return True  # idempotent success for UX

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
