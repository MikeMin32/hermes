"""Global aiogram error handler.

The full exception is logged with a traceback; Telegram only ever receives a
short, safe summary.

Registered on the *root* router (see :func:`bot.handlers.build_router`) rather
than on a router of its own: aiogram propagates an error from the router that
raised it up through its parents, so a sibling router would never be consulted.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, ErrorEvent, Message

from bot import errors as error_text
from bot.ui import acknowledge, safe_send
from config.settings import ConfigurationError
from services.proxmox import ProxmoxError
from utils.sanitization import sanitize

logger = logging.getLogger(__name__)


async def handle_error(event: ErrorEvent) -> bool:
    """Log any unhandled exception and notify the user safely."""
    exception = event.exception
    update = event.update

    if isinstance(exception, TelegramAPIError):
        # Delivery problems: nothing useful can be sent back to the user.
        logger.error("Telegram API error: %s", sanitize(str(exception)))
        return True

    logger.exception(
        "Unhandled exception while processing update %s",
        getattr(update, "update_id", "<unknown>"),
        exc_info=exception,
    )

    message = _user_message(exception)

    callback = getattr(update, "callback_query", None)
    if isinstance(callback, CallbackQuery):
        await acknowledge(callback, message[:200], alert=True)
        return True

    incoming = getattr(update, "message", None)
    if isinstance(incoming, Message):
        await safe_send(incoming, message)
    return True


def _user_message(exception: BaseException) -> str:
    """Pick a safe, specific message for known failure types."""
    if isinstance(exception, ProxmoxError):
        return error_text.PROXMOX_UNAVAILABLE
    if isinstance(exception, ConfigurationError):
        return "⚠️ The bot is misconfigured. Ask the administrator to check the logs."
    if isinstance(exception, (ValueError, TypeError)):
        return error_text.INVALID_CALLBACK
    return error_text.UNEXPECTED
