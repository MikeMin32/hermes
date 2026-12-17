"""Business logic for the Expiration Registry."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from config.settings import Settings
from models.expiration import (
    ExpirationItem,
    ItemStatus,
    ItemType,
    ReminderMode,
    ReminderRuleSet,
    RenewalUnit,
    TypeCount,
    UrgencyBucket,
    safe_proxy_name,
)
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from utils.dates import (
    DateParseError,
    add_calendar_months,
    add_calendar_years,
    add_days,
    days_until,
    parse_user_date,
    today_in_timezone,
)
from utils.sensitive import SensitiveInputError, reject_sensitive_input

logger = logging.getLogger(__name__)

_LIKE_ESCAPE_RE = re.compile(r"([%_\\])")
PublishRenewal = Callable[[str, date], Awaitable[None]]


class ExpirationServiceError(RuntimeError):
    """Generic service failure category for handlers."""


class ExpirationErrorCategory(StrEnum):
    NOT_FOUND = "not_found"
    VALIDATION = "validation"
    SENSITIVE = "sensitive"
    CONFLICT = "conflict"
    INTERNAL = "internal"


@dataclass(slots=True)
class ExpirationServiceFault(Exception):
    category: ExpirationErrorCategory
    message_key: str = "generic"


class ExpirationService:
    def __init__(
        self,
        settings: Settings,
        items: ExpirationRepository,
        reminders: ReminderRepository,
        renewal_publisher: PublishRenewal | None = None,
        name_publisher: Callable[[str, str], Awaitable[None]] | None = None,
        status_publisher: Callable[[str, str], Awaitable[None]] | None = None,
        reminder_publisher: Callable[[str, str], Awaitable[None]] | None = None,
        imported_linker: Callable[[int], Awaitable[str | None]] | None = None,
    ) -> None:
        self._settings = settings
        self._items = items
        self._reminders = reminders
        self._name_publisher = name_publisher
        self._renewal_publisher = renewal_publisher
        self._status_publisher = status_publisher
        self._reminder_publisher = reminder_publisher
        self._imported_linker = imported_linker
        self._locks: dict[int, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    def bind_renewal_publisher(self, publisher: PublishRenewal | None) -> None:
        """Install the VM Control writer used before a linked renewal is stored."""
        self._renewal_publisher = publisher

    def bind_imported_linker(self, linker: Callable[[int], Awaitable[str | None]] | None) -> None:
        """Find the VM Control id of a row imported from this local record."""
        self._imported_linker = linker

    async def _adopt_imported(self, item: ExpirationItem) -> ExpirationItem:
        if item.external_id is not None or self._imported_linker is None:
            return item
        try:
            external_id = await self._imported_linker(item.id)
        except Exception as exc:
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL, "sync_failed") from exc
        if not external_id:
            return item
        return await self.get_any(item.id)

    async def _publishes_as_subscription(self, item: ExpirationItem) -> bool:
        if item.external_source != "vm-control" or not item.external_id:
            return False
        if item.item_type is not ItemType.PROXY:
            return True
        return await self._items.link_kind(item.external_id) == "subscription"

    async def _lock_for(self, item_id: int) -> asyncio.Lock:
        async with self._locks_guard:
            lock = self._locks.get(item_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[item_id] = lock
            return lock

    def today(self) -> date:
        return today_in_timezone(self._settings.timezone)

    async def type_counts(self) -> list[TypeCount]:
        try:
            return await self._items.count_by_type()
        except Exception as exc:
            logger.error("type_counts failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    async def list_by_type(
        self, item_type: ItemType, *, page: int
    ) -> tuple[list[ExpirationItem], int]:
        page = max(0, page)
        size = self._settings.expiration_page_size
        try:
            total = await self._items.count_for_type(item_type)
            rows = await self._items.list_by_type(item_type, offset=page * size, limit=size)
            return rows, total
        except Exception as exc:
            logger.error("list_by_type failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    async def expiring_soon_days(self) -> int:
        stored = await self._reminders.get_setting("expiring_soon_days")
        if stored is None:
            return self._settings.expiring_soon_days
        try:
            return int(stored)
        except ValueError:
            return self._settings.expiring_soon_days

    async def list_expiring_soon(
        self, *, item_type: ItemType | None, page: int
    ) -> tuple[list[ExpirationItem], int]:
        page = max(0, page)
        size = self._settings.expiration_page_size
        today = self.today()
        until = add_days(today, await self.expiring_soon_days())
        try:
            total = await self._items.count_expiring_soon(
                today=today, until=until, item_type=item_type
            )
            rows = await self._items.list_expiring_soon(
                today=today,
                until=until,
                item_type=item_type,
                offset=page * size,
                limit=size,
            )
            return rows, total
        except Exception as exc:
            logger.error("list_expiring_soon failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    def urgency_bucket(self, item: ExpirationItem) -> UrgencyBucket:
        if item.expiration_date is None:
            return UrgencyBucket.LATER
        delta = days_until(item.expiration_date, self.today())
        if delta < 0:
            return UrgencyBucket.EXPIRED
        if delta == 0:
            return UrgencyBucket.TODAY
        if delta <= 7:
            return UrgencyBucket.NEXT_7
        if delta <= self._settings.expiring_soon_days:
            return UrgencyBucket.NEXT_30
        return UrgencyBucket.LATER

    async def get(self, item_id: int) -> ExpirationItem:
        try:
            item = await self._items.get_by_id(item_id)
        except Exception as exc:
            logger.error("get item failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc
        if item is None or item.status == ItemStatus.ARCHIVED:
            raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
        return item

    async def get_any(self, item_id: int) -> ExpirationItem:
        """Load including archived (for detail views that mention archive)."""
        try:
            item = await self._items.get_by_id(item_id)
        except Exception as exc:
            logger.error("get_any failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc
        if item is None:
            raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
        return item

    def validate_display_name(self, raw: str) -> str:
        try:
            name = reject_sensitive_input(raw, field="display_name")
        except SensitiveInputError as exc:
            raise ExpirationServiceFault(ExpirationErrorCategory.SENSITIVE, "sensitive") from exc
        if not name:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        if len(name) > self._settings.expiration_name_max_length:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        return name

    def validate_notes(self, raw: str | None) -> str | None:
        if raw is None:
            return None
        text = raw.strip()
        if not text:
            return None
        try:
            text = reject_sensitive_input(text, field="notes")
        except SensitiveInputError as exc:
            raise ExpirationServiceFault(ExpirationErrorCategory.SENSITIVE, "sensitive") from exc
        if len(text) > self._settings.expiration_notes_max_length:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "notes_too_long")
        return text

    def parse_date(self, raw: str) -> date:
        try:
            return parse_user_date(raw)
        except DateParseError as exc:
            raise ExpirationServiceFault(
                ExpirationErrorCategory.VALIDATION, "invalid_date"
            ) from exc

    async def create_record(
        self,
        *,
        user_id: int,
        item_type: ItemType,
        display_name: str,
        expiration_date: date,
        renewal_period_value: int | None,
        renewal_period_unit: RenewalUnit,
        reminder_mode: ReminderMode,
        notes: str | None,
        custom_offsets: tuple[int, ...] | None = None,
        custom_daily_after: bool | None = None,
    ) -> ExpirationItem:
        name = self.validate_display_name(display_name)
        clean_notes = self.validate_notes(notes)
        self._validate_renewal(renewal_period_value, renewal_period_unit)
        try:
            item = await self._items.create(
                item_type=item_type,
                display_name=name,
                expiration_date=expiration_date,
                renewal_period_value=renewal_period_value,
                renewal_period_unit=renewal_period_unit,
                reminder_mode=reminder_mode,
                notes=clean_notes,
                created_by=user_id,
            )
            if reminder_mode == ReminderMode.CUSTOM and custom_offsets is not None:
                await self._reminders.upsert_item_rules(
                    item.id,
                    offsets=self.normalize_offsets(custom_offsets),
                    daily_after_expiration=(
                        self._settings.reminder_daily_after_expiration
                        if custom_daily_after is None
                        else custom_daily_after
                    ),
                )
            await self._items.write_audit(
                user_id=user_id,
                action_type="record_created",
                record_id=item.id,
                record_type=item.item_type.value,
                result_category="success",
                changed_fields=("display_name", "expiration_date", "renewal", "reminder_mode"),
            )
            return item
        except ExpirationServiceFault:
            raise
        except Exception as exc:
            logger.error("create_record failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    async def update_field(
        self,
        *,
        user_id: int,
        item_id: int,
        field: str,
        value: object,
    ) -> ExpirationItem:
        lock = await self._lock_for(item_id)
        async with lock:
            item = await self._adopt_imported(await self.get_any(item_id))
            if item.status == ItemStatus.ARCHIVED and field != "status":
                raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
            updates: dict = {}
            if field == "display_name":
                name = self.validate_display_name(str(value))
                if await self._publishes_as_subscription(item):
                    try:
                        if not self._name_publisher or not item.external_id:
                            raise ValueError("No publisher")
                        await self._name_publisher(item.external_id, name)
                    except Exception as exc:
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.INTERNAL, "sync_failed"
                        ) from exc
                elif item.external_source == "vm-control" and item.item_type is ItemType.PROXY:
                    if not safe_proxy_name(name):
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.VALIDATION, "invalid_proxy_name"
                        )
                    try:
                        if not self._name_publisher or not item.external_id:
                            raise ValueError("No publisher")
                        await self._name_publisher(item.external_id, name)
                    except Exception as exc:
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.INTERNAL, "proxy_save_failed"
                        ) from exc
                elif item.external_source == "vm-control" and item.external_id:
                    try:
                        if not self._name_publisher:
                            raise ValueError("No publisher")
                        await self._name_publisher(item.external_id, name)
                    except Exception as exc:
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.INTERNAL, "sync_failed"
                        ) from exc
                updates["display_name"] = name
            elif field == "expiration_date":
                new_date = value if isinstance(value, date) else self.parse_date(str(value))
                await self._push_linked_date(item, new_date)
                updates["expiration_date"] = new_date
                if item.external_source == "vm-control" and item.expiration_date is None:
                    updates["status"] = ItemStatus.ACTIVE
            elif field == "notes":
                updates["notes"] = self.validate_notes(None if value is None else str(value))
            elif field == "reminder_mode":
                mode = ReminderMode(str(value))
                if await self._publishes_as_subscription(item):
                    publisher = self._reminder_publisher
                    if publisher is None:
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.INTERNAL, "sync_failed"
                        )
                    try:
                        await publisher(item.external_id, mode.value)
                    except Exception as exc:
                        raise ExpirationServiceFault(
                            ExpirationErrorCategory.INTERNAL, "sync_failed"
                        ) from exc
                updates["reminder_mode"] = mode
            elif field == "renewal":
                if not isinstance(value, tuple) or len(value) != 2:
                    raise ExpirationServiceFault(
                        ExpirationErrorCategory.VALIDATION, "invalid_value"
                    )
                unit = RenewalUnit(value[1]) if not isinstance(value[1], RenewalUnit) else value[1]
                period_value = value[0]
                self._validate_renewal(period_value, unit)
                updates["renewal_period_value"] = period_value
                updates["renewal_period_unit"] = unit
            elif field == "status":
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
            else:
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
            try:
                updated = await self._items.update_fields(item_id, **updates)
                if updated is None:
                    raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
                await self._items.write_audit(
                    user_id=user_id,
                    action_type="record_updated",
                    record_id=item_id,
                    record_type=item.item_type.value,
                    result_category="success",
                    changed_fields=(field,),
                )
                return updated
            except ExpirationServiceFault:
                raise
            except Exception as exc:
                logger.error("update_field failed: %s", type(exc).__name__)
                raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    async def pause(self, *, user_id: int, item_id: int) -> ExpirationItem:
        return await self._set_status(
            user_id=user_id,
            item_id=item_id,
            status=ItemStatus.PAUSED,
            audit_action="record_paused",
        )

    async def resume(self, *, user_id: int, item_id: int) -> ExpirationItem:
        return await self._set_status(
            user_id=user_id,
            item_id=item_id,
            status=ItemStatus.ACTIVE,
            audit_action="record_resumed",
        )

    async def archive(self, *, user_id: int, item_id: int) -> ExpirationItem:
        return await self._set_status(
            user_id=user_id,
            item_id=item_id,
            status=ItemStatus.ARCHIVED,
            audit_action="record_archived",
        )

    async def _set_status(
        self,
        *,
        user_id: int,
        item_id: int,
        status: ItemStatus,
        audit_action: str,
    ) -> ExpirationItem:
        lock = await self._lock_for(item_id)
        async with lock:
            item = await self._adopt_imported(await self.get_any(item_id))
            if await self._publishes_as_subscription(item):
                publisher = self._status_publisher
                if publisher is None:
                    raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL, "sync_failed")
                try:
                    await publisher(item.external_id, status.value)
                except Exception as exc:
                    raise ExpirationServiceFault(
                        ExpirationErrorCategory.INTERNAL, "sync_failed"
                    ) from exc
            from datetime import datetime

            updates: dict = {"status": status}
            if status == ItemStatus.ARCHIVED:
                updates["archived_at"] = datetime.utcnow().replace(microsecond=0)
            else:
                updates["archived_at"] = None
            try:
                updated = await self._items.update_fields(item_id, **updates)
                if updated is None:
                    raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
                await self._items.write_audit(
                    user_id=user_id,
                    action_type=audit_action,
                    record_id=item_id,
                    record_type=item.item_type.value,
                    result_category="success",
                    changed_fields=("status",),
                )
                return updated
            except ExpirationServiceFault:
                raise
            except Exception as exc:
                logger.error("set_status failed: %s", type(exc).__name__)
                raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    def compute_renewal_date(
        self,
        item: ExpirationItem,
        *,
        mode: str,
        custom_date: date | None = None,
    ) -> date:
        today = self.today()
        if item.expiration_date is None or item.expiration_date < today:
            base = today
        else:
            base = item.expiration_date
        if mode == "saved":
            unit = item.renewal_period_unit
            value = item.renewal_period_value or 0
            if unit == RenewalUnit.NONE or not value:
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
            if unit == RenewalUnit.DAYS:
                return add_days(base, value)
            if unit == RenewalUnit.MONTHS:
                return add_calendar_months(base, value)
            if unit == RenewalUnit.YEARS:
                return add_calendar_years(base, value)
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        if mode == "plus_7":
            return add_days(base, 7)
        if mode == "plus_30":
            return add_days(base, 30)
        if mode == "plus_1m":
            return add_calendar_months(base, 1)
        if mode == "plus_3m":
            return add_calendar_months(base, 3)
        if mode == "plus_1y":
            return add_calendar_years(base, 1)
        if mode == "custom":
            if custom_date is None:
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_date")
            return custom_date
        raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")

    async def renew(
        self,
        *,
        user_id: int,
        item_id: int,
        new_expiration: date,
    ) -> ExpirationItem:
        lock = await self._lock_for(item_id)
        async with lock:
            item = await self._adopt_imported(await self.get(item_id))
            old_expiration = item.expiration_date
            await self._push_linked_date(item, new_expiration)
            try:
                updated = await self._items.update_fields(
                    item_id,
                    expiration_date=new_expiration,
                    status=ItemStatus.ACTIVE,
                    archived_at=None,
                )
                if updated is None:
                    raise ExpirationServiceFault(ExpirationErrorCategory.NOT_FOUND, "not_found")
                if old_expiration is not None:
                    await self._reminders.clear_for_expiration_cycle(item_id, old_expiration)
                await self._items.write_audit(
                    user_id=user_id,
                    action_type="record_renewed",
                    record_id=item_id,
                    record_type=item.item_type.value,
                    result_category="success",
                    changed_fields=("expiration_date",),
                    metadata={
                        "from": old_expiration.isoformat() if old_expiration else None,
                        "to": new_expiration.isoformat(),
                    },
                )
                return updated
            except ExpirationServiceFault:
                raise
            except Exception as exc:
                logger.error("renew failed: %s", type(exc).__name__)
                raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    async def search(self, query: str, *, page: int) -> tuple[list[ExpirationItem], int]:
        cleaned = (query or "").strip()
        min_len = self._settings.expiration_search_min_length
        max_len = self._settings.expiration_search_max_length
        if len(cleaned) < min_len or len(cleaned) > max_len:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        try:
            reject_sensitive_input(cleaned, field="query")
        except SensitiveInputError as exc:
            raise ExpirationServiceFault(ExpirationErrorCategory.SENSITIVE, "sensitive") from exc
        escaped = _LIKE_ESCAPE_RE.sub(r"\\\1", cleaned)
        page = max(0, page)
        size = self._settings.expiration_page_size
        try:
            total = await self._items.count_search(escaped)
            rows = await self._items.search(escaped, offset=page * size, limit=size)
            return rows, total
        except Exception as exc:
            logger.error("search failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL) from exc

    def normalize_offsets(self, offsets: tuple[int, ...] | list[int]) -> tuple[int, ...]:
        cleaned = sorted({int(x) for x in offsets})
        if not cleaned:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        if len(cleaned) > self._settings.reminder_max_offsets:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        for value in cleaned:
            if value < 0 or value > 3650:
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
        return tuple(cleaned)

    async def effective_rules(self, item: ExpirationItem) -> ReminderRuleSet | None:
        if item.reminder_mode == ReminderMode.NONE:
            return None
        if item.reminder_mode == ReminderMode.CUSTOM:
            custom = await self._reminders.get_item_rules(item.id)
            if custom is not None:
                return custom
        global_rules = await self._reminders.get_global_rules()
        if global_rules is not None:
            return global_rules
        return ReminderRuleSet(
            scope="global",
            item_id=None,
            offsets=self._settings.reminder_default_offsets,
            daily_after_expiration=self._settings.reminder_daily_after_expiration,
            updated_at=__import__("datetime").datetime.utcnow(),
        )

    async def ensure_global_rules(self) -> ReminderRuleSet:
        existing = await self._reminders.get_global_rules()
        if existing is not None:
            return existing
        return await self._reminders.upsert_global_rules(
            offsets=(self._settings.reminder_start_days_before,),
            daily_after_expiration=True,
        )

    async def update_global_rules(
        self,
        *,
        user_id: int,
        offsets: tuple[int, ...],
        daily_after_expiration: bool,
    ) -> ReminderRuleSet:
        normalized = self.normalize_offsets(offsets)
        rules = await self._reminders.upsert_global_rules(
            offsets=normalized,
            daily_after_expiration=daily_after_expiration,
        )
        await self._items.write_audit(
            user_id=user_id,
            action_type="reminder_settings_updated",
            record_id=None,
            record_type=None,
            result_category="success",
            changed_fields=("global_offsets", "daily_after"),
        )
        return rules

    def _validate_renewal(self, value: int | None, unit: RenewalUnit) -> None:
        if unit == RenewalUnit.NONE:
            if value not in (None, 0):
                raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")
            return
        if value is None or value <= 0 or value > 3650:
            raise ExpirationServiceFault(ExpirationErrorCategory.VALIDATION, "invalid_value")

    def format_renewal(self, item: ExpirationItem) -> str:
        unit = item.renewal_period_unit
        value = item.renewal_period_value
        if unit == RenewalUnit.NONE or not value:
            return "No automatic period"
        if unit == RenewalUnit.DAYS:
            return f"{value} day" if value == 1 else f"{value} days"
        if unit == RenewalUnit.MONTHS:
            return f"{value} month" if value == 1 else f"{value} months"
        if unit == RenewalUnit.YEARS:
            return f"{value} year" if value == 1 else f"{value} years"
        return "—"

    async def _push_linked_date(self, item: ExpirationItem, new_expiration: date) -> None:
        """Write a VM Control-linked date remotely before any local save."""
        if not item.external_source or not item.external_id:
            return
        publisher = self._renewal_publisher
        if publisher is None:
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL, "sync_failed")
        try:
            await publisher(item.external_id, new_expiration)
        except Exception as exc:
            logger.error("VM Control renewal update failed: %s", type(exc).__name__)
            raise ExpirationServiceFault(ExpirationErrorCategory.INTERNAL, "sync_failed") from exc

    def remaining_label(self, item: ExpirationItem) -> str:
        if item.expiration_date is None:
            return "no date"
        delta = days_until(item.expiration_date, self.today())
        if delta < 0:
            overdue = abs(delta)
            return f"{overdue} day overdue" if overdue == 1 else f"{overdue} days overdue"
        if delta == 0:
            return "expires today"
        if delta == 1:
            return "1 day"
        return f"{delta} days"
