"""Typed callback data factories."""

from bot.callbacks.common import NavigationCallback, Section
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
    "VmAction",
    "VmConfirmCallback",
    "VmDetailsCallback",
    "VmListCallback",
    "VmRequestCallback",
]
