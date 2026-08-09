"""Typed callback data factories."""

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.server_status import ServerStatusCallback
from bot.callbacks.virtual_machines import (
    VmAction,
    VmConfirmCallback,
    VmDetailsCallback,
    VmListCallback,
    VmRequestCallback,
)

__all__ = [
    "NavigationCallback",
    "Section",
    "ServerStatusCallback",
    "VmAction",
    "VmConfirmCallback",
    "VmDetailsCallback",
    "VmListCallback",
    "VmRequestCallback",
]
