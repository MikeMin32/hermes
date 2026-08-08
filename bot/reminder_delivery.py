"""Telegram delivery adapter for due expiration reminders."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter

from bot.keyboards.expirations import reminder_message_keyboard
from bot.views.expirations import render_reminder_message
from services.expiration_service import ExpirationService
from services.reminder_service import DueReminder, ReminderService
from utils.logging import log_action

logger = logging.getLogger(__name__)


def build_deliver(
    bot: Bot,
    reminder_service: ReminderService,
    expiration_service: ExpirationService,
):
    async def deliver(due: DueReminder) -> None:
        claimed = await reminder_service.mark_sent(due)
        if not claimed:
            return

        text = render_reminder_message(due.item, expiration_service)
        keyboard = reminder_message_keyboard(due.item.id)
        try:
            await bot.send_message(
                chat_id=due.recipient_user_id,
                text=text,
                reply_markup=keyboard,
            )
            reminder_service.clear_failure(due.item.id, due.recipient_user_id, due.kind, due.offset)
            log_action(
                user_id=due.recipient_user_id,
                username=None,
                action="reminder_sent",
                result="success",
                request_id=str(due.item.id),
            )
            await expiration_service._items.write_audit(
                user_id=due.recipient_user_id,
                action_type="reminder_sent",
                record_id=due.item.id,
                record_type=due.item.item_type.value,
                result_category="success",
                metadata={"kind": due.kind.value, "offset": due.offset},
            )
        except TelegramForbiddenError:
            logger.warning(
                "Reminder forbidden for user_id=%s item_id=%s",
                due.recipient_user_id,
                due.item.id,
            )
            await _audit_fail(expiration_service, due, "forbidden")
        except TelegramRetryAfter:
            await reminder_service.unmark_sent(due)
            reminder_service.record_failure(
                due.item.id, due.recipient_user_id, due.kind, due.offset
            )
            await _audit_fail(expiration_service, due, "rate_limited")
        except TelegramAPIError:
            await reminder_service.unmark_sent(due)
            reminder_service.record_failure(
                due.item.id, due.recipient_user_id, due.kind, due.offset
            )
            await _audit_fail(expiration_service, due, "telegram_error")
        except Exception:
            await reminder_service.unmark_sent(due)
            reminder_service.record_failure(
                due.item.id, due.recipient_user_id, due.kind, due.offset
            )
            logger.error(
                "Reminder delivery failed user_id=%s item_id=%s",
                due.recipient_user_id,
                due.item.id,
            )
            await _audit_fail(expiration_service, due, "internal")

    return deliver


async def _audit_fail(
    expiration_service: ExpirationService, due: DueReminder, category: str
) -> None:
    try:
        await expiration_service._items.write_audit(
            user_id=due.recipient_user_id,
            action_type="reminder_failed",
            record_id=due.item.id,
            record_type=due.item.item_type.value,
            result_category=category,
            metadata={"kind": due.kind.value},
        )
    except Exception:
        logger.debug("Could not write reminder_failed audit")
