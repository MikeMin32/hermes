"""Message text rendering for Hermes Relay sections."""

from bot.views.server_status import render_server_status
from bot.views.vm import (
    MAIN_MENU_TEXT,
    render_main_menu,
    render_vm_action_progress,
    render_vm_action_result,
    render_vm_confirmation,
    render_vm_details,
    render_vm_list,
)

__all__ = [
    "MAIN_MENU_TEXT",
    "render_main_menu",
    "render_server_status",
    "render_vm_action_progress",
    "render_vm_action_result",
    "render_vm_confirmation",
    "render_vm_details",
    "render_vm_list",
]
