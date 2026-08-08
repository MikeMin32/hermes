"""Read-only VM listing via the root-owned ``hermes-vm-list`` helper.

The Telegram bot never invokes ``/usr/sbin/qm`` directly. Listing returns only
allowlisted VMs with fields ``vmid``, ``status``, and ``uptime``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence

from config.settings import Settings
from models.command import CommandResult
from models.virtual_machine import VirtualMachine
from utils.subprocess import HELPER_SAFE_ENV, run_command

logger = logging.getLogger(__name__)

# Absorb double-clicks and tight post-action polls without serving stale data.
_LIST_CACHE_TTL_SECONDS = 1.5

# Status values Hermes will surface. Unknown helper statuses are dropped.
_KNOWN_STATUSES = frozenset(
    {
        "running",
        "stopped",
        "paused",
        "suspended",
        "internal-error",
        "prelaunch",
        "hibernated",
        "unknown",
    }
)


class ProxmoxError(RuntimeError):
    """Raised when the VM list cannot be retrieved at all."""


def parse_helper_list_json(payload: str) -> list[VirtualMachine]:
    """Parse sanitized JSON from ``hermes-vm-list``."""
    data = json.loads(payload)
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array from hermes-vm-list")

    machines: list[VirtualMachine] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        raw_vmid = entry.get("vmid")
        if isinstance(raw_vmid, bool):
            continue
        try:
            vmid = int(raw_vmid)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if vmid <= 0:
            continue
        status = str(entry.get("status") or "").strip().lower()
        if status not in _KNOWN_STATUSES:
            continue
        uptime = entry.get("uptime")
        uptime_seconds: int | None
        if uptime is None:
            uptime_seconds = None
        else:
            try:
                uptime_seconds = int(uptime)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                uptime_seconds = None
        machines.append(VirtualMachine(vmid=vmid, status=status, uptime_seconds=uptime_seconds))
    machines.sort(key=lambda vm: vm.vmid)
    return machines


def build_vm_list_command(settings: Settings) -> list[str]:
    """Build argv for the read-only list helper (no user-supplied args)."""
    return [*settings.helper_command_prefix, settings.vm_list_helper]


class ProxmoxService:
    """Read VM state via ``hermes-vm-list``. Never performs state transitions."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._list_guard = asyncio.Lock()
        self._inflight: asyncio.Task[list[VirtualMachine]] | None = None
        self._cache: list[VirtualMachine] | None = None
        self._cache_at: float = 0.0

    async def _run(
        self, args: Sequence[str], *, timeout: float | None = None, label: str = "helper"
    ) -> CommandResult:
        return await run_command(
            args,
            timeout=timeout if timeout is not None else self._settings.command_timeout_seconds,
            log_label=label,
            inherit_env=False,
            env_overrides=HELPER_SAFE_ENV,
            cwd="/",
        )

    async def _fetch_list_uncached(self) -> list[VirtualMachine]:
        result = await self._run(build_vm_list_command(self._settings), label="hermes-vm-list")
        if result.executable_missing:
            raise ProxmoxError("The VM list helper is not available.")
        if result.timed_out:
            raise ProxmoxError("Timed out while retrieving the VM list.")
        if result.returncode == 6:
            raise ProxmoxError("The VM list helper is misconfigured.")
        if not result.ok:
            raise ProxmoxError("The VM list is unavailable right now.")

        try:
            machines = parse_helper_list_json(result.stdout)
        except (json.JSONDecodeError, ValueError, TypeError):
            logger.warning("Could not parse hermes-vm-list JSON")
            raise ProxmoxError("The VM list is unavailable right now.") from None

        # Defence in depth: filter again against the bot-side allowlist.
        return [vm for vm in machines if self._settings.is_allowed_vmid(vm.vmid)]

    async def list_vms(self) -> list[VirtualMachine]:
        """Return allowlisted VMs only (helper already filters).

        Concurrent callers share one in-flight helper invocation. A short TTL
        cache absorbs double-clicks and tight post-action polls.
        """
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_at) < _LIST_CACHE_TTL_SECONDS:
            return list(self._cache)

        async with self._list_guard:
            now = time.monotonic()
            if self._cache is not None and (now - self._cache_at) < _LIST_CACHE_TTL_SECONDS:
                return list(self._cache)
            if self._inflight is not None and not self._inflight.done():
                task = self._inflight
            else:
                task = asyncio.create_task(self._fetch_list_uncached())
                self._inflight = task

        try:
            machines = await task
        except Exception:
            async with self._list_guard:
                if self._inflight is task:
                    self._inflight = None
            raise

        async with self._list_guard:
            if self._inflight is task:
                self._inflight = None
            self._cache = list(machines)
            self._cache_at = time.monotonic()
        return list(machines)

    async def get_vm(self, vmid: int) -> VirtualMachine | None:
        """Return one allowlisted VM, or ``None`` when absent / not allowed."""
        _require_int_vmid(vmid)
        if not self._settings.is_allowed_vmid(vmid):
            return None
        for vm in await self.list_vms():
            if vm.vmid == vmid:
                return vm
        return None

    async def enrich_vm(self, vm: VirtualMachine) -> VirtualMachine:
        """Uptime is already provided by the list helper; return unchanged."""
        return vm

    async def wait_for_status(
        self,
        vmid: int,
        expected: str,
        *,
        attempts: int = 5,
        delay_seconds: float = 2.0,
    ) -> VirtualMachine | None:
        """Poll briefly for an expected status after a state change."""
        _require_int_vmid(vmid)
        if not self._settings.is_allowed_vmid(vmid):
            return None
        vm: VirtualMachine | None = None
        for attempt in range(max(1, attempts)):
            # Bypass short TTL so we observe genuine state transitions.
            async with self._list_guard:
                self._cache = None
                self._cache_at = 0.0
            vm = await self.get_vm(vmid)
            if vm is not None and vm.status.strip().lower() == expected.strip().lower():
                return vm
            if attempt < attempts - 1:
                await asyncio.sleep(delay_seconds)
        return vm


def _require_int_vmid(vmid: int) -> None:
    if not isinstance(vmid, int) or isinstance(vmid, bool):
        raise TypeError(f"VM ID must be an int, got {type(vmid).__name__}")
    if vmid <= 0:
        raise ValueError("VM ID must be a positive integer")
