"""Inline keyboards for the Expiration Registry."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.expirations import (
    ExpAddTypeCallback,
    ExpCancelCallback,
    ExpConfirmCallback,
    ExpItemAction,
    ExpItemCallback,
    ExpMenu,
    ExpMenuCallback,
    ExpPageCallback,
    ExpReminderChoice,
    ExpReminderPickCallback,
    ExpRenewalPickCallback,
    ExpRenewCallback,
    ExpRenewMode,
    ExpSettingsCallback,
    ExpSkipCallback,
    ExpSoonCallback,
    ExpTypeCallback,
)
from models.expiration import ExpirationItem, ItemType, TypeCount


def expirations_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⚠️ Expiring soon", callback_data=ExpMenuCallback(menu=ExpMenu.SOON))
    builder.button(text="📂 Records by type", callback_data=ExpMenuCallback(menu=ExpMenu.BY_TYPE))
    builder.button(text="➕ Add record", callback_data=ExpMenuCallback(menu=ExpMenu.ADD))
    builder.button(text="🔎 Search", callback_data=ExpMenuCallback(menu=ExpMenu.SEARCH))
    builder.button(text="⚙️ Reminder settings", callback_data=ExpMenuCallback(menu=ExpMenu.SETTINGS))
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.MAIN))
    builder.adjust(1)
    return builder.as_markup()


def types_menu_keyboard(counts: Sequence[TypeCount]) -> InlineKeyboardMarkup:
    by_type = {c.item_type: c.count for c in counts}
    builder = InlineKeyboardBuilder()
    for item_type in ItemType:
        count = by_type.get(item_type, 0)
        builder.button(
            text=f"{item_type.menu_label} · {count}",
            callback_data=ExpTypeCallback(item_type=item_type, page=0),
        )
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    builder.adjust(1)
    return builder.as_markup()


def type_list_keyboard(
    item_type: ItemType,
    items: Sequence[ExpirationItem],
    *,
    page: int,
    total: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=item.telegram_name[:40],
            callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.DETAILS),
        )
    nav: list = []
    if page > 0:
        nav.append(
            (
                "◀️ Previous",
                ExpTypeCallback(item_type=item_type, page=page - 1),
            )
        )
    if (page + 1) * page_size < total:
        nav.append(
            (
                "Next ▶️",
                ExpTypeCallback(item_type=item_type, page=page + 1),
            )
        )
    for text, data in nav:
        builder.button(text=text, callback_data=data)
    builder.button(
        text=f"➕ Add {item_type.label.lower()}",
        callback_data=ExpAddTypeCallback(item_type=item_type),
    )
    builder.button(text="↩️ Back", callback_data=ExpMenuCallback(menu=ExpMenu.BY_TYPE))
    # Items one per row; nav on one row when both present.
    widths = [1] * len(items)
    if nav:
        widths.append(len(nav))
    widths.extend([1, 1])
    builder.adjust(*widths)
    return builder.as_markup()


def soon_filter_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📋 All types", callback_data=ExpSoonCallback(type_code="all", page=0))
    for item_type in ItemType:
        builder.button(
            text=item_type.menu_label,
            callback_data=ExpSoonCallback(type_code=item_type.value, page=0),
        )
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    builder.adjust(1)
    return builder.as_markup()


def soon_list_keyboard(
    items: Sequence[ExpirationItem],
    *,
    type_code: str,
    page: int,
    total: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=item.telegram_name[:40],
            callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.DETAILS),
        )
    nav = []
    if page > 0:
        nav.append(("◀️ Previous", ExpSoonCallback(type_code=type_code, page=page - 1)))
    if (page + 1) * page_size < total:
        nav.append(("Next ▶️", ExpSoonCallback(type_code=type_code, page=page + 1)))
    for text, data in nav:
        builder.button(text=text, callback_data=data)
    builder.button(text="↩️ Back", callback_data=ExpMenuCallback(menu=ExpMenu.SOON))
    widths = [1] * len(items)
    if nav:
        widths.append(len(nav))
    widths.append(1)
    builder.adjust(*widths)
    return builder.as_markup()


def record_details_keyboard(item: ExpirationItem) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if item.external_source == "vm-control":
        for label, action in (
            ("✏️ Name", ExpItemAction.EDIT_NAME),
            ("📅 Date", ExpItemAction.EDIT_DATE),
            ("✅ Renew", ExpItemAction.RENEW),
            ("⏰ Reminders", ExpItemAction.REMINDERS),
        ):
            builder.button(
                text=label, callback_data=ExpItemCallback(item_id=item.id, action=action)
            )
        builder.button(text="↩️ Back", callback_data=ExpMenuCallback(menu=ExpMenu.BY_TYPE))
        builder.adjust(2, 2, 1)
        return builder.as_markup()
    builder.button(
        text="✏️ Edit",
        callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.EDIT_NAME),
    )
    builder.button(
        text="✅ Renew",
        callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.RENEW),
    )
    builder.button(
        text="⏰ Reminders",
        callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.REMINDERS),
    )
    if item.status.value == "paused":
        builder.button(
            text="▶️ Resume",
            callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.RESUME),
        )
    else:
        builder.button(
            text="⏸ Pause",
            callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.PAUSE),
        )
    builder.button(
        text="🗄 Archive",
        callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.ARCHIVE),
    )
    builder.button(text="↩️ Back", callback_data=ExpMenuCallback(menu=ExpMenu.BY_TYPE))
    builder.adjust(2, 2, 1, 1)
    return builder.as_markup()


def edit_fields_keyboard(item_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Display name",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.EDIT_NAME),
    )
    builder.button(
        text="Expiration date",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.EDIT_DATE),
    )
    builder.button(
        text="Renewal period",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.EDIT_RENEWAL),
    )
    builder.button(
        text="Reminder mode",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.EDIT_REMINDERS),
    )
    builder.button(
        text="Notes",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.EDIT_NOTES),
    )
    builder.button(
        text="↩️ Back",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.DETAILS),
    )
    builder.adjust(1)
    return builder.as_markup()


def renew_options_keyboard(item_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    options = (
        ("Use saved renewal period", ExpRenewMode.SAVED),
        ("+7 days", ExpRenewMode.PLUS_7),
        ("+30 days", ExpRenewMode.PLUS_30),
        ("+1 month", ExpRenewMode.PLUS_1M),
        ("+3 months", ExpRenewMode.PLUS_3M),
        ("+1 year", ExpRenewMode.PLUS_1Y),
        ("Custom date", ExpRenewMode.CUSTOM),
    )
    for text, mode in options:
        builder.button(text=text, callback_data=ExpRenewCallback(item_id=item_id, mode=mode))
    builder.button(
        text="Cancel",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.DETAILS),
    )
    builder.adjust(1)
    return builder.as_markup()


def confirm_keyboard(
    action_id: str, *, cancel_target: str, item_id: int = 0
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Confirm", callback_data=ExpConfirmCallback(action_id=action_id))
    builder.button(
        text="❌ Cancel",
        callback_data=ExpCancelCallback(target=cancel_target, item_id=item_id),
    )
    builder.adjust(2)
    return builder.as_markup()


def create_confirm_keyboard(action_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Create", callback_data=ExpConfirmCallback(action_id=action_id))
    builder.button(text="✏️ Change", callback_data=ExpCancelCallback(target="add"))
    builder.button(text="❌ Cancel", callback_data=ExpCancelCallback(target="menu"))
    builder.adjust(1)
    return builder.as_markup()


def add_type_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item_type in ItemType:
        builder.button(
            text=item_type.singular_menu_label,
            callback_data=ExpAddTypeCallback(item_type=item_type),
        )
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    builder.adjust(2)
    return builder.as_markup()


def renewal_pick_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    choices = (
        ("No automatic period", "none"),
        ("7 days", "7d"),
        ("30 days", "30d"),
        ("1 month", "1m"),
        ("3 months", "3m"),
        ("6 months", "6m"),
        ("1 year", "1y"),
        ("Custom", "custom"),
    )
    for text, code in choices:
        builder.button(text=text, callback_data=ExpRenewalPickCallback(code=code))
    builder.button(text="❌ Cancel", callback_data=ExpCancelCallback(target="menu"))
    builder.adjust(1)
    return builder.as_markup()


def reminder_pick_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Reminders enabled",
        callback_data=ExpReminderPickCallback(choice=ExpReminderChoice.GLOBAL),
    )
    builder.button(
        text="Reminders disabled",
        callback_data=ExpReminderPickCallback(choice=ExpReminderChoice.NONE),
    )
    builder.button(text="❌ Cancel", callback_data=ExpCancelCallback(target="menu"))
    builder.adjust(1)
    return builder.as_markup()


def skip_notes_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Skip", callback_data=ExpSkipCallback(what="notes"))
    builder.button(text="❌ Cancel", callback_data=ExpCancelCallback(target="menu"))
    builder.adjust(2)
    return builder.as_markup()


def search_results_keyboard(
    items: Sequence[ExpirationItem],
    *,
    session_id: str,
    page: int,
    total: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item in items:
        builder.button(
            text=f"{item.item_type.icon} {item.telegram_name[:36]}",
            callback_data=ExpItemCallback(item_id=item.id, action=ExpItemAction.DETAILS),
        )
    nav = []
    if page > 0:
        nav.append(("◀️ Previous", ExpPageCallback(session_id=session_id, page=page - 1)))
    if (page + 1) * page_size < total:
        nav.append(("Next ▶️", ExpPageCallback(session_id=session_id, page=page + 1)))
    for text, data in nav:
        builder.button(text=text, callback_data=data)
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    widths = [1] * len(items)
    if nav:
        widths.append(len(nav))
    widths.append(1)
    builder.adjust(*widths)
    return builder.as_markup()


def settings_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🌍 Reminder schedule", callback_data=ExpSettingsCallback(section="global"))
    builder.button(text="🕐 Notification time", callback_data=ExpSettingsCallback(section="time"))
    builder.button(
        text="📆 Expiring-soon window", callback_data=ExpSettingsCallback(section="window")
    )
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    builder.adjust(1)
    return builder.as_markup()


def reminder_message_keyboard(item_id: int) -> InlineKeyboardMarkup:
    """Per-record actions (used from record details / legacy single reminders)."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Renew",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.RENEW),
    )
    builder.button(
        text="📋 Details",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.DETAILS),
    )
    builder.button(
        text="⏰ Remind tomorrow",
        callback_data=ExpItemCallback(item_id=item_id, action=ExpItemAction.SNOOZE),
    )
    builder.adjust(1)
    return builder.as_markup()


def digest_message_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="⚠️ Expiring soon",
        callback_data=ExpMenuCallback(menu=ExpMenu.SOON),
    )
    builder.button(
        text="↩️ Expirations",
        callback_data=NavigationCallback(section=Section.EXPIRATIONS),
    )
    builder.adjust(1)
    return builder.as_markup()


def back_to_expirations_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ Back", callback_data=NavigationCallback(section=Section.EXPIRATIONS))
    return builder.as_markup()
