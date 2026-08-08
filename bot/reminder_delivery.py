"""Telegram delivery adapter for daily expiration reminder digests."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter

from bot.keyboards.expirations import digest_message_keyboard
from bot.views.expirations import render_reminder_digest_parts
from services.expiration_service import ExpirationService
from services.reminder_service import DueDigest, ReminderService
from utils.logging import log_action

logger = logging.getLogger(__name__)


def build_deliver(
    bot: Bot,
    reminder_service: ReminderService,
    expiration_service: ExpirationService,
):
    async def deliver(digest: DueDigest) -> None:
        claimed = await reminder_service.claim_digest(digest)
        if not claimed:
            return

        parts = render_reminder_digest_parts(claimed)
        keyboard = digest_message_keyboard()
        try:
            for index, text in enumerate(parts):
                await bot.send_message(
                    chat_id=digest.recipient_user_id,
                    text=text,
                    reply_markup=keyboard if index == len(parts) - 1 else None,
                )
            reminder_service.clear_digest_failure(digest.recipient_user_id, digest.digest_date)
            log_action(
                user_id=digest.recipient_user_id,
                username=None,
                action="reminder_digest_sent",
                result="success",
                request_id=digest.digest_date.isoformat(),
            )
            await expiration_service._items.write_audit(
                user_id=digest.recipient_user_id,
                action_type="reminder_digest_sent",
                record_id=None,
                record_type=None,
                result_category="success",
                metadata={
                    "digest_date": digest.digest_date.isoformat(),
                    "item_count": len(claimed),
                    "parts": len(parts),
                },
            )
        except TelegramForbiddenError:
            logger.warning("Reminder digest forbidden for user_id=%s", digest.recipient_user_id)
            await _audit_fail(expiration_service, digest, "forbidden")
        except TelegramRetryAfter:
            await reminder_service.release_digest(digest, claimed)
            reminder_service.record_digest_failure(digest.recipient_user_id, digest.digest_date)
            await _audit_fail(expiration_service, digest, "rate_limited")
        except TelegramAPIError:
            await reminder_service.release_digest(digest, claimed)
            reminder_service.record_digest_failure(digest.recipient_user_id, digest.digest_date)
            await _audit_fail(expiration_service, digest, "telegram_error")
        except Exception:
            await reminder_service.release_digest(digest, claimed)
            reminder_service.record_digest_failure(digest.recipient_user_id, digest.digest_date)
            logger.error(
                "Reminder digest delivery failed user_id=%s",
                digest.recipient_user_id,
            )
            await _audit_fail(expiration_service, digest, "internal")

    return deliver


async def _audit_fail(
    expiration_service: ExpirationService, digest: DueDigest, category: str
) -> None:
    try:
        await expiration_service._items.write_audit(
            user_id=digest.recipient_user_id,
            action_type="reminder_digest_failed",
            record_id=None,
            record_type=None,
            result_category=category,
            metadata={"digest_date": digest.digest_date.isoformat()},
        )
    except Exception:
        logger.debug("Could not write reminder_digest_failed audit")
