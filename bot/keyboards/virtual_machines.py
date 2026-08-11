"""Keyboards for the Virtual Machines section."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.virtual_machines import (
    VmAction,
    VmConfirmCallback,
    VmDetailsCallback,
    VmListCallback,
    VmRequestCallback,
)
from models.virtual_machine import VirtualMachine
from utils.formatters import format_vm_status_line, vm_status_symbol

_BACK_TO_MENU = InlineKeyboardButton(
    text="◀️ Back", callback_data=NavigationCallback(section=Section.MAIN).pack()
)


def _refresh_list_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text="🔄 Refresh", callback_data=VmListCallback(refresh=True).pack()
    )


def _back_to_list_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="◀️ Back", callback_data=VmListCallback().pack())


def vm_list_keyboard(machines: Sequence[VirtualMachine]) -> InlineKeyboardMarkup:
    """One button per VM, followed by Refresh and Back."""
    builder = InlineKeyboardBuilder()
    for vm in machines:
        builder.button(
            text=f"{vm_status_symbol(vm.status)} {format_vm_status_line(vm.vmid, vm.status)}",
            callback_data=VmDetailsCallback(vmid=vm.vmid),
        )
    builder.adjust(1)
    builder.row(_refresh_list_button())
    builder.row(_BACK_TO_MENU)
    return builder.as_markup()


def vm_list_navigation_keyboard() -> InlineKeyboardMarkup:
    """Refresh/Back only, used when the VM list itself failed to load."""
    builder = InlineKeyboardBuilder()
    builder.row(_refresh_list_button())
    builder.row(_BACK_TO_MENU)
    return builder.as_markup()


def vm_details_keyboard(vm: VirtualMachine) -> InlineKeyboardMarkup:
    """State-dependent controls for a single VM.

    Every state-changing button only *requests* an action; confirmation uses an
    opaque pending-action ID created server-side.
    """
    builder = InlineKeyboardBuilder()
    if vm.is_running:
        builder.row(
            InlineKeyboardButton(
                text="⏹ Shutdown",
                callback_data=VmRequestCallback(vmid=vm.vmid, action=VmAction.SHUTDOWN).pack(),
            ),
            InlineKeyboardButton(
                text="🔄 Reboot",
                callback_data=VmRequestCallback(vmid=vm.vmid, action=VmAction.REBOOT).pack(),
            ),
        )
    elif vm.is_stopped:
        builder.row(
            InlineKeyboardButton(
                text="▶️ Start",
                callback_data=VmRequestCallback(vmid=vm.vmid, action=VmAction.START).pack(),
            )
        )

    builder.row(
        InlineKeyboardButton(
            text="🔄 Refresh",
            callback_data=VmDetailsCallback(vmid=vm.vmid, refresh=True).pack(),
        )
    )
    builder.row(_back_to_list_button())
    return builder.as_markup()


def vm_confirm_keyboard(action_id: str, vmid: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="✅ Confirm",
            callback_data=VmConfirmCallback(action_id=action_id).pack(),
        )
    )
    builder.row(
        InlineKeyboardButton(text="❌ Cancel", callback_data=VmDetailsCallback(vmid=vmid).pack())
    )
    return builder.as_markup()


def vm_navigation_keyboard(vmid: int) -> InlineKeyboardMarkup:
    """Refresh/Back only, used while an action runs or after a failure."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="🔄 Refresh",
            callback_data=VmDetailsCallback(vmid=vmid, refresh=True).pack(),
        )
    )
    builder.row(_back_to_list_button())
    return builder.as_markup()
