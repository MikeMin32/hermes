"""Integration tests through the assembled Dispatcher."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import create_dispatcher
from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.virtual_machines import VmListCallback
from bot.filters.authorization import ACCESS_DENIED_TEXT
from models.command import CommandResult
from tests.conftest import make_settings

ALLOWED_ID = 111
BLOCKED_ID = 999


@pytest.fixture
def bot() -> Bot:
    return Bot(token="123456789:AAFakeTokenUsedOnlyForOfflineTests")


@pytest.fixture
def captured(monkeypatch) -> dict[str, list]:
    sink: dict[str, list] = {"sent": [], "edited": [], "answered": []}

    async def fake_answer(self: Message, text: str, **kwargs: Any) -> None:
        sink["sent"].append(text)

    async def fake_edit_text(self: Message, text: str, **kwargs: Any) -> None:
        sink["edited"].append(text)

    async def fake_callback_answer(
        self: CallbackQuery, text: str | None = None, show_alert: bool = False, **kwargs: Any
    ) -> None:
        sink["answered"].append((text, show_alert))

    monkeypatch.setattr(Message, "answer", fake_answer)
    monkeypatch.setattr(Message, "edit_text", fake_edit_text)
    monkeypatch.setattr(CallbackQuery, "answer", fake_callback_answer)
    return sink


@pytest.fixture
async def dispatcher(monkeypatch, tmp_path):
    settings = make_settings(
        allowed_user_ids=frozenset({ALLOWED_ID, 222}),
        database_path=tmp_path / "hermes.db",
    )

    async def fake_run(args, **kwargs):
        if "hermes-vm-list" in " ".join(str(a) for a in args):
            return CommandResult(
                args=("helper",),
                returncode=0,
                stdout='[{"vmid":101,"status":"stopped","uptime":null}]',
                stderr="",
                duration_seconds=0.01,
            )
        return CommandResult(
            args=("helper",), returncode=0, stdout="", stderr="", duration_seconds=0.01
        )

    monkeypatch.setattr("services.proxmox.run_command", fake_run)
    monkeypatch.setattr("services.vm_control.run_command", fake_run)
    dp = create_dispatcher(settings)
    await dp["services"].database.initialize()
    try:
        yield dp
    finally:
        await dp["services"].database.close()


def user(user_id: int) -> User:
    return User(id=user_id, is_bot=False, first_name="Test", username="tester")


def message_update(user_id: int, text: str = "/start", update_id: int = 1) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=datetime.now(tz=timezone.utc),
            chat=Chat(id=user_id, type="private"),
            from_user=user(user_id),
            text=text,
        ),
    )


def callback_update(user_id: int, data: str, update_id: int = 2) -> Update:
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id=f"cb-{update_id}",
            from_user=user(user_id),
            chat_instance="ci",
            data=data,
            message=Message(
                message_id=update_id,
                date=datetime.now(tz=timezone.utc),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=42, is_bot=True, first_name="Hermes"),
            ),
        ),
    )


async def test_start_opens_the_main_menu(dispatcher, bot, captured) -> None:
    await dispatcher.feed_update(bot, message_update(ALLOWED_ID, "/start"))
    assert "Hermes Relay" in captured["sent"][0]
    assert "Proxy Manager" not in captured["sent"][0]


async def test_unauthorized_message_is_denied(dispatcher, bot, captured) -> None:
    await dispatcher.feed_update(bot, message_update(BLOCKED_ID, "/start"))
    assert captured["sent"] == [ACCESS_DENIED_TEXT]


async def test_unauthorized_callback_is_denied(dispatcher, bot, captured) -> None:
    data = NavigationCallback(section=Section.VIRTUAL_MACHINES).pack()
    await dispatcher.feed_update(bot, callback_update(BLOCKED_ID, data))
    assert captured["answered"][0][0] == ACCESS_DENIED_TEXT
    assert captured["edited"] == []


async def test_unauthorized_server_status_is_denied(dispatcher, bot, captured) -> None:
    data = NavigationCallback(section=Section.SERVER_STATUS).pack()
    await dispatcher.feed_update(bot, callback_update(BLOCKED_ID, data))
    assert captured["answered"][0][0] == ACCESS_DENIED_TEXT
    assert captured["edited"] == []


async def test_authorized_vm_list_callback(dispatcher, bot, captured) -> None:
    await dispatcher.feed_update(bot, callback_update(ALLOWED_ID, VmListCallback().pack()))
    assert captured["edited"]
    assert "Virtual Machines" in captured["edited"][0]


async def test_authorized_server_status_callback(dispatcher, bot, captured, monkeypatch) -> None:
    from models.server_status import ServerStatus

    async def fake_status() -> ServerStatus:
        return ServerStatus(
            ram_total_bytes=62 * 1024**3,
            ram_used_bytes=31 * 1024**3,
            ram_available_bytes=31 * 1024**3,
            system_storage_total_bytes=900 * 1024**3,
            system_storage_used_bytes=374 * 1024**3,
            system_storage_free_bytes=526 * 1024**3,
            uptime_seconds=3600,
        )

    monkeypatch.setattr(dispatcher["services"].server_status, "get_status", fake_status)
    data = NavigationCallback(section=Section.SERVER_STATUS).pack()
    await dispatcher.feed_update(bot, callback_update(ALLOWED_ID, data))
    assert captured["edited"]
    assert "Server Status" in captured["edited"][0]
    assert "RAM" in captured["edited"][0]
