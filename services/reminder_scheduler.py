"""Background reminder scheduler.

Runs alongside Telegram polling without blocking update handling. Delivery is
injected so this module stays free of Telegram UI imports.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress

from config.settings import MIN_REMINDER_CHECK_INTERVAL_SECONDS
from services.reminder_service import DueDigest, ReminderService

logger = logging.getLogger(__name__)

DeliverFn = Callable[[DueDigest], Awaitable[None]]
PrepareFn = Callable[[], Awaitable[None]]


class ReminderScheduler:
    def __init__(
        self,
        *,
        reminder_service: ReminderService,
        interval_seconds: float,
        deliver: DeliverFn,
        prepare: PrepareFn | None = None,
    ) -> None:
        self._reminders = reminder_service
        self._interval = max(float(MIN_REMINDER_CHECK_INTERVAL_SECONDS), float(interval_seconds))
        self._deliver = deliver
        self._prepare = prepare
        self._task: asyncio.Task | None = None
        self._stopped = asyncio.Event()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        self._stopped.clear()
        self._task = asyncio.create_task(self._loop(), name="hermes-reminder-scheduler")
        logger.info("Reminder scheduler started (interval=%.0fs)", self._interval)

    async def stop(self) -> None:
        self._stopped.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        logger.info("Reminder scheduler stopped")

    async def _loop(self) -> None:
        try:
            while not self._stopped.is_set():
                try:
                    await self.tick()
                except Exception:
                    logger.error("Reminder tick failed", exc_info=False)
                try:
                    await asyncio.wait_for(self._stopped.wait(), timeout=self._interval)
                except TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise

    async def tick(self) -> None:
        if self._prepare is not None:
            try:
                await self._prepare()
            except Exception:
                logger.error("Scheduled proxy sync failed")
        digests = await self._reminders.collect_due_digests()
        for digest in digests:
            try:
                await self._deliver(digest)
            except Exception:
                logger.error(
                    "Reminder digest delivery failed for user_id=%s date=%s",
                    digest.recipient_user_id,
                    digest.digest_date.isoformat(),
                )
