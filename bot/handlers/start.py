"""Entry point handlers: /start, /menu and returning to the main menu."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.callbacks.common import NavigationCallback, Section
from bot.keyboards.main import main_menu_keyboard
from bot.ui import acknowledge, edit_callback_message, safe_send
from bot.views import render_main_menu
from config.settings import Settings
from utils.logging import log_action

logger = logging.getLogger(__name__)


async def show_main_menu(message: Message, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    user = message.from_user
    log_action(
        user_id=user.id if user else None,
        username=user.username if user else None,
        action="open_main_menu",
        result="success",
    )
    await safe_send(message, render_main_menu(), main_menu_keyboard(settings))


async def back_to_main_menu(callback: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    await acknowledge(callback)
    await edit_callback_message(callback, render_main_menu(), main_menu_keyboard(settings))


async def fallback(message: Message, state: FSMContext, settings: Settings) -> None:
    """Any other message from an allowed user just reopens the menu.

    Nothing typed by a user is ever interpreted as a command to execute.
    FSM flows register their own message handlers before this catch-all.
    """
    await state.clear()
    await safe_send(message, render_main_menu(), main_menu_keyboard(settings))


def build_router() -> Router:
    """Build a fresh router. The catch-all is registered last on purpose."""
    router = Router(name="start")
    router.callback_query.register(
        back_to_main_menu, NavigationCallback.filter(F.section == Section.MAIN)
    )
    router.message.register(show_main_menu, CommandStart())
    router.message.register(show_main_menu, Command("menu"))
    router.message.register(fallback)
    return router
