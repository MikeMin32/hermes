"""Models describing Proxmox virtual machines."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class VirtualMachine:
    """A QEMU virtual machine as reported by Proxmox.

    Only ``vmid``, ``status`` and ``uptime_seconds`` are surfaced to Telegram.
    """

    vmid: int
    status: str
    uptime_seconds: int | None = None

    @property
    def is_running(self) -> bool:
        return self.status.strip().lower() == "running"

    @property
    def is_stopped(self) -> bool:
        return self.status.strip().lower() in {"stopped", "shutdown"}


@dataclass(slots=True)
class VmDetails:
    """Everything shown on the VM details page."""

    vm: VirtualMachine
