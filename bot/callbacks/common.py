"""Callback data shared by more than one section."""

from __future__ import annotations

from enum import StrEnum

from aiogram.filters.callback_data import CallbackData


class Section(StrEnum):
    MAIN = "main"
    SERVER_STATUS = "status"
    VIRTUAL_MACHINES = "vm"
    EXPIRATIONS = "exp"


class NavigationCallback(CallbackData, prefix="nav"):
    """Navigate to a top level section."""

    section: Section
