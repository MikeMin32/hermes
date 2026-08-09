"""Server Status section.

Handlers stay thin: authorize via existing middleware, rate-limit refreshes,
delegate collection to :mod:`services.server_status`, and render sanitized text.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot import errors
from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.server_status import ServerStatusCallback
from bot.keyboards.server_status import server_status_keyboard
from bot.ui import acknowledge, edit_callback_message
from bot.views.server_status import render_server_status
from services.container import ServiceContainer
from services.server_status import ServerStatusError
from utils.logging import log_action

logger = logging.getLogger(__name__)


async def _reject_status_read_rate_limited(
    callback: CallbackQuery, *, user_id: int | None, username: str | None
) -> None:
    await acknowledge(callback, errors.RATE_LIMITED, alert=True)
    log_action(
        user_id=user_id,
        username=username,
        action="server_status_read",
        result="not_allowed",
        reason="rate_limited",
    )


def _allow_status_read(callback: CallbackQuery, services: ServiceContainer) -> bool:
    """Per-user limit for status open/refresh. Unauthorized never reaches here."""
    user = callback.from_user
    if user is None:
        return False
    return services.status_read_rate_limiter.allow(user.id)


async def _show_status(callback: CallbackQuery, services: ServiceContainer) -> None:
    try:
        status = await services.server_status.get_status()
    except ServerStatusError:
        logger.error("Server status unavailable")
        await edit_callback_message(
            callback, errors.SERVER_STATUS_UNAVAILABLE, server_status_keyboard()
        )
        return
    except Exception:
        logger.exception("Unexpected failure reading server status")
        await edit_callback_message(
            callback, errors.SERVER_STATUS_UNAVAILABLE, server_status_keyboard()
        )
        return

    await edit_callback_message(callback, render_server_status(status), server_status_keyboard())


async def open_section(callback: CallbackQuery, services: ServiceContainer) -> None:
    if not _allow_status_read(callback, services):
        user = callback.from_user
        await _reject_status_read_rate_limited(
            callback,
            user_id=user.id if user else None,
            username=user.username if user else None,
        )
        return
    await acknowledge(callback)
    await _show_status(callback, services)


async def show_status(
    callback: CallbackQuery,
    callback_data: ServerStatusCallback,
    services: ServiceContainer,
) -> None:
    if not _allow_status_read(callback, services):
        user = callback.from_user
        await _reject_status_read_rate_limited(
            callback,
            user_id=user.id if user else None,
            username=user.username if user else None,
        )
        return
    await acknowledge(callback, "Refreshing…" if callback_data.refresh else None)
    await _show_status(callback, services)


def build_router() -> Router:
    """Build a fresh router for the Server Status section."""
    router = Router(name="server_status")
    router.callback_query.register(
        open_section, NavigationCallback.filter(F.section == Section.SERVER_STATUS)
    )
    router.callback_query.register(show_status, ServerStatusCallback.filter())
    return router
