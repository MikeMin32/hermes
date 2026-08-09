"""Read-only host RAM, root-disk, and uptime collection.

Sources are limited to ``/proc/meminfo``, ``/proc/uptime``, and
``shutil.disk_usage("/")``. No shell commands, helpers, or privileged tools.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path

from models.server_status import ServerStatus

logger = logging.getLogger(__name__)

# Absorb double-clicks without re-reading /proc on every tap.
_CACHE_TTL_SECONDS = 1.5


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


class ServerStatusService:
    """Collect host status. Safe for concurrent Telegram refresh callbacks."""

    def __init__(
        self,
        *,
        meminfo_path: str | Path = "/proc/meminfo",
        uptime_path: str | Path = "/proc/uptime",
        root_path: str = "/",
    ) -> None:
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

    def _read_disk(self) -> tuple[int, int, int]:
        usage = shutil.disk_usage(self._root_path)
        return usage.total, usage.used, usage.free

    def _read_uptime(self) -> int:
        text = self._uptime_path.read_text(encoding="utf-8")
        return parse_uptime(text)

    def _collect_uncached(self) -> ServerStatus:
        """Gather metrics with per-source degradation; fail only if all fail."""
        ram_total = ram_used = ram_available = None
        disk_total = disk_used = disk_free = None
        uptime_seconds = None

        try:
            ram_total, ram_used, ram_available = self._read_ram()
        except Exception:
            logger.warning("Unable to read memory status", exc_info=True)

        try:
            disk_total, disk_used, disk_free = self._read_disk()
        except Exception:
            logger.warning("Unable to read disk status", exc_info=True)

        try:
            uptime_seconds = self._read_uptime()
        except Exception:
            logger.warning("Unable to read uptime", exc_info=True)

        status = ServerStatus(
            ram_total_bytes=ram_total,
            ram_used_bytes=ram_used,
            ram_available_bytes=ram_available,
            disk_total_bytes=disk_total,
            disk_used_bytes=disk_used,
            disk_free_bytes=disk_free,
            uptime_seconds=uptime_seconds,
        )
        if not status.has_any_metric:
            raise ServerStatusError("Unable to read server status.")
        return status

    async def _fetch_uncached(self) -> ServerStatus:
        # /proc and disk_usage are fast local reads; keep the event loop free.
        return await asyncio.to_thread(self._collect_uncached)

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
