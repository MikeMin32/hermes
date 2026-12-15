"""Domain models for the Expiration Registry."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


def safe_proxy_name(value: object) -> bool:
    """Only a deliberately shared label, never connection details or a UUID."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 48
        and all(c.isalnum() or c in " _()-" for c in value)
        and not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}", value.strip())
    )


class ItemType(StrEnum):
    """Fixed initial record types. New types are added via migrations."""

    PROXY = "proxy"
    DEVICE = "device"
    SUBSCRIPTION = "subscription"
    DOMAIN = "domain"
    SERVER = "server"
    OTHER = "other"

    @property
    def label(self) -> str:
        return {
            ItemType.PROXY: "Proxy",
            ItemType.DEVICE: "Device",
            ItemType.SUBSCRIPTION: "Subscription",
            ItemType.DOMAIN: "Domain",
            ItemType.SERVER: "Server",
            ItemType.OTHER: "Other",
        }[self]

    @property
    def plural_label(self) -> str:
        return {
            ItemType.PROXY: "Proxies",
            ItemType.DEVICE: "Devices",
            ItemType.SUBSCRIPTION: "Subscriptions",
            ItemType.DOMAIN: "Domains",
            ItemType.SERVER: "Servers",
            ItemType.OTHER: "Other",
        }[self]

    @property
    def icon(self) -> str:
        return {
            ItemType.PROXY: "🌐",
            ItemType.DEVICE: "📱",
            ItemType.SUBSCRIPTION: "💳",
            ItemType.DOMAIN: "🌍",
            ItemType.SERVER: "🖥",
            ItemType.OTHER: "📦",
        }[self]

    @property
    def menu_label(self) -> str:
        return f"{self.icon} {self.plural_label}"

    @property
    def singular_menu_label(self) -> str:
        return f"{self.icon} {self.label}"


class ItemStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class RenewalUnit(StrEnum):
    NONE = "none"
    DAYS = "days"
    MONTHS = "months"
    YEARS = "years"


class ReminderMode(StrEnum):
    GLOBAL = "global"
    CUSTOM = "custom"
    NONE = "none"


class ReminderKind(StrEnum):
    """Delivery kind stored in ``sent_reminders``.

    ``DAILY`` is the current once-per-UTC-day digest entry. Legacy kinds remain
    for rows written by older Hermes versions and are not used for new sends.
    """

    DAILY = "daily"
    OFFSET = "offset"
    ON_DAY = "on_day"
    DAILY_AFTER = "daily_after"
    SNOOZE = "snooze"


class UrgencyBucket(StrEnum):
    EXPIRED = "expired"
    TODAY = "today"
    NEXT_7 = "next_7"
    NEXT_30 = "next_30"
    LATER = "later"


@dataclass(slots=True, frozen=True)
class ExpirationItem:
    id: int
    item_type: ItemType
    display_name: str
    expiration_date: date | None
    renewal_period_value: int | None
    renewal_period_unit: RenewalUnit
    status: ItemStatus
    reminder_mode: ReminderMode
    notes: str | None
    created_by: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None
    external_source: str | None = None
    external_id: str | None = None

    @property
    def telegram_name(self) -> str:
        """Keep old address-bearing labels out of Telegram even if a pull fails."""
        if self.external_source != "vm-control":
            return self.display_name
        if self.display_name != "Proxy" and safe_proxy_name(self.display_name):
            return self.display_name
        # A local registry number distinguishes proxies with no current VM.
        return f"Proxy #{self.id}"


@dataclass(slots=True, frozen=True)
class ReminderRuleSet:
    scope: str
    item_id: int | None
    offsets: tuple[int, ...]
    daily_after_expiration: bool
    updated_at: datetime


@dataclass(slots=True, frozen=True)
class TypeCount:
    item_type: ItemType
    count: int


@dataclass(slots=True, frozen=True)
class AuditEvent:
    id: int
    timestamp: datetime
    user_id: int | None
    action_type: str
    record_id: int | None
    record_type: str | None
    result_category: str
    changed_fields: tuple[str, ...]
