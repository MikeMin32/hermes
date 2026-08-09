"""Callback data for the Server Status section."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class ServerStatusCallback(CallbackData, prefix="sts"):
    """Open or refresh the Server Status page."""

    refresh: bool = False
