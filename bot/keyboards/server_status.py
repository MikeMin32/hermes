"""Keyboards for the Server Status section."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.server_status import ServerStatusCallback


def server_status_keyboard() -> InlineKeyboardMarkup:
    """Refresh edits the current message; Back returns to the main menu."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="🔄 Refresh",
            callback_data=ServerStatusCallback(refresh=True).pack(),
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="⬅️ Back",
            callback_data=NavigationCallback(section=Section.MAIN).pack(),
        )
    )
    return builder.as_markup()
