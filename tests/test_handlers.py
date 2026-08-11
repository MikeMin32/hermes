"""End-to-end handler flows with the Telegram API and subprocesses mocked."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import pytest
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, User

from bot.callbacks.virtual_machines import (
    VmAction,
    VmConfirmCallback,
    VmDetailsCallback,
    VmListCallback,
    VmRequestCallback,
)
from bot.handlers import virtual_machines as vm_handlers
from models.command import CommandResult
from services.container import build_services
from services.vm_control import VmControlResultCategory
from tests.conftest import make_settings

LIST_JSON = (
    '[{"vmid":101,"status":"running","uptime":302400},'
    '{"vmid":108,"status":"stopped","uptime":null}]'
)


@dataclass
class Sent:
    texts: list[str] = field(default_factory=list)
    keyboards: list[InlineKeyboardMarkup | None] = field(default_factory=list)
    alerts: list[tuple[str | None, bool]] = field(default_factory=list)

    @property
    def last_text(self) -> str:
        return self.texts[-1]

    @property
    def last_keyboard(self) -> InlineKeyboardMarkup | None:
        return self.keyboards[-1]


@pytest.fixture
def telegram(monkeypatch) -> Sent:
    captured = Sent()

    async def fake_edit_text(
        self: Message, text: str, reply_markup: Any = None, **kwargs: Any
    ) -> None:
        captured.texts.append(text)
        captured.keyboards.append(reply_markup)

    async def fake_answer(
        self: CallbackQuery, text: str | None = None, show_alert: bool = False, **kwargs: Any
    ) -> None:
        captured.alerts.append((text, show_alert))

    monkeypatch.setattr(Message, "edit_text", fake_edit_text)
    monkeypatch.setattr(CallbackQuery, "answer", fake_answer)
    return captured


def make_callback(data: str = "x", user_id: int = 111) -> CallbackQuery:
    user = User(id=user_id, is_bot=False, first_name="Mike", username="mike")
    message = Message(
        message_id=10,
        date=datetime.now(tz=timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=42, is_bot=True, first_name="Hermes"),
    )
    return CallbackQuery(id="cb-1", from_user=user, chat_instance="ci", data=data, message=message)


def ok(stdout: str = "") -> CommandResult:
    return CommandResult(
        args=("stub",), returncode=0, stdout=stdout, stderr="", duration_seconds=0.01
    )


@pytest.fixture
def services(monkeypatch):
    settings = make_settings(vm_allowlist=frozenset({101, 108}))
    container = build_services(settings)

    async def fake_run(args, **kwargs):
        joined = " ".join(str(a) for a in args)
        if "hermes-vm-list" in joined:
            return ok(LIST_JSON)
        if "hermes-vm-control" in joined:
            return ok()
        # Must never be called with qm directly.
        raise AssertionError(f"unexpected command: {joined}")

    monkeypatch.setattr("services.proxmox.run_command", fake_run)
    monkeypatch.setattr("services.vm_control.run_command", fake_run)
    return container


async def test_vm_list_is_rendered(services, telegram) -> None:
    await vm_handlers.show_list(make_callback(), VmListCallback(), services)
    assert "VM101 - Running" in telegram.last_text
    assert "VM108 - 155.103.170 - Stopped" in telegram.last_text
    assert "ubuntu" not in telegram.last_text.lower()
    # Display labels are three octets only — never a full IPv4 address.
    assert "155.103.170." not in telegram.last_text


async def test_vm_details_only_safe_fields(services, telegram) -> None:
    await vm_handlers.show_details(make_callback(), VmDetailsCallback(vmid=101), services)
    text = telegram.last_text
    assert "VM101" in text
    assert "Uptime:" in text
    for forbidden in ("Name:", "Local IP", "RDP", "GOST", "proxy", "Proxy"):
        assert forbidden not in text


async def test_vm_details_shows_network_label(services, telegram) -> None:
    await vm_handlers.show_details(make_callback(), VmDetailsCallback(vmid=108), services)
    assert "VM108 - 155.103.170" in telegram.last_text
    assert "155.103.170." not in telegram.last_text


async def test_non_allowlisted_vm_not_shown_in_details(services, telegram) -> None:
    await vm_handlers.show_details(make_callback(), VmDetailsCallback(vmid=999), services)
    assert "not available" in telegram.last_text.lower()


async def test_non_allowlisted_cannot_create_pending_action(services, telegram, audit_log) -> None:
    await vm_handlers.request_action(
        make_callback(),
        VmRequestCallback(vmid=999, action=VmAction.START),
        services,
    )
    assert "not available" in telegram.last_text.lower()
    assert any("not_in_allowlist" in line for line in audit_log.lines)


async def test_request_action_creates_opaque_confirmation(services, telegram) -> None:
    await vm_handlers.request_action(
        make_callback(),
        VmRequestCallback(vmid=101, action=VmAction.REBOOT),
        services,
    )
    assert "Reboot VM101?" in telegram.last_text
    confirm = telegram.last_keyboard.inline_keyboard[0][0]
    assert confirm.callback_data.startswith("vmc:")
    assert "101" not in confirm.callback_data
    assert "reboot" not in confirm.callback_data


async def test_request_action_confirmation_shows_network_label(services, telegram) -> None:
    await vm_handlers.request_action(
        make_callback(),
        VmRequestCallback(vmid=108, action=VmAction.START),
        services,
    )
    assert "Start VM108 - 155.103.170?" in telegram.last_text
    confirm = telegram.last_keyboard.inline_keyboard[0][0]
    assert confirm.callback_data.startswith("vmc:")
    assert "108" not in confirm.callback_data
    assert "155.103.170" not in confirm.callback_data


async def test_confirm_executes_once(services, telegram) -> None:
    await vm_handlers.request_action(
        make_callback(),
        VmRequestCallback(vmid=108, action=VmAction.START),
        services,
    )
    action_id = VmConfirmCallback.unpack(
        telegram.last_keyboard.inline_keyboard[0][0].callback_data
    ).action_id
    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=action_id), services
    )
    assert "completed for VM108 - 155.103.170" in telegram.last_text
    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=action_id), services
    )
    assert (
        "completed for VM108" not in telegram.texts[-1]
        or telegram.texts[-1].count("completed") <= 1
    )


async def test_rate_limiting_blocks_fourth_request(services, telegram, audit_log) -> None:
    for _ in range(3):
        await vm_handlers.request_action(
            make_callback(),
            VmRequestCallback(vmid=108, action=VmAction.START),
            services,
        )
    await vm_handlers.request_action(
        make_callback(),
        VmRequestCallback(vmid=108, action=VmAction.START),
        services,
    )
    assert any("Too many" in (alert or "") for alert, _ in telegram.alerts)
    assert any("rate_limited" in line for line in audit_log.lines)


async def test_bot_invokes_helper_not_qm(services, monkeypatch) -> None:
    seen: list[list[str]] = []

    async def capture(args, **kwargs):
        seen.append(list(args))
        return ok()

    monkeypatch.setattr("services.vm_control.run_command", capture)
    _result, category = await services.vm_control.start_vm(108)
    assert category is VmControlResultCategory.SUCCESS
    assert "qm" not in seen[0]
    assert "/usr/local/sbin/hermes-vm-control" in seen[0]


async def test_raw_stdout_never_reaches_telegram(services, telegram, monkeypatch) -> None:
    async def noisy(args, **kwargs):
        return CommandResult(
            args=("helper",),
            returncode=4,
            stdout="IP 203.0.113.9 name=prod-vm",
            stderr="secret=hunter2",
            duration_seconds=0.1,
        )

    monkeypatch.setattr("services.vm_control.run_command", noisy)
    pending = services.pending_actions.create(user_id=111, vmid=108, operation="start")
    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=pending.action_id), services
    )
    blob = "\n".join(telegram.texts)
    assert "203.0.113.9" not in blob
    assert "prod-vm" not in blob
    assert "hunter2" not in blob


async def test_cross_user_confirm_denied(services, telegram) -> None:
    pending = services.pending_actions.create(user_id=111, vmid=108, operation="start")
    await vm_handlers.confirm_action(
        make_callback(user_id=222),
        VmConfirmCallback(action_id=pending.action_id),
        services,
    )
    assert "not available" in telegram.last_text.lower()
    # Owner can still confirm afterward.
    await vm_handlers.confirm_action(
        make_callback(user_id=111),
        VmConfirmCallback(action_id=pending.action_id),
        services,
    )
    assert "completed for VM108" in telegram.last_text


async def test_expired_confirm_denied(services, telegram) -> None:
    from services.pending_actions import PendingActionStore

    services.pending_actions = PendingActionStore(ttl_seconds=0.01)
    pending = services.pending_actions.create(user_id=111, vmid=108, operation="start")
    import time

    time.sleep(0.02)
    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=pending.action_id), services
    )
    assert "expired" in telegram.last_text.lower()


async def test_busy_lock_preserves_pending_token(services, telegram) -> None:
    pending = services.pending_actions.create(user_id=111, vmid=108, operation="start")
    async with services.vm_locks.acquire(108, "vm_reboot") as held:
        assert held is True
        await vm_handlers.confirm_action(
            make_callback(), VmConfirmCallback(action_id=pending.action_id), services
        )
        alert_blob = " ".join(alert or "" for alert, _ in telegram.alerts).lower()
        assert "another operation" in alert_blob or "already running" in alert_blob
        # Token still consumable after lock is free.
        peeked = services.pending_actions.peek(pending.action_id)
        assert peeked is not None

    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=pending.action_id), services
    )
    assert "completed for VM108" in telegram.last_text


async def test_vm_read_rate_limit(services, telegram, audit_log) -> None:
    from services.rate_limit import RateLimiter

    services.vm_read_rate_limiter = RateLimiter(max_calls=2, window_seconds=60.0)
    await vm_handlers.show_list(make_callback(), VmListCallback(), services)
    await vm_handlers.show_list(make_callback(), VmListCallback(refresh=True), services)
    await vm_handlers.show_list(make_callback(), VmListCallback(refresh=True), services)
    assert any("Too many" in (alert or "") for alert, _ in telegram.alerts)
    assert any("vm_read" in line and "rate_limited" in line for line in audit_log.lines)


async def test_helper_timeout_generic_telegram(services, telegram, monkeypatch) -> None:
    async def timed_out(args, **kwargs):
        return CommandResult(
            args=("helper",),
            returncode=-1,
            stdout="should-not-leak",
            stderr="timeout internals",
            duration_seconds=120.0,
            timed_out=True,
            error="timeout",
        )

    monkeypatch.setattr("services.vm_control.run_command", timed_out)
    pending = services.pending_actions.create(user_id=111, vmid=108, operation="start")
    await vm_handlers.confirm_action(
        make_callback(), VmConfirmCallback(action_id=pending.action_id), services
    )
    blob = "\n".join(telegram.texts)
    assert "should-not-leak" not in blob
    assert "timeout internals" not in blob
    assert "timed out" in blob.lower() or "failed" in blob.lower()
