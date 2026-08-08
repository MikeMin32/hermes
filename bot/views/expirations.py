"""HTML views for the Expiration Registry."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from models.expiration import ExpirationItem, ItemType, ReminderMode, UrgencyBucket
from services.expiration_service import ExpirationService
from utils.dates import format_date_display
from utils.formatters import (
    EMPTY_VALUE,
    SYMBOL_ACTIVE,
    SYMBOL_INACTIVE,
    SYMBOL_PARTIAL,
    SYMBOL_UNAVAILABLE,
    escape,
)

SENSITIVE_WARNING = "Do not enter passwords, tokens, credentials, IP addresses, or private keys."


def render_expirations_menu() -> str:
    return "⏳ <b>Expirations</b>\n\nChoose a section."


def render_types_menu(counts: Sequence) -> str:
    lines = ["📂 <b>Records by type</b>", "", "Select a category."]
    return "\n".join(lines)


def render_type_list(
    item_type: ItemType, items: Sequence[ExpirationItem], service: ExpirationService
) -> str:
    lines = [f"{item_type.icon} <b>{escape(item_type.plural_label)}</b>", ""]
    if not items:
        lines.append("No records in this category.")
        return "\n".join(lines)
    today = service.today()
    for item in items:
        symbol = _status_symbol(item, today)
        remaining = service.remaining_label(item)
        if item.expiration_date < today:
            overdue = remaining.replace(" overdue", " ago") if "overdue" in remaining else remaining
            lines.append(f"{symbol} {escape(item.display_name)} — expired {escape(overdue)}")
        else:
            expires = format_date_display(item.expiration_date)
            lines.append(f"{symbol} {escape(item.display_name)} — expires {escape(expires)}")
    return "\n".join(lines)


def _status_symbol(item: ExpirationItem, today: date) -> str:
    delta = (item.expiration_date - today).days
    if delta < 0:
        return SYMBOL_INACTIVE
    if delta <= 7:
        return SYMBOL_PARTIAL
    return SYMBOL_ACTIVE


def render_expiring_soon_menu() -> str:
    return "⚠️ <b>Expiring soon</b>\n\nFilter by type."


def render_expiring_soon_list(
    items: Sequence[ExpirationItem],
    service: ExpirationService,
    *,
    type_filter: ItemType | None,
) -> str:
    title = "⚠️ <b>Expiring soon</b>"
    if type_filter is not None:
        title = f"⚠️ <b>Expiring soon — {escape(type_filter.plural_label)}</b>"
    if not items:
        return f"{title}\n\nNo matching records."

    groups: dict[UrgencyBucket, list[ExpirationItem]] = {
        UrgencyBucket.EXPIRED: [],
        UrgencyBucket.TODAY: [],
        UrgencyBucket.NEXT_7: [],
        UrgencyBucket.NEXT_30: [],
    }
    for item in items:
        bucket = service.urgency_bucket(item)
        if bucket in groups:
            groups[bucket].append(item)

    headers = {
        UrgencyBucket.EXPIRED: "🔴 Expired",
        UrgencyBucket.TODAY: "🟠 Today",
        UrgencyBucket.NEXT_7: "🟡 Next 7 days",
        UrgencyBucket.NEXT_30: "🟢 Next 30 days",
    }
    lines = [title, ""]
    for bucket in (
        UrgencyBucket.EXPIRED,
        UrgencyBucket.TODAY,
        UrgencyBucket.NEXT_7,
        UrgencyBucket.NEXT_30,
    ):
        group = groups[bucket]
        if not group:
            continue
        lines.append(headers[bucket])
        lines.append("")
        for item in group:
            label = service.remaining_label(item)
            if bucket == UrgencyBucket.EXPIRED:
                lines.append(f"{escape(item.display_name)} — {escape(label)}")
            elif bucket == UrgencyBucket.TODAY:
                lines.append(f"{escape(item.display_name)} — expires today")
            else:
                lines.append(f"{escape(item.display_name)} — {escape(label)}")
        lines.append("")
    return "\n".join(lines).rstrip()


def render_record_details(item: ExpirationItem, service: ExpirationService) -> str:
    remaining = service.remaining_label(item)
    notes = escape(item.notes) if item.notes else EMPTY_VALUE
    reminder = {
        ReminderMode.GLOBAL: "Global defaults",
        ReminderMode.CUSTOM: "Custom reminders",
        ReminderMode.NONE: "No reminders",
    }[item.reminder_mode]
    updated = item.updated_at.strftime("%d %b %Y %H:%M") if item.updated_at else EMPTY_VALUE
    lines = [
        f"{item.item_type.icon} <b>{escape(item.display_name)}</b>",
        "",
        f"Type: {escape(item.item_type.label)}",
        f"Expires: {escape(format_date_display(item.expiration_date))}",
        f"Remaining: {escape(remaining)}",
        f"Renewal: {escape(service.format_renewal(item))}",
        f"Reminders: {escape(reminder)}",
        f"Status: {escape(item.status.value)}",
    ]
    if item.notes:
        lines.append(f"Notes: {notes}")
    lines.append(f"Last updated: {escape(updated)}")
    return "\n".join(lines)


def render_create_preview(
    *,
    item_type: ItemType,
    name: str,
    expires: date,
    renewal: str,
    reminders: str,
    notes: str | None,
) -> str:
    return (
        "Create this record?\n\n"
        f"Type: {escape(item_type.label)}\n"
        f"Name: {escape(name)}\n"
        f"Expires: {escape(format_date_display(expires))}\n"
        f"Renewal: {escape(renewal)}\n"
        f"Reminders: {escape(reminders)}\n"
        f"Notes: {escape(notes) if notes else 'None'}"
    )


def render_renew_confirm(item: ExpirationItem, new_date: date) -> str:
    return (
        f"Renew {escape(item.display_name)}?\n\n"
        f"Current expiration: {escape(format_date_display(item.expiration_date))}\n"
        f"New expiration: {escape(format_date_display(new_date))}"
    )


def render_archive_confirm(item: ExpirationItem) -> str:
    return (
        f"Archive {escape(item.display_name)}?\n\n"
        "Archived records leave active lists. This confirmation expires shortly."
    )


def render_add_prompt_name() -> str:
    return f"➕ <b>Add record</b>\n\nSend a display name.\n\n<i>{SENSITIVE_WARNING}</i>"


def render_add_prompt_date() -> str:
    return (
        "Send the expiration date.\n\n"
        "Formats: <code>2026-09-18</code>, <code>18.09.2026</code>, <code>18/09/2026</code>"
    )


def render_add_prompt_notes() -> str:
    return f"Optional notes — send text, or tap Skip.\n\n<i>{SENSITIVE_WARNING}</i>"


def render_search_prompt() -> str:
    return "🔎 <b>Search</b>\n\nSend a search query (name or notes)."


def render_search_results(items: Sequence[ExpirationItem], service: ExpirationService) -> str:
    lines = ["🔎 <b>Search results</b>", ""]
    if not items:
        lines.append("No matching records.")
        return "\n".join(lines)
    for item in items:
        symbol = _status_symbol(item, service.today())
        lines.append(
            f"{symbol} {item.item_type.icon} {escape(item.display_name)} — "
            f"{escape(service.remaining_label(item))}"
        )
    return "\n".join(lines)


def render_reminder_settings() -> str:
    return "⚙️ <b>Reminder settings</b>\n\nChoose what to configure."


def render_global_defaults(
    offsets: tuple[int, ...], daily_after: bool, tz: str, time_s: str
) -> str:
    offset_text = ", ".join(
        "on expiration day" if o == 0 else f"{o} days before" for o in sorted(offsets, reverse=True)
    )
    daily = "enabled" if daily_after else "disabled"
    return (
        "🌍 <b>Global defaults</b>\n\n"
        f"Offsets: {escape(offset_text)}\n"
        f"Daily after expiration: {escape(daily)}\n"
        f"Notification time: {escape(time_s)} {escape(tz)}"
    )


def render_reminder_message(item: ExpirationItem, service: ExpirationService) -> str:
    today = service.today()
    if item.expiration_date < today:
        return (
            "🔴 <b>Expired record</b>\n\n"
            f"Type: {escape(item.item_type.label)}\n"
            f"Name: {escape(item.display_name)}\n"
            f"Expired: {escape(service.remaining_label(item).replace(' overdue', ' ago'))}"
        )
    return (
        f"{SYMBOL_UNAVAILABLE} <b>Expiration reminder</b>\n\n"
        f"Type: {escape(item.item_type.label)}\n"
        f"Name: {escape(item.display_name)}\n"
        f"Expires: {escape(format_date_display(item.expiration_date))}\n"
        f"Remaining: {escape(service.remaining_label(item))}"
    )
