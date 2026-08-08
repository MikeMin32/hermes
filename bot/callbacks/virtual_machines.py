"""Callback data for the Virtual Machines section.

Request callbacks may carry a VMID and operation only to *create* a server-side
pending action. Execution callbacks carry only an opaque action ID — never a
trusted ``operation:vmid`` pair.
"""

from __future__ import annotations

from enum import StrEnum

from aiogram.filters.callback_data import CallbackData


class VmAction(StrEnum):
    START = "start"
    SHUTDOWN = "shutdown"
    REBOOT = "reboot"

    @property
    def label(self) -> str:
        return {
            VmAction.START: "Start",
            VmAction.SHUTDOWN: "Shutdown",
            VmAction.REBOOT: "Reboot",
        }[self]

    @property
    def requires_confirmation(self) -> bool:
        """Every state-changing operation requires confirmation."""
        return True


class VmListCallback(CallbackData, prefix="vml"):
    """Open or refresh the VM list."""

    refresh: bool = False


class VmDetailsCallback(CallbackData, prefix="vmd"):
    """Open or refresh the details page of one VM."""

    vmid: int
    refresh: bool = False


class VmRequestCallback(CallbackData, prefix="vmr"):
    """Request a privileged VM action (creates a pending confirmation)."""

    vmid: int
    action: VmAction


class VmConfirmCallback(CallbackData, prefix="vmc"):
    """Confirm a pending action by opaque server-side ID only."""

    action_id: str
