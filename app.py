#!/usr/bin/env python3
"""Hermes Relay entry point.

Starts the Telegram bot with long polling:

    python app.py
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

# Allow `python app.py` from any working directory (systemd sets WorkingDirectory,
# but a manual run should not depend on it).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage

from bot.filters.authorization import AuthorizationFilter, AuthorizationMiddleware
from bot.handlers import build_router
from bot.middlewares.audit import AuditMiddleware, ServiceMiddleware
from bot.reminder_delivery import build_deliver
from config.settings import ConfigurationError, Settings, load_settings
from services.container import ServiceContainer, build_services
from services.reminder_scheduler import ReminderScheduler
from utils.logging import setup_logging
from utils.sanitization import sanitize

logger = logging.getLogger("hermes")


class StartupError(RuntimeError):
    """A startup failure whose message is safe to print."""


def create_dispatcher(settings: Settings) -> Dispatcher:
    """Wire middlewares, filters and routers into a dispatcher."""
    services = build_services(settings)
    dispatcher = Dispatcher(storage=MemoryStorage())

    # Authorization runs as an outer middleware so unauthorized updates are
    # rejected before any handler or inner middleware sees them.
    authorization = AuthorizationMiddleware(settings)
    dispatcher.message.outer_middleware(authorization)
    dispatcher.callback_query.outer_middleware(authorization)

    service_middleware = ServiceMiddleware(services)
    audit_middleware = AuditMiddleware()
    for observer in (dispatcher.message, dispatcher.callback_query):
        observer.middleware(service_middleware)
        observer.middleware(audit_middleware)

    router = build_router()
    # Defence in depth: the filter re-checks authorization at the router level.
    authorization_filter = AuthorizationFilter(settings)
    router.message.filter(authorization_filter)
    router.callback_query.filter(authorization_filter)

    dispatcher.include_router(router)
    dispatcher["services"] = services
    dispatcher["settings"] = settings
    return dispatcher


def log_startup_diagnostics(settings: Settings) -> None:
    """Report the effective configuration without revealing any secret."""
    logger.info("Hermes Relay starting")
    logger.info("Hermes environment: %s", settings.hermes_env.value)
    logger.info(
        "VM feature: %s",
        "enabled" if settings.vm_feature_enabled else "disabled",
    )
    if settings.hermes_env.value == "development":
        logger.info("Database: local development database")
    else:
        logger.info("Database path configured")
    logger.info("Reminder scheduler: enabled")
    logger.info(
        "VM Control proxy sync: %s",
        "enabled" if settings.proxy_sync_configured() else "disabled",
    )
    logger.info("Authorized Telegram users: %d", len(settings.allowed_user_ids))
    logger.info("Storage status helper: %s", settings.storage_status_helper)
    if settings.vm_feature_enabled:
        logger.info("VM allowlist size: %d", len(settings.vm_allowlist))
        logger.info("VM list helper: %s", settings.vm_list_helper)
        logger.info("VM control helper: %s", settings.vm_control_helper)
        logger.info(
            "Helper prefix: %s",
            "sudo,-n" if settings.helper_command_prefix == ("sudo", "-n") else "custom",
        )
    logger.info("Pending action TTL: %.0fs", settings.pending_action_ttl_seconds)
    logger.info(
        "Rate limit: %d / %.0fs",
        settings.rate_limit_max_calls,
        settings.rate_limit_window_seconds,
    )
    logger.info("Timezone: %s", settings.timezone)
    logger.info("Reminder check interval: %ds", settings.reminder_check_interval_seconds)


async def initialize_runtime(services: ServiceContainer, bot: Bot) -> ReminderScheduler:
    """Open the database, ensure reminder defaults, and start the scheduler."""
    await services.database.initialize()
    await services.expiration.ensure_global_rules()

    async def prepare() -> None:
        for pull in (services.proxy_sync.pull, services.subscription_sync.pull):
            try:
                await pull()
            except Exception:
                logger.error("Scheduled sync failed")

    deliver = build_deliver(bot, services.reminders, services.expiration)
    scheduler = ReminderScheduler(
        reminder_service=services.reminders,
        interval_seconds=services.settings.reminder_check_interval_seconds,
        deliver=deliver,
        prepare=prepare,
    )
    services.scheduler = scheduler
    await scheduler.start()
    return scheduler


async def run() -> None:
    settings = load_settings()
    setup_logging(settings.log_level)
    log_startup_diagnostics(settings)

    bot = Bot(
        token=settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = create_dispatcher(settings)
    services: ServiceContainer = dispatcher["services"]
    scheduler: ReminderScheduler | None = None

    try:
        me = await bot.get_me()
        logger.info("Connected to Telegram as @%s (id=%s)", me.username, me.id)
        scheduler = await initialize_runtime(services, bot)
        # Drop updates queued while the bot was down to avoid replaying stale buttons.
        await bot.delete_webhook(drop_pending_updates=True)
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    except TelegramUnauthorizedError:
        # Reported without the token value.
        raise StartupError(
            "Telegram rejected the bot token. Check BOT_TOKEN in .env "
            "(the value is not shown for safety)."
        ) from None
    except TelegramAPIError as exc:
        raise StartupError(f"Could not reach the Telegram API: {sanitize(str(exc))}") from None
    finally:
        if scheduler is not None:
            await scheduler.stop()
        await services.database.close()
        await bot.session.close()
        logger.info("Hermes Relay stopped")


def main() -> int:
    try:
        asyncio.run(run())
    except ConfigurationError as exc:
        # Printed without any token value.
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except StartupError as exc:
        print(f"Startup error: {exc}", file=sys.stderr)
        return 3
    except (KeyboardInterrupt, SystemExit):
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
