"""Callback data generation, parsing and size limits."""

from __future__ import annotations

import pytest
from aiogram.filters.callback_data import CallbackData

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.server_status import ServerStatusCallback
from bot.callbacks.virtual_machines import (
    VmAction,
    VmConfirmCallback,
    VmDetailsCallback,
    VmListCallback,
    VmRequestCallback,
)
from bot.keyboards.main import main_menu_keyboard
from bot.keyboards.virtual_machines import (
    vm_confirm_keyboard,
    vm_details_keyboard,
    vm_list_keyboard,
)
from models.virtual_machine import VirtualMachine

CALLBACK_DATA_LIMIT = 64


def _unpack(factory: type[CallbackData], packed: str) -> CallbackData:
    return factory.unpack(packed)


def test_vm_details_callback_round_trip() -> None:
    packed = VmDetailsCallback(vmid=108, refresh=True).pack()
    parsed = _unpack(VmDetailsCallback, packed)
    assert isinstance(parsed, VmDetailsCallback)
    assert parsed.vmid == 108
    assert parsed.refresh is True


def test_vm_request_callback_round_trip() -> None:
    packed = VmRequestCallback(vmid=108, action=VmAction.REBOOT).pack()
    parsed = _unpack(VmRequestCallback, packed)
    assert isinstance(parsed, VmRequestCallback)
    assert parsed.vmid == 108
    assert parsed.action is VmAction.REBOOT


def test_vm_confirm_callback_is_opaque() -> None:
    packed = VmConfirmCallback(action_id="abcXYZ123_opaque-id").pack()
    parsed = _unpack(VmConfirmCallback, packed)
    assert isinstance(parsed, VmConfirmCallback)
    assert parsed.action_id == "abcXYZ123_opaque-id"
    assert "reboot" not in packed
    assert "108" not in packed


def test_navigation_callback_round_trip() -> None:
    for section in Section:
        parsed = _unpack(NavigationCallback, NavigationCallback(section=section).pack())
        assert isinstance(parsed, NavigationCallback)
        assert parsed.section is section


def test_section_enum_has_no_proxy_manager() -> None:
    assert list(Section) == [
        Section.MAIN,
        Section.SERVER_STATUS,
        Section.VIRTUAL_MACHINES,
        Section.EXPIRATIONS,
    ]
    assert not hasattr(Section, "PROXY_MANAGER")


def test_malformed_callback_data_is_rejected() -> None:
    with pytest.raises(ValueError):
        VmDetailsCallback.unpack("vmd:not-a-number:0")


def test_unknown_action_is_rejected() -> None:
    with pytest.raises(ValueError):
        VmRequestCallback.unpack("vmr:108:destroy")


def test_injection_attempt_in_callback_data_is_rejected() -> None:
    with pytest.raises(ValueError):
        VmRequestCallback.unpack("vmr:108; rm -rf /:start")


def test_all_actions_require_confirmation() -> None:
    for action in VmAction:
        assert action.requires_confirmation is True


def test_callback_payloads_fit_telegram_limit() -> None:
    from bot.callbacks.expirations import (
        ExpConfirmCallback,
        ExpItemCallback,
        ExpPageCallback,
        ExpSoonCallback,
        ExpTypeCallback,
    )
    from models.expiration import ItemType

    payloads = [
        VmListCallback(refresh=True).pack(),
        VmDetailsCallback(vmid=999999, refresh=True).pack(),
        ServerStatusCallback(refresh=True).pack(),
        NavigationCallback(section=Section.SERVER_STATUS).pack(),
        NavigationCallback(section=Section.VIRTUAL_MACHINES).pack(),
        NavigationCallback(section=Section.EXPIRATIONS).pack(),
        VmConfirmCallback(action_id="A" * 32).pack(),
        ExpConfirmCallback(action_id="B" * 24).pack(),
        ExpItemCallback(item_id=999999).pack(),
        ExpTypeCallback(item_type=ItemType.SUBSCRIPTION, page=99).pack(),
        ExpSoonCallback(type_code="subscription", page=99).pack(),
        ExpPageCallback(session_id="C" * 16, page=99).pack(),
    ]
    payloads.extend(VmRequestCallback(vmid=999999, action=action).pack() for action in VmAction)
    for payload in payloads:
        assert len(payload.encode()) <= CALLBACK_DATA_LIMIT, payload


def test_main_menu_has_virtual_machines_and_expirations() -> None:
    texts = [b.text for row in main_menu_keyboard().inline_keyboard for b in row]
    assert texts == ["📊 Server Status", "🖥 Virtual Machines", "⏳ Expirations"]


def test_server_status_callback_round_trip() -> None:
    packed = ServerStatusCallback(refresh=True).pack()
    parsed = _unpack(ServerStatusCallback, packed)
    assert isinstance(parsed, ServerStatusCallback)
    assert parsed.refresh is True


def test_vm_list_keyboard_labels() -> None:
    machines = [
        VirtualMachine(vmid=101, status="running"),
        VirtualMachine(vmid=108, status="stopped"),
    ]
    texts = [b.text for row in vm_list_keyboard(machines).inline_keyboard for b in row]
    assert "🟢 VM101 - Running" in texts
    assert "🔴 VM108 - 155.103.170 - Stopped" in texts


def test_details_keyboard_requests_not_executes() -> None:
    running = VirtualMachine(vmid=101, status="running")
    for row in vm_details_keyboard(running).inline_keyboard:
        for button in row:
            data = button.callback_data or ""
            if "Shutdown" in button.text or "Reboot" in button.text:
                assert data.startswith("vmr:")
                assert not data.startswith("vmc:")


def test_confirm_keyboard_uses_opaque_id_only() -> None:
    keyboard = vm_confirm_keyboard("opaque-action-id-xyz", 107)
    confirm = keyboard.inline_keyboard[0][0]
    assert confirm.callback_data is not None
    assert confirm.callback_data.startswith("vmc:")
    unpacked = VmConfirmCallback.unpack(confirm.callback_data)
    assert unpacked.action_id == "opaque-action-id-xyz"
    assert "107" not in confirm.callback_data
    assert "reboot" not in confirm.callback_data.lower()
