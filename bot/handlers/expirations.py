"""Expiration Registry Telegram handlers.

Handlers stay thin: authorize via middleware, validate callbacks, delegate to
services, and render. Free-text steps use FSM; confirmations use opaque pending
actions stored server-side.
"""

from __future__ import annotations

import logging
from datetime import date
from uuid import uuid4

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import errors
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
    ExpReminderPickCallback,
    ExpRenewalPickCallback,
    ExpRenewCallback,
    ExpRenewMode,
    ExpSettingsCallback,
    ExpSkipCallback,
    ExpSoonCallback,
    ExpTypeCallback,
)
from bot.keyboards.expirations import (
    add_type_keyboard,
    back_to_expirations_keyboard,
    confirm_keyboard,
    create_confirm_keyboard,
    edit_fields_keyboard,
    expirations_menu_keyboard,
    record_details_keyboard,
    reminder_pick_keyboard,
    renew_options_keyboard,
    renewal_pick_keyboard,
    search_results_keyboard,
    settings_keyboard,
    skip_notes_keyboard,
    soon_filter_keyboard,
    soon_list_keyboard,
    type_list_keyboard,
    types_menu_keyboard,
)
from bot.states.expirations import ExpirationStates
from bot.ui import acknowledge, edit_callback_message, safe_send
from bot.views.expirations import (
    render_add_prompt_date,
    render_add_prompt_name,
    render_add_prompt_notes,
    render_archive_confirm,
    render_create_preview,
    render_expirations_menu,
    render_expiring_soon_list,
    render_expiring_soon_menu,
    render_global_defaults,
    render_record_details,
    render_reminder_settings,
    render_renew_confirm,
    render_search_prompt,
    render_search_results,
    render_type_list,
    render_types_menu,
)
from models.expiration import ItemType, ReminderMode, RenewalUnit, safe_proxy_name
from services.container import ServiceContainer
from services.expiration_pending import ExpPendingKind, ExpPendingOutcome
from services.expiration_service import ExpirationErrorCategory, ExpirationServiceFault
from utils.logging import log_action

logger = logging.getLogger(__name__)

_PROXY_NAME = (
    "Send a short proxy label to share with VM Control. Use up to 48 letters, numbers, "
    "spaces, underscores, hyphens or parentheses. Do not send an IP address or credentials."
)
_PROXY_FAILED = (
    "VM Control did not confirm the change. Check the proxy list before trying again."
)

_RENEWAL_CODES: dict[str, tuple[int | None, RenewalUnit]] = {
    "none": (None, RenewalUnit.NONE),
    "7d": (7, RenewalUnit.DAYS),
    "30d": (30, RenewalUnit.DAYS),
    "1m": (1, RenewalUnit.MONTHS),
    "3m": (3, RenewalUnit.MONTHS),
    "6m": (6, RenewalUnit.MONTHS),
    "1y": (1, RenewalUnit.YEARS),
}


def _user_error(fault: ExpirationServiceFault) -> str:
    mapping = {
        "invalid_date": errors.INVALID_DATE,
        "invalid_value": errors.INVALID_VALUE,
        "notes_too_long": errors.INVALID_VALUE,
        "sensitive": errors.INVALID_VALUE,
        "not_found": errors.RECORD_UNAVAILABLE,
        "sync_failed": errors.SYNC_FAILED,
        "invalid_proxy_name": _PROXY_NAME,
        "proxy_save_failed": _PROXY_FAILED,
    }
    if fault.category == ExpirationErrorCategory.NOT_FOUND:
        return errors.RECORD_UNAVAILABLE
    if fault.category == ExpirationErrorCategory.SENSITIVE:
        return errors.INVALID_VALUE
    return mapping.get(fault.message_key, errors.UNABLE_SAVE_RECORD)


