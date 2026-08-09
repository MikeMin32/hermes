"""Inline keyboard builders."""

from bot.keyboards.main import main_menu_keyboard
from bot.keyboards.server_status import server_status_keyboard
from bot.keyboards.virtual_machines import (
    vm_confirm_keyboard,
    vm_details_keyboard,
    vm_list_keyboard,
    vm_list_navigation_keyboard,
    vm_navigation_keyboard,
)

__all__ = [
    "main_menu_keyboard",
    "server_status_keyboard",
    "vm_confirm_keyboard",
    "vm_details_keyboard",
    "vm_list_keyboard",
    "vm_list_navigation_keyboard",
    "vm_navigation_keyboard",
]
