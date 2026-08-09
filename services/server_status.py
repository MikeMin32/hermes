"""Read-only host RAM, system storage, VM storage, and uptime collection.

Local sources: ``/proc/meminfo``, ``/proc/uptime``, ``shutil.disk_usage("/")``.
Privileged LVM metrics come only from the root-owned
``hermes-storage-status`` helper (never direct ``lvs`` / ``pvs`` / ``vgs``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from pathlib import Path

from config.settings import Settings
from models.command import CommandResult
from models.server_status import ServerStatus
from utils.subprocess import HELPER_SAFE_ENV, run_command

logger = logging.getLogger(__name__)

# Absorb double-clicks without re-reading /proc on every tap.
_CACHE_TTL_SECONDS = 1.5
_STORAGE_HELPER_TIMEOUT_SECONDS = 30.0
_MAX_HELPER_STDOUT_CHARS = 16_384


class ServerStatusError(RuntimeError):
    """Raised when no status metrics could be collected."""


def parse_meminfo(text: str) -> tuple[int, int]:
    """Parse ``MemTotal`` / ``MemAvailable`` from ``/proc/meminfo`` text.

    Returns ``(total_bytes, available_bytes)``. ``MemAvailable`` is the amount
    of memory currently available for applications (prefer over ``MemFree``).
    """
    values: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        key = parts[0].rstrip(":")
        if key not in {"MemTotal", "MemAvailable"}:
            continue
        try:
            kib = int(parts[1])
        except ValueError as exc:
            raise ValueError(f"malformed {key} value") from exc
        if kib < 0:
            raise ValueError(f"negative {key} value")
        values[key] = kib * 1024

    if "MemTotal" not in values or "MemAvailable" not in values:
        raise ValueError("meminfo missing MemTotal or MemAvailable")

    total = values["MemTotal"]
    available = values["MemAvailable"]
    if total == 0:
        raise ValueError("MemTotal is zero")
    if available > total:
        available = total
    return total, available


def parse_uptime(text: str) -> int:
    """Parse the first field of ``/proc/uptime`` as whole seconds."""
    stripped = text.strip()
    if not stripped:
        raise ValueError("empty uptime")
    first = stripped.split()[0]
    try:
        seconds = float(first)
    except ValueError as exc:
        raise ValueError("malformed uptime") from exc
    if seconds < 0:
        raise ValueError("negative uptime")
    return int(seconds)


def ram_used_bytes(total_bytes: int, available_bytes: int) -> int:
    """Compute used RAM as ``total - available`` (never negative)."""
    return max(0, total_bytes - available_bytes)


def build_storage_status_command(settings: Settings) -> list[str]:
    """Build argv for the read-only storage helper (no user-supplied args)."""
    return [*settings.helper_command_prefix, settings.storage_status_helper]


def parse_storage_helper_json(
    payload: str,
) -> tuple[
    tuple[int, int, int, float] | None,
    int | None,
]:
    """Parse sanitized JSON from ``hermes-storage-status``.

    Returns ``(vm_storage_or_None, physical_total_or_None)`` where vm_storage is
    ``(total, used, free, usage_percent)``.
    """
    if len(payload) > _MAX_HELPER_STDOUT_CHARS:
        raise ValueError("helper output too large")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object from hermes-storage-status")

    vm_storage: tuple[int, int, int, float] | None = None
    raw_vm = data.get("vm_storage")
    if raw_vm is not None:
        if not isinstance(raw_vm, dict):
            raise ValueError("vm_storage must be an object")
        total = _require_positive_int(raw_vm.get("total_bytes"), "total_bytes")
        used = _require_non_negative_int(raw_vm.get("used_bytes"), "used_bytes")
        free = _require_non_negative_int(raw_vm.get("free_bytes"), "free_bytes")
        usage = _require_percent(raw_vm.get("usage_percent"), "usage_percent")
        if used > total:
            raise ValueError("used_bytes exceeds total_bytes")
        if free > total:
            raise ValueError("free_bytes exceeds total_bytes")
        if used + free != total:
            raise ValueError("used_bytes + free_bytes must equal total_bytes")
        vm_storage = (total, used, free, usage)

    physical: int | None = None
    if "physical_storage_total_bytes" in data:
        physical = _require_positive_int(
            data.get("physical_storage_total_bytes"),
            "physical_storage_total_bytes",
        )

    if vm_storage is None and physical is None:
        raise ValueError("helper JSON contained no storage metrics")
    return vm_storage, physical


def _require_positive_int(raw: object, field: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{field} must be a positive integer")
    if raw <= 0:
        raise ValueError(f"{field} must be positive")
    return raw


def _require_non_negative_int(raw: object, field: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{field} must be a non-negative integer")
    if raw < 0:
        raise ValueError(f"{field} must be non-negative")
    return raw


def _require_percent(raw: object, field: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{field} must be a number")
    value = float(raw)
    if value < 0.0 or value > 100.0:
        raise ValueError(f"{field} out of range")
    return value


class ServerStatusService:
    """Collect host status. Safe for concurrent Telegram refresh callbacks."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        meminfo_path: str | Path = "/proc/meminfo",
        uptime_path: str | Path = "/proc/uptime",
        root_path: str = "/",
    ) -> None:
        self._settings = settings
        self._meminfo_path = Path(meminfo_path)
        self._uptime_path = Path(uptime_path)
        self._root_path = root_path
        self._guard = asyncio.Lock()
        self._inflight: asyncio.Task[ServerStatus] | None = None
        self._cache: ServerStatus | None = None
        self._cache_at: float = 0.0

    def _read_ram(self) -> tuple[int, int, int]:
        text = self._meminfo_path.read_text(encoding="utf-8")
        total, available = parse_meminfo(text)
        used = ram_used_bytes(total, available)
        return total, used, available

    def _read_system_storage(self) -> tuple[int, int, int]:
        usage = shutil.disk_usage(self._root_path)
        return usage.total, usage.used, usage.free

    def _read_uptime(self) -> int:
        text = self._uptime_path.read_text(encoding="utf-8")
        return parse_uptime(text)

    def _collect_local(self) -> ServerStatus:
        """Gather unprivileged local metrics with per-source degradation."""
        ram_total = ram_used = ram_available = None
        system_total = system_used = system_free = None
        uptime_seconds = None

        try:
            ram_total, ram_used, ram_available = self._read_ram()
        except Exception:
            logger.warning("Unable to read memory status", exc_info=True)

        try:
            system_total, system_used, system_free = self._read_system_storage()
        except Exception:
            logger.warning("Unable to read system storage status", exc_info=True)

        try:
            uptime_seconds = self._read_uptime()
        except Exception:
            logger.warning("Unable to read uptime", exc_info=True)

        return ServerStatus(
            ram_total_bytes=ram_total,
            ram_used_bytes=ram_used,
            ram_available_bytes=ram_available,
            system_storage_total_bytes=system_total,
            system_storage_used_bytes=system_used,
            system_storage_free_bytes=system_free,
            uptime_seconds=uptime_seconds,
        )

    async def _invoke_storage_helper(self, args: list[str]) -> CommandResult:
        return await run_command(
            args,
            timeout=_STORAGE_HELPER_TIMEOUT_SECONDS,
            log_label="hermes-storage-status",
            inherit_env=False,
            env_overrides=HELPER_SAFE_ENV,
            cwd="/",
        )

    async def _fetch_storage(
        self,
    ) -> tuple[tuple[int, int, int, float] | None, int | None]:
        """Return helper metrics, or ``(None, None)`` on any failure."""
        if self._settings is None:
            return None, None
        try:
            result = await self._invoke_storage_helper(build_storage_status_command(self._settings))
        except Exception:
            logger.warning("Unable to invoke storage status helper", exc_info=True)
            return None, None

        if result.executable_missing or result.timed_out or not result.ok:
            logger.warning(
                "Storage status helper unavailable (rc=%s timed_out=%s missing=%s)",
                result.returncode,
                result.timed_out,
                result.executable_missing,
            )
            return None, None

        try:
            return parse_storage_helper_json(result.stdout)
        except (json.JSONDecodeError, ValueError, TypeError):
            logger.warning("Could not parse hermes-storage-status JSON")
            return None, None

    async def _fetch_uncached(self) -> ServerStatus:
        local = await asyncio.to_thread(self._collect_local)
        vm_storage, physical_total = await self._fetch_storage()

        if vm_storage is not None:
            total, used, free, usage = vm_storage
            local.vm_storage_total_bytes = total
            local.vm_storage_used_bytes = used
            local.vm_storage_free_bytes = free
            local.vm_storage_usage_percent = usage

        if physical_total is not None:
            local.physical_storage_total_bytes = physical_total

        if not local.has_any_metric:
            raise ServerStatusError("Unable to read server status.")
        return local

    async def get_status(self) -> ServerStatus:
        """Return a host status snapshot.

        Concurrent callers share one in-flight collection. A short TTL cache
        absorbs double-clicks and rapid refresh taps.
        """
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_at) < _CACHE_TTL_SECONDS:
            return self._cache

        async with self._guard:
            now = time.monotonic()
            if self._cache is not None and (now - self._cache_at) < _CACHE_TTL_SECONDS:
                return self._cache
            if self._inflight is not None and not self._inflight.done():
                task = self._inflight
            else:
                task = asyncio.create_task(self._fetch_uncached())
                self._inflight = task

        try:
            status = await task
        except Exception:
            async with self._guard:
                if self._inflight is task:
                    self._inflight = None
            raise

        async with self._guard:
            if self._inflight is task:
                self._inflight = None
            self._cache = status
            self._cache_at = time.monotonic()
        return status
