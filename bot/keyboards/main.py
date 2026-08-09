"""Main menu keyboard.

Top-level sections: Server Status, Virtual Machines (optional), and Expirations.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks.common import NavigationCallback, Section
from config.settings import Settings


def main_menu_keyboard(
    settings: Settings | None = None,
    *,
    vm_feature_enabled: bool | None = None,
) -> InlineKeyboardMarkup:
    """Build the top-level menu.

    Server Status is always shown. When the VM feature is disabled, Virtual
    Machines is omitted. Production with ``HERMES_VM_FEATURE_ENABLED=true``
    keeps all three entries.
    """
    if vm_feature_enabled is None:
        enabled = True if settings is None else settings.vm_feature_enabled
    else:
        enabled = vm_feature_enabled

    builder = InlineKeyboardBuilder()
    builder.button(
        text="📊 Server Status",
        callback_data=NavigationCallback(section=Section.SERVER_STATUS),
    )
    if enabled:
        builder.button(
            text="🖥 Virtual Machines",
            callback_data=NavigationCallback(section=Section.VIRTUAL_MACHINES),
        )
    builder.button(
        text="⏳ Expirations",
        callback_data=NavigationCallback(section=Section.EXPIRATIONS),
    )
    builder.adjust(1)
    return builder.as_markup()
