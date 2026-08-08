"""Main menu keyboard.

Top-level sections: Virtual Machines (optional) and Expirations.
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

    When the VM feature is disabled, only Expirations is shown. Production with
    ``HERMES_VM_FEATURE_ENABLED=true`` keeps both entries.
    """
    if vm_feature_enabled is None:
        enabled = True if settings is None else settings.vm_feature_enabled
    else:
        enabled = vm_feature_enabled

    builder = InlineKeyboardBuilder()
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
