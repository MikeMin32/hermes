"""Authorization for every message and callback query.

There are no roles: any user ID in ``ALLOWED_USER_IDS`` has identical full
access. Anyone else gets ``⛔ Access denied`` and nothing else — no VM names, no
counts, no hints that the bot manages infrastructure at all.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import BaseMiddleware
from aiogram.filters import Filter
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from config.settings import Settings
from utils.logging import log_action

logger = logging.getLogger(__name__)

ACCESS_DENIED_TEXT = "⛔ Access denied"


def extract_user(event: TelegramObject) -> User | None:
    """Pull the acting user out of a message or callback query.

    Checked structurally rather than by type so that a service message without a
    sender, or any event lacking a numeric ID, is treated as unauthorized.
    """
    user = getattr(event, "from_user", None)
    user_id = getattr(user, "id", None)
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return None
    return user


def is_authorized(settings: Settings, user: User | None) -> bool:
    return user is not None and settings.is_authorized(user.id)


class AuthorizationFilter(Filter):
    """Allow only listed user IDs. Attached to every router."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(self, event: TelegramObject) -> bool:
        return is_authorized(self._settings, extract_user(event))


class AuthorizationMiddleware(BaseMiddleware):
    """Reject unauthorized updates before they reach any handler.

    Implemented as an outer middleware so that the deny path is guaranteed for
    every update type, including ones with no matching handler.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = extract_user(event)
        if is_authorized(self._settings, user):
            data["user"] = user
            return await handler(event, data)

        await self._deny(event, user)
        return None

    async def _deny(self, event: TelegramObject, user: User | None) -> None:
        """Log the attempt and answer with the fixed denial text."""
        log_action(
            user_id=user.id if user else None,
            username=user.username if user else None,
            action="unauthorized_access",
            result="denied",
            event=type(event).__name__,
        )
        logger.warning(
            "Unauthorized access attempt: user_id=%s username=%s event=%s",
            user.id if user else "unknown",
            user.username if user and user.username else "-",
            type(event).__name__,
        )

        try:
            if isinstance(event, CallbackQuery):
                await event.answer(ACCESS_DENIED_TEXT, show_alert=True)
            elif isinstance(event, Message):
                await event.answer(ACCESS_DENIED_TEXT)
        except Exception:  # the user may have blocked the bot
            logger.debug("Could not deliver the access denied notice", exc_info=True)
