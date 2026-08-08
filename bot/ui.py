"""Safe Telegram message operations.

Editing an existing message is preferred over sending a new one, but edits fail
routinely and harmlessly: an unchanged body, a message too old to edit, or a
stale keyboard from a previous bot run. These helpers absorb those cases so no
handler has to.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from utils.formatters import TELEGRAM_MESSAGE_LIMIT, truncate

logger = logging.getLogger(__name__)

_NOT_MODIFIED = "message is not modified"
_UNEDITABLE = (
    "message to edit not found",
    "message can't be edited",
    "message identifier is not specified",
)


def _fit(text: str) -> str:
    """Keep a message inside Telegram's hard length limit."""
    return truncate(text, TELEGRAM_MESSAGE_LIMIT - 16)


async def safe_edit(
    message: Message | None,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Edit ``message`` in place, falling back to sending a new message.

    Returns ``True`` when Telegram now shows ``text``, including the case where
    it already did.
    """
    if message is None:
        return False

    body = _fit(text)
    try:
        await message.edit_text(body, reply_markup=reply_markup)
        return True
    except TelegramBadRequest as exc:
        detail = str(exc).lower()
        if _NOT_MODIFIED in detail:
            logger.debug("Skipped edit: content unchanged")
            return True
        if any(marker in detail for marker in _UNEDITABLE):
            logger.debug("Message is not editable, sending a new one instead")
            return await safe_send(message, body, reply_markup)
        logger.warning("Failed to edit message: %s", exc)
        return False
    except TelegramRetryAfter as exc:
        logger.warning("Rate limited while editing a message, retry after %ss", exc.retry_after)
        return False
    except TelegramForbiddenError:
        logger.warning("Cannot edit message: the bot was blocked by the user")
        return False


async def safe_send(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Send a new message, swallowing delivery failures."""
    try:
        await message.answer(_fit(text), reply_markup=reply_markup)
        return True
    except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
        logger.warning("Failed to send message: %s", exc)
        return False


async def acknowledge(
    callback: CallbackQuery, text: str | None = None, *, alert: bool = False
) -> None:
    """Answer a callback query so the client stops showing a spinner.

    Called first in every callback handler; an expired query is not an error.
    """
    try:
        await callback.answer(text, show_alert=alert)
    except TelegramBadRequest as exc:
        logger.debug("Could not answer callback query (likely expired): %s", exc)
    except TelegramRetryAfter as exc:
        logger.warning("Rate limited while answering a callback: retry after %ss", exc.retry_after)


async def edit_callback_message(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Edit the message a callback button belongs to."""
    message = callback.message
    if not isinstance(message, Message):
        # Inaccessible (too old) message: nothing to edit.
        logger.debug("Callback message is not accessible, skipping edit")
        return False
    return await safe_edit(message, text, reply_markup)
