"""In-memory per-VM operation locks.

Prevents conflicting operations on the same VM (for example a start and a
shutdown of VM108 at once) while leaving different VMs free to run concurrently.

Locks are process-local, which is correct here: exactly one Hermes Relay process
polls Telegram.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)


class VmLockRegistry:
    """Lazily created :class:`asyncio.Lock` per VM ID."""

    def __init__(self, name: str = "vm") -> None:
        self._name = name
        self._locks: dict[int, asyncio.Lock] = {}
        self._holders: dict[int, str] = {}

    def _lock_for(self, vmid: int) -> asyncio.Lock:
        lock = self._locks.get(vmid)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[vmid] = lock
        return lock

    def is_busy(self, vmid: int) -> bool:
        lock = self._locks.get(vmid)
        return lock is not None and lock.locked()

    def current_action(self, vmid: int) -> str | None:
        return self._holders.get(vmid)

    @asynccontextmanager
    async def acquire(self, vmid: int, action: str = "operation") -> AsyncIterator[bool]:
        """Try to take the lock without waiting.

        Yields ``True`` when the caller owns the lock and ``False`` when another
        operation for the same VM is already running. Never blocks, so a queued
        button press cannot pile up behind a long operation.
        """
        if not isinstance(vmid, int) or isinstance(vmid, bool):
            raise TypeError("vmid must be an int")

        lock = self._lock_for(vmid)
        if lock.locked():
            logger.info(
                "Rejected %s for VM %s: %s already running",
                action,
                vmid,
                self._holders.get(vmid, "another operation"),
            )
            yield False
            return

        # No suspension point between the check above and the acquire below, so
        # this cannot lose a race inside a single event loop.
        await lock.acquire()
        self._holders[vmid] = action
        try:
            yield True
        finally:
            self._holders.pop(vmid, None)
            lock.release()