async def open_expirations(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await acknowledge(callback)
    await edit_callback_message(callback, render_expirations_menu(), expirations_menu_keyboard())


async def open_menu_section(
    callback: CallbackQuery,
    callback_data: ExpMenuCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    await acknowledge(callback)
    menu = callback_data.menu
    if menu == ExpMenu.SOON:
        await state.clear()
        await edit_callback_message(callback, render_expiring_soon_menu(), soon_filter_keyboard())
        return
    if menu == ExpMenu.BY_TYPE:
        await state.clear()
        try:
            counts = await services.expiration.type_counts()
        except ExpirationServiceFault:
            await edit_callback_message(
                callback, errors.UNABLE_LOAD_RECORDS, back_to_expirations_keyboard()
            )
            return
        await edit_callback_message(
            callback, render_types_menu(counts), types_menu_keyboard(counts)
        )
        return
    if menu == ExpMenu.ADD:
        await state.clear()
        await edit_callback_message(
            callback,
            "➕ <b>Add record</b>\n\nChoose a type.",
            add_type_keyboard(),
        )
        return
    if menu == ExpMenu.SEARCH:
        await state.set_state(ExpirationStates.search_query)
        await edit_callback_message(
            callback, render_search_prompt(), back_to_expirations_keyboard()
        )
        return
    if menu == ExpMenu.SETTINGS:
        await state.clear()
        time_s = await services.reminders.get_notification_time()
        await edit_callback_message(
            callback,
            render_reminder_settings(
                start_days=services.settings.reminder_start_days_before,
                time_s=time_s,
                tz=services.settings.timezone,
            ),
            settings_keyboard(),
        )


async def open_type_list(
    callback: CallbackQuery,
    callback_data: ExpTypeCallback,
    services: ServiceContainer,
) -> None:
    await acknowledge(callback)
    try:
        items, total = await services.expiration.list_by_type(
            callback_data.item_type, page=callback_data.page
        )
    except ExpirationServiceFault:
        await edit_callback_message(
            callback, errors.UNABLE_LOAD_RECORDS, back_to_expirations_keyboard()
        )
        return
    await edit_callback_message(
        callback,
        render_type_list(callback_data.item_type, items, services.expiration),
        type_list_keyboard(
            callback_data.item_type,
            items,
            page=callback_data.page,
            total=total,
            page_size=services.settings.expiration_page_size,
        ),
    )


async def open_soon_list(
    callback: CallbackQuery,
    callback_data: ExpSoonCallback,
    services: ServiceContainer,
) -> None:
    await acknowledge(callback)
    item_type: ItemType | None = None
    if callback_data.type_code != "all":
        try:
            item_type = ItemType(callback_data.type_code)
        except ValueError:
            await acknowledge(callback, errors.INVALID_CALLBACK, alert=True)
            return
    try:
        items, total = await services.expiration.list_expiring_soon(
            item_type=item_type, page=callback_data.page
        )
    except ExpirationServiceFault:
        await edit_callback_message(
            callback, errors.UNABLE_LOAD_RECORDS, back_to_expirations_keyboard()
        )
        return
    await edit_callback_message(
        callback,
        render_expiring_soon_list(items, services.expiration, type_filter=item_type),
        soon_list_keyboard(
            items,
            type_code=callback_data.type_code,
            page=callback_data.page,
            total=total,
            page_size=services.settings.expiration_page_size,
        ),
    )


async def _show_details(callback: CallbackQuery, services: ServiceContainer, item_id: int) -> None:
    try:
        item = await services.expiration.get(item_id)
    except ExpirationServiceFault as fault:
        await edit_callback_message(callback, _user_error(fault), back_to_expirations_keyboard())
        return
    await edit_callback_message(
        callback,
        render_record_details(item, services.expiration),
        record_details_keyboard(item),
    )


async def handle_item_action(
    callback: CallbackQuery,
    callback_data: ExpItemCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    user = callback.from_user
    if user is None:
        await acknowledge(callback, errors.ACTION_DENIED, alert=True)
        return
    action = callback_data.action
    item_id = callback_data.item_id

    if action == ExpItemAction.DETAILS:
        await acknowledge(callback)
        await _show_details(callback, services, item_id)
        return

    if action == ExpItemAction.EDIT_NAME:
        await acknowledge(callback)
        await state.set_state(ExpirationStates.edit_name)
        await state.update_data(edit_item_id=item_id)
        await edit_callback_message(
            callback,
            "Send the new display name.\n\n"
            "<i>Do not enter passwords, tokens, credentials, IP addresses, or private keys.</i>",
            back_to_item_cancel(item_id),
        )
        return

    if action == ExpItemAction.EDIT_DATE:
        await acknowledge(callback)
        await state.set_state(ExpirationStates.edit_date)
        await state.update_data(edit_item_id=item_id)
        await edit_callback_message(
            callback,
            render_add_prompt_date(),
            back_to_item_cancel(item_id),
        )
        return

    if action == ExpItemAction.EDIT_NOTES:
        await acknowledge(callback)
        await state.set_state(ExpirationStates.edit_notes)
        await state.update_data(edit_item_id=item_id)
        await edit_callback_message(
            callback,
            render_add_prompt_notes(),
            skip_notes_keyboard(),
        )
        return

    if action == ExpItemAction.EDIT_RENEWAL:
        await acknowledge(callback)
        await state.update_data(edit_item_id=item_id, edit_renewal=True)
        await edit_callback_message(callback, "Choose a renewal period.", renewal_pick_keyboard())
        return

    if action == ExpItemAction.EDIT_REMINDERS or action == ExpItemAction.REMINDERS:
        await acknowledge(callback)
        await state.update_data(edit_item_id=item_id, edit_reminders=True)
        await edit_callback_message(callback, "Choose reminder mode.", reminder_pick_keyboard())
        return

    if action == ExpItemAction.RENEW:
        await acknowledge(callback)
        await edit_callback_message(
            callback, "Choose how to renew.", renew_options_keyboard(item_id)
        )
        return

    if action == ExpItemAction.PAUSE:
        await acknowledge(callback)
        try:
            item = await services.expiration.pause(user_id=user.id, item_id=item_id)
        except ExpirationServiceFault as fault:
            await acknowledge(callback, _user_error(fault), alert=True)
            return
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return

    if action == ExpItemAction.RESUME:
        await acknowledge(callback)
        try:
            item = await services.expiration.resume(user_id=user.id, item_id=item_id)
        except ExpirationServiceFault as fault:
            await acknowledge(callback, _user_error(fault), alert=True)
            return
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return

    if action == ExpItemAction.ARCHIVE:
        await acknowledge(callback)
        if not services.rate_limiter.allow(user.id):
            await acknowledge(callback, errors.RATE_LIMITED, alert=True)
            return
        try:
            item = await services.expiration.get(item_id)
        except ExpirationServiceFault as fault:
            await acknowledge(callback, _user_error(fault), alert=True)
            return
        pending = services.expiration_pending.create(
            user_id=user.id,
            kind=ExpPendingKind.ARCHIVE,
            payload={"item_id": item_id},
        )
        await edit_callback_message(
            callback,
            render_archive_confirm(item),
            confirm_keyboard(pending.action_id, cancel_target="item", item_id=item_id),
        )
        return

    if action == ExpItemAction.SNOOZE:
        created = await services.reminders.snooze_tomorrow(user_id=user.id, item_id=item_id)
        await acknowledge(
            callback,
            "Reminder set for tomorrow." if created else errors.ACTION_DENIED,
            alert=True,
        )
        return


def back_to_item_cancel(item_id: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(
        text="❌ Cancel",
        callback_data=ExpCancelCallback(target="item", item_id=item_id),
    )
    return builder.as_markup()


async def handle_renew_mode(
    callback: CallbackQuery,
    callback_data: ExpRenewCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    user = callback.from_user
    if user is None:
        await acknowledge(callback, errors.ACTION_DENIED, alert=True)
        return
    await acknowledge(callback)
    if callback_data.mode == ExpRenewMode.CUSTOM:
        await state.set_state(ExpirationStates.renew_custom_date)
        await state.update_data(renew_item_id=callback_data.item_id)
        await edit_callback_message(
            callback, render_add_prompt_date(), back_to_item_cancel(callback_data.item_id)
        )
        return
    mode_map = {
        ExpRenewMode.SAVED: "saved",
        ExpRenewMode.PLUS_7: "plus_7",
        ExpRenewMode.PLUS_30: "plus_30",
        ExpRenewMode.PLUS_1M: "plus_1m",
        ExpRenewMode.PLUS_3M: "plus_3m",
        ExpRenewMode.PLUS_1Y: "plus_1y",
        ExpRenewMode.CUSTOM: "custom",
    }
    try:
        item = await services.expiration.get(callback_data.item_id)
        new_date = services.expiration.compute_renewal_date(item, mode=mode_map[callback_data.mode])
    except ExpirationServiceFault as fault:
        await edit_callback_message(
            callback, _user_error(fault), back_to_item_cancel(callback_data.item_id)
        )
        return
    if not services.rate_limiter.allow(user.id):
        await acknowledge(callback, errors.RATE_LIMITED, alert=True)
        return
    pending = services.expiration_pending.create(
        user_id=user.id,
        kind=ExpPendingKind.RENEW,
        payload={"item_id": item.id, "new_date": new_date.isoformat()},
    )
    await edit_callback_message(
        callback,
        render_renew_confirm(item, new_date),
        confirm_keyboard(pending.action_id, cancel_target="item", item_id=item.id),
    )


async def handle_confirm(
    callback: CallbackQuery,
    callback_data: ExpConfirmCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    user = callback.from_user
    if user is None:
        await acknowledge(callback, errors.ACTION_DENIED, alert=True)
        return
    outcome, action = services.expiration_pending.consume(
        action_id=callback_data.action_id, user_id=user.id
    )
    if outcome in {ExpPendingOutcome.NOT_FOUND, ExpPendingOutcome.WRONG_USER}:
        await acknowledge(callback, errors.ACTION_DENIED, alert=True)
        return
    if outcome == ExpPendingOutcome.EXPIRED:
        await acknowledge(callback, errors.ACTION_EXPIRED, alert=True)
        return
    if outcome == ExpPendingOutcome.ALREADY_USED:
        await acknowledge(callback, errors.ACTION_ALREADY_USED, alert=True)
        return
    assert action is not None
    await acknowledge(callback)

    if action.kind == ExpPendingKind.CREATE:
        payload = action.payload
        if payload.get("draft_id"):
            try:
                item = await services.proxy_sync.create_draft(
                    payload["draft_id"], payload["display_name"],
                    date.fromisoformat(payload["expiration_date"]), user.id,
                )
            except Exception:
                retry = services.expiration_pending.create(
                    user_id=user.id,
                    kind=ExpPendingKind.CREATE,
                    payload=payload,
                )
                await edit_callback_message(
                    callback,
                    _PROXY_FAILED,
                    create_confirm_keyboard(retry.action_id),
                )
                return
            await state.clear()
            await edit_callback_message(
                callback,
                "Draft saved. Complete it in VM Control → Proxies.\n\n"
                + render_record_details(item, services.expiration),
                record_details_keyboard(item),
            )
            return
        if payload.get("subscription_id"):
            try:
                item = await services.subscription_sync.create(
                    payload["subscription_id"],
                    ItemType(payload["item_type"]),
                    payload["display_name"],
                    date.fromisoformat(payload["expiration_date"]),
                    user.id,
                )
            except Exception:
                retry = services.expiration_pending.create(
                    user_id=user.id, kind=ExpPendingKind.CREATE, payload=payload
                )
                await edit_callback_message(
                    callback, errors.SYNC_FAILED, create_confirm_keyboard(retry.action_id)
                )
                return
            await state.clear()
            await edit_callback_message(
                callback,
                render_record_details(item, services.expiration),
                record_details_keyboard(item),
            )
            return
        if payload.get("item_type") == ItemType.PROXY.value and services.proxy_sync.configured:
            await edit_callback_message(
                callback, errors.ACTION_EXPIRED, expirations_menu_keyboard()
            )
            return
        try:
            item = await services.expiration.create_record(
                user_id=user.id,
                item_type=ItemType(payload["item_type"]),
                display_name=payload["display_name"],
                expiration_date=date.fromisoformat(payload["expiration_date"]),
                renewal_period_value=payload.get("renewal_period_value"),
                renewal_period_unit=RenewalUnit(payload["renewal_period_unit"]),
                reminder_mode=ReminderMode(payload["reminder_mode"]),
                notes=payload.get("notes"),
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await state.clear()
        log_action(
            user_id=user.id,
            username=user.username,
            action="record_created",
            result="success",
            request_id=str(item.id),
        )
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return

    if action.kind == ExpPendingKind.RENEW:
        try:
            item = await services.expiration.renew(
                user_id=user.id,
                item_id=int(action.payload["item_id"]),
                new_expiration=date.fromisoformat(action.payload["new_date"]),
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return

    if action.kind == ExpPendingKind.ARCHIVE:
        try:
            await services.expiration.archive(
                user_id=user.id, item_id=int(action.payload["item_id"])
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await edit_callback_message(
            callback,
            "Record archived.",
            expirations_menu_keyboard(),
        )
        return


async def handle_cancel(
    callback: CallbackQuery,
    callback_data: ExpCancelCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    await acknowledge(callback)
    await state.clear()
    target = callback_data.target
    if target == "item" and callback_data.item_id:
        await _show_details(callback, services, callback_data.item_id)
        return
    if target == "add":
        await edit_callback_message(
            callback, "➕ <b>Add record</b>\n\nChoose a type.", add_type_keyboard()
        )
        return
    if target == "settings":
        time_s = await services.reminders.get_notification_time()
        await edit_callback_message(
            callback,
            render_reminder_settings(
                start_days=services.settings.reminder_start_days_before,
                time_s=time_s,
                tz=services.settings.timezone,
            ),
            settings_keyboard(),
        )
        return
    await edit_callback_message(callback, render_expirations_menu(), expirations_menu_keyboard())


async def start_add_type(
    callback: CallbackQuery,
    callback_data: ExpAddTypeCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    await acknowledge(callback)
    await state.clear()
    await state.set_state(ExpirationStates.add_name)
    await state.update_data(item_type=callback_data.item_type.value)
    shared = callback_data.item_type is ItemType.PROXY and services.proxy_sync.configured
    await edit_callback_message(
        callback, _PROXY_NAME if shared else render_add_prompt_name(),
        back_to_expirations_keyboard(),
    )


async def add_name_message(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    try:
        name = services.expiration.validate_display_name(message.text or "")
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_expirations_keyboard())
        return
    data = await state.get_data()
    if (
        services.proxy_sync.configured and data.get("item_type") == ItemType.PROXY.value
        and not safe_proxy_name(name)
    ):
        await safe_send(message, _PROXY_NAME, back_to_expirations_keyboard())
        return
    await state.update_data(display_name=name)
    await state.set_state(ExpirationStates.add_date)
    await safe_send(message, render_add_prompt_date(), back_to_expirations_keyboard())


async def add_date_message(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    try:
        parsed = services.expiration.parse_date(message.text or "")
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_expirations_keyboard())
        return
    await state.update_data(expiration_date=parsed.isoformat())
    await state.set_state(None)
    data = await state.get_data()
    if services.proxy_sync.configured and data.get("item_type") == ItemType.PROXY.value:
        name = data.get("display_name")
        if message.from_user is None or not safe_proxy_name(name):
            await state.clear()
            return
        pending = services.expiration_pending.create(
            user_id=message.from_user.id, kind=ExpPendingKind.CREATE,
            payload={"draft_id": str(uuid4()), "display_name": name,
                     "expiration_date": parsed.isoformat(), "item_type": ItemType.PROXY.value},
        )
        await safe_send(
            message,
            f"Create a draft in VM Control?\n\n{name} · {parsed.isoformat()}\n"
            "Add connection details privately in VM Control. Global reminders will apply.",
            create_confirm_keyboard(pending.action_id),
        )
        return
    data = await state.get_data()
    if services.subscription_sync.configured and data.get("item_type") != ItemType.PROXY.value:
        name = data.get("display_name")
        item_type = data.get("item_type")
        if message.from_user is None or not isinstance(name, str) or not isinstance(item_type, str):
            await state.clear()
            return
        subscription_id = await services.expiration_repo.reserve_subscription_id(
            user_id=message.from_user.id,
            item_type=item_type,
            display_name=name,
            expiration_date=parsed.isoformat(),
        )
        pending = services.expiration_pending.create(
            user_id=message.from_user.id,
            kind=ExpPendingKind.CREATE,
            payload={
                "subscription_id": subscription_id,
                "display_name": name,
                "expiration_date": parsed.isoformat(),
                "item_type": item_type,
            },
        )
        await safe_send(
            message,
            f"Create this subscription in VM Control?\n\n{name} · {parsed.isoformat()}\n"
            "It stays pending until VM Control accepts it.",
            create_confirm_keyboard(pending.action_id),
        )
        return
    await safe_send(message, "Choose a renewal period.", renewal_pick_keyboard())


async def pick_renewal(
    callback: CallbackQuery,
    callback_data: ExpRenewalPickCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    await acknowledge(callback)
    data = await state.get_data()
    if callback_data.code == "custom":
        await state.set_state(ExpirationStates.add_renewal_custom)
        await edit_callback_message(
            callback,
            "Send custom renewal as days (e.g. <code>45</code>) or months (e.g. <code>2m</code>).",
            back_to_expirations_keyboard(),
        )
        return
    if callback_data.code not in _RENEWAL_CODES:
        await acknowledge(callback, errors.INVALID_VALUE, alert=True)
        return
    value, unit = _RENEWAL_CODES[callback_data.code]
    if data.get("edit_renewal") and data.get("edit_item_id"):
        user = callback.from_user
        if user is None:
            return
        try:
            item = await services.expiration.update_field(
                user_id=user.id,
                item_id=int(data["edit_item_id"]),
                field="renewal",
                value=(value, unit),
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await state.clear()
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return
    await state.update_data(
        renewal_period_value=value,
        renewal_period_unit=unit.value,
    )
    await edit_callback_message(callback, "Choose reminder schedule.", reminder_pick_keyboard())


async def add_renewal_custom_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    text = (message.text or "").strip().lower()
    try:
        if text.endswith("m"):
            value = int(text[:-1])
            unit = RenewalUnit.MONTHS
        elif text.endswith("y"):
            value = int(text[:-1])
            unit = RenewalUnit.YEARS
        else:
            value = int(text)
            unit = RenewalUnit.DAYS
        services.expiration._validate_renewal(value, unit)
    except Exception:
        await safe_send(message, errors.INVALID_VALUE, back_to_expirations_keyboard())
        return
    await state.update_data(renewal_period_value=value, renewal_period_unit=unit.value)
    await state.set_state(None)
    await safe_send(message, "Choose reminder schedule.", reminder_pick_keyboard())


async def pick_reminder(
    callback: CallbackQuery,
    callback_data: ExpReminderPickCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    await acknowledge(callback)
    data = await state.get_data()
    mode = ReminderMode(callback_data.choice.value)
    # CUSTOM is treated as enabled (legacy enum retained for old rows).
    if mode == ReminderMode.CUSTOM:
        mode = ReminderMode.GLOBAL
    if data.get("edit_reminders") and data.get("edit_item_id"):
        user = callback.from_user
        if user is None:
            return
        try:
            item = await services.expiration.update_field(
                user_id=user.id,
                item_id=int(data["edit_item_id"]),
                field="reminder_mode",
                value=mode,
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await state.clear()
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return
    await state.update_data(reminder_mode=mode.value)
    await state.set_state(ExpirationStates.add_notes)
    await edit_callback_message(callback, render_add_prompt_notes(), skip_notes_keyboard())


async def skip_notes(
    callback: CallbackQuery,
    callback_data: ExpSkipCallback,
    state: FSMContext,
    services: ServiceContainer,
) -> None:
    if callback_data.what != "notes":
        await acknowledge(callback, errors.INVALID_CALLBACK, alert=True)
        return
    await acknowledge(callback)
    data = await state.get_data()
    if data.get("edit_item_id") and await state.get_state() == ExpirationStates.edit_notes.state:
        user = callback.from_user
        if user is None:
            return
        try:
            item = await services.expiration.update_field(
                user_id=user.id,
                item_id=int(data["edit_item_id"]),
                field="notes",
                value=None,
            )
        except ExpirationServiceFault as fault:
            await edit_callback_message(
                callback, _user_error(fault), back_to_expirations_keyboard()
            )
            return
        await state.clear()
        await edit_callback_message(
            callback,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return
    await state.update_data(notes=None)
    await _preview_create(callback, state, services)


async def add_notes_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    try:
        notes = services.expiration.validate_notes(message.text or "")
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_expirations_keyboard())
        return
    data = await state.get_data()
    if data.get("edit_item_id") and await state.get_state() == ExpirationStates.edit_notes:
        user = message.from_user
        if user is None:
            return
        try:
            item = await services.expiration.update_field(
                user_id=user.id,
                item_id=int(data["edit_item_id"]),
                field="notes",
                value=notes,
            )
        except ExpirationServiceFault as fault:
            await safe_send(message, _user_error(fault), back_to_expirations_keyboard())
            return
        await state.clear()
        await safe_send(
            message,
            render_record_details(item, services.expiration),
            record_details_keyboard(item),
        )
        return
    await state.update_data(notes=notes)
    # Preview via a new message (no callback here).
    user = message.from_user
    if user is None:
        return
    await _preview_create_message(message, state, services, user.id)


async def _preview_create(
    callback: CallbackQuery, state: FSMContext, services: ServiceContainer
) -> None:
    user = callback.from_user
    if user is None:
        return
    data = await state.get_data()
    try:
        item_type = ItemType(data["item_type"])
        name = data["display_name"]
        expires = date.fromisoformat(data["expiration_date"])
        unit = RenewalUnit(data.get("renewal_period_unit", "none"))
        value = data.get("renewal_period_value")
        mode = ReminderMode(data.get("reminder_mode", "global"))
        notes = data.get("notes")
    except Exception:
        await edit_callback_message(
            callback, errors.UNABLE_SAVE_RECORD, back_to_expirations_keyboard()
        )
        return
    renewal_label = _renewal_label(value, unit)
    reminder_label = _reminder_label(mode)
    if not services.rate_limiter.allow(user.id):
        await acknowledge(callback, errors.RATE_LIMITED, alert=True)
        return
    pending = services.expiration_pending.create(
        user_id=user.id,
        kind=ExpPendingKind.CREATE,
        payload={
            "item_type": item_type.value,
            "display_name": name,
            "expiration_date": expires.isoformat(),
            "renewal_period_value": value,
            "renewal_period_unit": unit.value,
            "reminder_mode": mode.value,
            "notes": notes,
        },
    )
    await state.clear()
    await edit_callback_message(
        callback,
        render_create_preview(
            item_type=item_type,
            name=name,
            expires=expires,
            renewal=renewal_label,
            reminders=reminder_label,
            notes=notes,
        ),
        create_confirm_keyboard(pending.action_id),
    )


async def _preview_create_message(
    message: Message, state: FSMContext, services: ServiceContainer, user_id: int
) -> None:
    data = await state.get_data()
    try:
        item_type = ItemType(data["item_type"])
        name = data["display_name"]
        expires = date.fromisoformat(data["expiration_date"])
        unit = RenewalUnit(data.get("renewal_period_unit", "none"))
        value = data.get("renewal_period_value")
        mode = ReminderMode(data.get("reminder_mode", "global"))
        notes = data.get("notes")
    except Exception:
        await safe_send(message, errors.UNABLE_SAVE_RECORD, back_to_expirations_keyboard())
        return
    if not services.rate_limiter.allow(user_id):
        await safe_send(message, errors.RATE_LIMITED, back_to_expirations_keyboard())
        return
    pending = services.expiration_pending.create(
        user_id=user_id,
        kind=ExpPendingKind.CREATE,
        payload={
            "item_type": item_type.value,
            "display_name": name,
            "expiration_date": expires.isoformat(),
            "renewal_period_value": value,
            "renewal_period_unit": unit.value,
            "reminder_mode": mode.value,
            "notes": notes,
        },
    )
    await state.clear()
    await safe_send(
        message,
        render_create_preview(
            item_type=item_type,
            name=name,
            expires=expires,
            renewal=_renewal_label(value, unit),
            reminders=_reminder_label(mode),
            notes=notes,
        ),
        create_confirm_keyboard(pending.action_id),
    )


def _reminder_label(mode: ReminderMode) -> str:
    if mode == ReminderMode.NONE:
        return "Disabled"
    return "Enabled (daily digest)"


def _renewal_label(value: int | None, unit: RenewalUnit) -> str:
    if unit == RenewalUnit.NONE or not value:
        return "No automatic period"
    if unit == RenewalUnit.DAYS:
        return f"{value} days"
    if unit == RenewalUnit.MONTHS:
        return f"{value} month" if value == 1 else f"{value} months"
    if unit == RenewalUnit.YEARS:
        return f"{value} year" if value == 1 else f"{value} years"
    return "—"


async def edit_name_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    data = await state.get_data()
    item_id = int(data.get("edit_item_id", 0))
    user = message.from_user
    if not item_id or user is None:
        await state.clear()
        return
    try:
        item = await services.expiration.update_field(
            user_id=user.id, item_id=item_id, field="display_name", value=message.text or ""
        )
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_item_cancel(item_id))
        return
    await state.clear()
    await safe_send(
        message,
        render_record_details(item, services.expiration),
        record_details_keyboard(item),
    )


async def edit_date_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    data = await state.get_data()
    item_id = int(data.get("edit_item_id", 0))
    user = message.from_user
    if not item_id or user is None:
        await state.clear()
        return
    try:
        parsed = services.expiration.parse_date(message.text or "")
        item = await services.expiration.update_field(
            user_id=user.id, item_id=item_id, field="expiration_date", value=parsed
        )
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_item_cancel(item_id))
        return
    await state.clear()
    await safe_send(
        message,
        render_record_details(item, services.expiration),
        record_details_keyboard(item),
    )


async def renew_custom_date_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    data = await state.get_data()
    item_id = int(data.get("renew_item_id", 0))
    user = message.from_user
    if not item_id or user is None:
        await state.clear()
        return
    try:
        parsed = services.expiration.parse_date(message.text or "")
        item = await services.expiration.get(item_id)
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_item_cancel(item_id))
        return
    if not services.rate_limiter.allow(user.id):
        await safe_send(message, errors.RATE_LIMITED, back_to_item_cancel(item_id))
        return
    pending = services.expiration_pending.create(
        user_id=user.id,
        kind=ExpPendingKind.RENEW,
        payload={"item_id": item_id, "new_date": parsed.isoformat()},
    )
    await state.clear()
    await safe_send(
        message,
        render_renew_confirm(item, parsed),
        confirm_keyboard(pending.action_id, cancel_target="item", item_id=item_id),
    )


async def search_message(message: Message, state: FSMContext, services: ServiceContainer) -> None:
    user = message.from_user
    if user is None:
        return
    try:
        items, total = await services.expiration.search(message.text or "", page=0)
    except ExpirationServiceFault as fault:
        await safe_send(message, _user_error(fault), back_to_expirations_keyboard())
        return
    session_id = services.nav_sessions.create(
        user_id=user.id, data={"query": (message.text or "").strip()}
    )
    await state.clear()
    await safe_send(
        message,
        render_search_results(items, services.expiration),
        search_results_keyboard(
            items,
            session_id=session_id,
            page=0,
            total=total,
            page_size=services.settings.expiration_page_size,
        ),
    )


async def search_page(
    callback: CallbackQuery,
    callback_data: ExpPageCallback,
    services: ServiceContainer,
) -> None:
    user = callback.from_user
    if user is None:
        await acknowledge(callback, errors.ACTION_DENIED, alert=True)
        return
    session = services.nav_sessions.get(callback_data.session_id, user_id=user.id)
    if session is None or "query" not in session:
        await acknowledge(callback, errors.ACTION_EXPIRED, alert=True)
        return
    await acknowledge(callback)
    try:
        items, total = await services.expiration.search(
            str(session["query"]), page=callback_data.page
        )
    except ExpirationServiceFault:
        await edit_callback_message(
            callback, errors.UNABLE_LOAD_RECORDS, back_to_expirations_keyboard()
        )
        return
    await edit_callback_message(
        callback,
        render_search_results(items, services.expiration),
        search_results_keyboard(
            items,
            session_id=callback_data.session_id,
            page=callback_data.page,
            total=total,
            page_size=services.settings.expiration_page_size,
        ),
    )


async def open_settings(
    callback: CallbackQuery,
    callback_data: ExpSettingsCallback,
    services: ServiceContainer,
    state: FSMContext,
) -> None:
    await acknowledge(callback)
    section = callback_data.section
    if section == "global":
        time_s = await services.reminders.get_notification_time()
        await edit_callback_message(
            callback,
            render_global_defaults(
                start_days=services.settings.reminder_start_days_before,
                tz=services.settings.timezone,
                time_s=time_s,
            ),
            settings_keyboard(),
        )
        return
    if section == "time":
        time_s = await services.reminders.get_notification_time()
        await state.set_state(ExpirationStates.edit_notification_time)
        await edit_callback_message(
            callback,
            f"Current notification time: <b>{time_s}</b> {services.settings.timezone}\n\n"
            "Send a new time as <code>HH:MM</code> (UTC).",
            back_to_expirations_keyboard(),
        )
        return
    if section == "window":
        days = await services.reminders.get_expiring_soon_days()
        await state.set_state(ExpirationStates.edit_soon_window)
        await edit_callback_message(
            callback,
            f"Current expiring-soon window: <b>{days}</b> days.\n\nSend a new value (1-365).",
            back_to_expirations_keyboard(),
        )
        return


async def edit_time_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    user = message.from_user
    if user is None:
        return
    try:
        value = await services.reminders.set_notification_time(
            user_id=user.id, value=message.text or ""
        )
    except Exception:
        await safe_send(message, errors.INVALID_VALUE, settings_keyboard())
        return
    await state.clear()
    await safe_send(
        message,
        f"Notification time set to {value} {services.settings.timezone}.",
        settings_keyboard(),
    )


async def edit_window_message(
    message: Message, state: FSMContext, services: ServiceContainer
) -> None:
    user = message.from_user
    if user is None:
        return
    try:
        days = int((message.text or "").strip())
        value = await services.reminders.set_expiring_soon_days(user_id=user.id, days=days)
    except Exception:
        await safe_send(message, errors.INVALID_VALUE, settings_keyboard())
        return
    await state.clear()
    await safe_send(
        message,
        f"Expiring-soon window set to {value} days.",
        settings_keyboard(),
    )


def build_router() -> Router:
    router = Router(name="expirations")

    router.callback_query.register(
        open_expirations, NavigationCallback.filter(F.section == Section.EXPIRATIONS)
    )
    router.callback_query.register(open_menu_section, ExpMenuCallback.filter())
    router.callback_query.register(open_type_list, ExpTypeCallback.filter())
    router.callback_query.register(open_soon_list, ExpSoonCallback.filter())
    router.callback_query.register(handle_item_action, ExpItemCallback.filter())
    router.callback_query.register(handle_renew_mode, ExpRenewCallback.filter())
    router.callback_query.register(handle_confirm, ExpConfirmCallback.filter())
    router.callback_query.register(handle_cancel, ExpCancelCallback.filter())
    router.callback_query.register(start_add_type, ExpAddTypeCallback.filter())
    router.callback_query.register(pick_renewal, ExpRenewalPickCallback.filter())
    router.callback_query.register(pick_reminder, ExpReminderPickCallback.filter())
    router.callback_query.register(skip_notes, ExpSkipCallback.filter())
    router.callback_query.register(search_page, ExpPageCallback.filter())
    router.callback_query.register(open_settings, ExpSettingsCallback.filter())

    router.message.register(add_name_message, ExpirationStates.add_name)
    router.message.register(add_date_message, ExpirationStates.add_date)
    router.message.register(add_renewal_custom_message, ExpirationStates.add_renewal_custom)
    router.message.register(add_notes_message, ExpirationStates.add_notes)
    router.message.register(search_message, ExpirationStates.search_query)
    router.message.register(edit_name_message, ExpirationStates.edit_name)
    router.message.register(edit_date_message, ExpirationStates.edit_date)
    router.message.register(add_notes_message, ExpirationStates.edit_notes)
    router.message.register(renew_custom_date_message, ExpirationStates.renew_custom_date)
    router.message.register(edit_time_message, ExpirationStates.edit_notification_time)
    router.message.register(edit_window_message, ExpirationStates.edit_soon_window)

    # Silence unused import warning for edit_fields_keyboard (kept for future edit menu).
    _ = edit_fields_keyboard

    return router
