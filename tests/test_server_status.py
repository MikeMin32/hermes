"""Server Status: parsing, formatting, handlers, and safety invariants."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, User

from bot.callbacks.common import NavigationCallback, Section
from bot.callbacks.server_status import ServerStatusCallback
from bot.filters.authorization import ACCESS_DENIED_TEXT, AuthorizationMiddleware
from bot.handlers import server_status as status_handlers
from bot.keyboards.main import main_menu_keyboard
from bot.keyboards.server_status import server_status_keyboard
from bot.views.server_status import render_server_status
from models.command import CommandResult
from models.server_status import ServerStatus
from services.container import build_services
from services.rate_limit import RateLimiter
from services.server_status import (
    ServerStatusError,
    ServerStatusService,
    parse_meminfo,
    parse_storage_helper_json,
    parse_uptime,
    ram_used_bytes,
)
from tests.conftest import make_settings
from utils.formatters import format_bytes_as_gb, format_uptime, format_usage_percent

ROOT = Path(__file__).resolve().parent.parent

MEMINFO_SAMPLE = """\
MemTotal:       65220608 kB
MemFree:         1234567 kB
MemAvailable:   32288240 kB
Buffers:          100000 kB
Cached:         20000000 kB
"""

EXPECTED_RAM_TOTAL = 65220608 * 1024
EXPECTED_RAM_AVAILABLE = 32288240 * 1024
EXPECTED_RAM_USED = EXPECTED_RAM_TOTAL - EXPECTED_RAM_AVAILABLE

VM_STORAGE_TOTAL = 852873048064
VM_STORAGE_USAGE = 37.15
VM_STORAGE_USED = int(VM_STORAGE_TOTAL * VM_STORAGE_USAGE / 100.0)
VM_STORAGE_FREE = VM_STORAGE_TOTAL - VM_STORAGE_USED
PHYSICAL_TOTAL = 999653638144

STORAGE_HELPER_JSON = json.dumps(
    {
        "vm_storage": {
            "total_bytes": VM_STORAGE_TOTAL,
            "used_bytes": VM_STORAGE_USED,
            "free_bytes": VM_STORAGE_FREE,
            "usage_percent": VM_STORAGE_USAGE,
        },
        "physical_storage_total_bytes": PHYSICAL_TOTAL,
    }
)


@dataclass
class Sent:
    texts: list[str] = field(default_factory=list)
    keyboards: list[InlineKeyboardMarkup | None] = field(default_factory=list)
    alerts: list[tuple[str | None, bool]] = field(default_factory=list)

    @property
    def last_text(self) -> str:
        return self.texts[-1]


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


def _disk_usage(total: int, used: int, free: int) -> Any:
    return type("Usage", (), {"total": total, "used": used, "free": free})()


def make_service(
    tmp_path: Path,
    *,
    meminfo: str | None = MEMINFO_SAMPLE,
    uptime: str = "5025600.12",
    settings=None,
) -> ServerStatusService:
    meminfo_path = tmp_path / "meminfo"
    uptime_path = tmp_path / "uptime"
    if meminfo is not None:
        meminfo_path.write_text(meminfo, encoding="utf-8")
    uptime_path.write_text(uptime, encoding="utf-8")
    return ServerStatusService(
        settings or make_settings(database_path=tmp_path / "hermes.db"),
        meminfo_path=meminfo_path if meminfo is not None else tmp_path / "missing-meminfo",
        uptime_path=uptime_path,
        root_path=str(tmp_path),
    )


def _ok_helper(stdout: str = STORAGE_HELPER_JSON) -> CommandResult:
    return CommandResult(
        args=("hermes-storage-status",),
        returncode=0,
        stdout=stdout,
        stderr="",
        duration_seconds=0.01,
    )


# ---------------------------------------------------------------- parsing


def test_parse_meminfo_uses_mem_available() -> None:
    total, available = parse_meminfo(MEMINFO_SAMPLE)
    assert total == EXPECTED_RAM_TOTAL
    assert available == EXPECTED_RAM_AVAILABLE
    assert available != 1234567 * 1024


def test_ram_used_is_total_minus_available() -> None:
    total, available = parse_meminfo(MEMINFO_SAMPLE)
    assert ram_used_bytes(total, available) == EXPECTED_RAM_USED


def test_parse_uptime() -> None:
    assert parse_uptime("5025600.12 12345.67\n") == 5025600


def test_parse_storage_helper_json_success() -> None:
    vm, physical = parse_storage_helper_json(STORAGE_HELPER_JSON)
    assert vm == (VM_STORAGE_TOTAL, VM_STORAGE_USED, VM_STORAGE_FREE, VM_STORAGE_USAGE)
    assert physical == PHYSICAL_TOTAL


def test_parse_storage_helper_data_percent_bounds() -> None:
    zero = {
        "vm_storage": {
            "total_bytes": 1000,
            "used_bytes": 0,
            "free_bytes": 1000,
            "usage_percent": 0,
        },
        "physical_storage_total_bytes": 2000,
    }
    vm, _ = parse_storage_helper_json(json.dumps(zero))
    assert vm == (1000, 0, 1000, 0.0)

    full = {
        "vm_storage": {
            "total_bytes": 1000,
            "used_bytes": 1000,
            "free_bytes": 0,
            "usage_percent": 100,
        },
        "physical_storage_total_bytes": 2000,
    }
    vm, _ = parse_storage_helper_json(json.dumps(full))
    assert vm == (1000, 1000, 0, 100.0)


@pytest.mark.parametrize(
    "payload",
    [
        "{",
        "[]",
        "{}",
        json.dumps({"vm_storage": "x"}),
        json.dumps(
            {
                "vm_storage": {
                    "total_bytes": 1000,
                    "used_bytes": 100,
                    "free_bytes": 100,
                    "usage_percent": 10,
                }
            }
        ),
        json.dumps(
            {
                "vm_storage": {
                    "total_bytes": 1000,
                    "used_bytes": 2000,
                    "free_bytes": 0,
                    "usage_percent": 10,
                },
                "physical_storage_total_bytes": 1,
            }
        ),
        json.dumps(
            {
                "vm_storage": {
                    "total_bytes": 1000,
                    "used_bytes": 100,
                    "free_bytes": 900,
                    "usage_percent": -1,
                },
                "physical_storage_total_bytes": 1,
            }
        ),
        json.dumps(
            {
                "vm_storage": {
                    "total_bytes": 1000,
                    "used_bytes": 100,
                    "free_bytes": 900,
                    "usage_percent": 100.1,
                },
                "physical_storage_total_bytes": 1,
            }
        ),
        "x" * 20_000,
    ],
)
def test_parse_storage_helper_json_rejects_bad_payloads(payload: str) -> None:
    with pytest.raises(ValueError):
        parse_storage_helper_json(payload)


# ---------------------------------------------------------------- formatting


def test_format_usage_percent() -> None:
    assert format_usage_percent(37.15) == "37.2%"
    assert format_usage_percent(0) == "0.0%"
    assert format_usage_percent(100) == "100.0%"
    assert format_usage_percent(None) == "—"
    assert format_usage_percent(-1) == "—"
    assert format_usage_percent(101) == "—"


def test_render_server_status_layout() -> None:
    status = ServerStatus(
        ram_total_bytes=EXPECTED_RAM_TOTAL,
        ram_used_bytes=EXPECTED_RAM_USED,
        ram_available_bytes=EXPECTED_RAM_AVAILABLE,
        system_storage_total_bytes=int(93.9 * 1024**3),
        system_storage_used_bytes=int(24.9 * 1024**3),
        system_storage_free_bytes=int(64.2 * 1024**3),
        vm_storage_total_bytes=VM_STORAGE_TOTAL,
        vm_storage_used_bytes=VM_STORAGE_USED,
        vm_storage_free_bytes=VM_STORAGE_FREE,
        vm_storage_usage_percent=VM_STORAGE_USAGE,
        physical_storage_total_bytes=PHYSICAL_TOTAL,
        uptime_seconds=58 * 86400 + 4 * 3600,
    )
    text = render_server_status(status)
    assert "💾 <b>System Storage</b>" in text
    assert "🗄 <b>VM Storage</b>" in text
    assert "💽 <b>Physical Storage</b>" in text
    assert "Usage: 37.2%" in text
    assert "💾 <b>Disk</b>" not in text
    assert "nvme" not in text.lower()
    assert "/dev/" not in text
    assert "pve" not in text.lower()


def test_render_partial_failure_shows_unavailable() -> None:
    status = ServerStatus(
        system_storage_total_bytes=100 * 1024**3,
        system_storage_used_bytes=40 * 1024**3,
        system_storage_free_bytes=60 * 1024**3,
        uptime_seconds=3600,
    )
    text = render_server_status(status)
    assert "🧠 <b>RAM</b>\nUnavailable" in text
    assert "🗄 <b>VM Storage</b>\nUnavailable" in text
    assert "💽 <b>Physical Storage</b>\nUnavailable" in text
    assert "Used: 40.0 GB" in text


# ---------------------------------------------------------------- service


async def test_service_collects_local_and_helper_metrics(tmp_path: Path, monkeypatch) -> None:
    service = make_service(tmp_path)
    usage = _disk_usage(900 * 1024**3, 374 * 1024**3, 526 * 1024**3)

    async def fake_run(args, **kwargs):
        assert args[-1].endswith("hermes-storage-status")
        assert "lvs" not in args
        return _ok_helper()

    monkeypatch.setattr("services.server_status.run_command", fake_run)
    with patch("services.server_status.shutil.disk_usage", return_value=usage):
        status = await service.get_status()
    assert status.ram_total_bytes == EXPECTED_RAM_TOTAL
    assert status.system_storage_total_bytes == 900 * 1024**3
    assert status.vm_storage_total_bytes == VM_STORAGE_TOTAL
    assert status.vm_storage_usage_percent == VM_STORAGE_USAGE
    assert status.physical_storage_total_bytes == PHYSICAL_TOTAL
    assert status.uptime_seconds == 5025600


async def test_service_degrades_when_storage_helper_fails(tmp_path: Path, monkeypatch) -> None:
    service = make_service(tmp_path)

    async def failing(args, **kwargs):
        return CommandResult(
            args=("helper",),
            returncode=4,
            stdout="",
            stderr="fail",
            duration_seconds=0.01,
        )

    monkeypatch.setattr("services.server_status.run_command", failing)
    with patch(
        "services.server_status.shutil.disk_usage",
        return_value=_disk_usage(100, 40, 60),
    ):
        status = await service.get_status()
    assert status.has_ram
    assert status.has_system_storage
    assert status.has_uptime
    assert not status.has_vm_storage
    assert not status.has_physical_storage


async def test_service_degrades_on_helper_timeout(tmp_path: Path, monkeypatch) -> None:
    service = make_service(tmp_path)

    async def timed_out(args, **kwargs):
        return CommandResult(
            args=("helper",),
            returncode=-1,
            stdout="",
            stderr="timeout",
            duration_seconds=30.0,
            timed_out=True,
            error="timeout",
        )

    monkeypatch.setattr("services.server_status.run_command", timed_out)
    with patch(
        "services.server_status.shutil.disk_usage",
        return_value=_disk_usage(100, 40, 60),
    ):
        status = await service.get_status()
    assert status.has_system_storage
    assert not status.has_vm_storage


async def test_service_degrades_on_malformed_helper_json(tmp_path: Path, monkeypatch) -> None:
    service = make_service(tmp_path)

    async def bad_json(args, **kwargs):
        return _ok_helper("{not-json")

    monkeypatch.setattr("services.server_status.run_command", bad_json)
    with patch(
        "services.server_status.shutil.disk_usage",
        return_value=_disk_usage(100, 40, 60),
    ):
        status = await service.get_status()
    assert status.has_ram
    assert not status.has_vm_storage


async def test_service_raises_when_all_sources_fail(tmp_path: Path, monkeypatch) -> None:
    service = ServerStatusService(
        make_settings(database_path=tmp_path / "hermes.db"),
        meminfo_path=tmp_path / "missing-mem",
        uptime_path=tmp_path / "missing-up",
        root_path=str(tmp_path / "missing-root"),
    )

    async def failing(args, **kwargs):
        return CommandResult(
            args=("helper",),
            returncode=127,
            stdout="",
            stderr="missing",
            duration_seconds=0.01,
            executable_missing=True,
            error="executable_not_found",
        )

    monkeypatch.setattr("services.server_status.run_command", failing)
    with pytest.raises(ServerStatusError):
        await service.get_status()


# ---------------------------------------------------------------- handlers / auth


@pytest.fixture
def services(tmp_path: Path, monkeypatch):
    settings = make_settings(database_path=tmp_path / "hermes.db")
    container = build_services(settings)
    meminfo_path = tmp_path / "meminfo"
    uptime_path = tmp_path / "uptime"
    meminfo_path.write_text(MEMINFO_SAMPLE, encoding="utf-8")
    uptime_path.write_text("5025600.12\n", encoding="utf-8")
    container.server_status = ServerStatusService(
        settings,
        meminfo_path=meminfo_path,
        uptime_path=uptime_path,
        root_path=str(tmp_path),
    )
    monkeypatch.setattr(
        "services.server_status.shutil.disk_usage",
        lambda path: _disk_usage(int(93.9 * 1024**3), int(24.9 * 1024**3), int(64.2 * 1024**3)),
    )

    async def fake_run(args, **kwargs):
        return _ok_helper()

    monkeypatch.setattr("services.server_status.run_command", fake_run)
    return container


async def test_authorized_open_renders_status(services, telegram) -> None:
    await status_handlers.open_section(make_callback(), services)
    assert "Server Status" in telegram.last_text
    assert "System Storage" in telegram.last_text
    assert "VM Storage" in telegram.last_text
    assert "Physical Storage" in telegram.last_text
    assert "Usage: 37.2%" in telegram.last_text
    assert "58d 4h" in telegram.last_text


async def test_refresh_edits_message_and_toasts(services, telegram) -> None:
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    assert any(alert == "Refreshing…" for alert, _ in telegram.alerts)
    assert "Server Status" in telegram.last_text


async def test_status_read_rate_limit(services, telegram, audit_log) -> None:
    services.status_read_rate_limiter = RateLimiter(max_calls=2, window_seconds=60.0)
    await status_handlers.open_section(make_callback(), services)
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    assert any("Too many" in (alert or "") for alert, _ in telegram.alerts)


async def test_generic_error_hides_internals(services, telegram, monkeypatch) -> None:
    async def boom() -> ServerStatus:
        raise ServerStatusError("Unable to read server status.")

    monkeypatch.setattr(services.server_status, "get_status", boom)
    await status_handlers.open_section(make_callback(), services)
    assert telegram.last_text == "⚠️ Unable to read server status."


async def test_no_sensitive_system_info_in_status_page(services, telegram) -> None:
    await status_handlers.open_section(make_callback(), services)
    blob = telegram.last_text.lower()
    for forbidden in (
        "hostname",
        "kernel",
        "/proc",
        "meminfo",
        "10.0.",
        "192.168.",
        "ubuntu",
        "proxmox",
        "root@",
        "username",
        "lvm",
        "mapper",
        "nvme",
        "/dev/",
        "pve/data",
        "snapshot",
        "serial",
    ):
        assert forbidden not in blob


async def test_unauthorized_server_status_callback_blocked(monkeypatch) -> None:
    settings = make_settings()
    middleware = AuthorizationMiddleware(settings)
    captured: list[tuple[str | None, bool]] = []

    async def fake_answer(
        self: CallbackQuery, text: str | None = None, show_alert: bool = False, **kwargs: Any
    ) -> None:
        captured.append((text, show_alert))

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer)
    user = User(id=999, is_bot=False, first_name="Nope")
    message = Message(
        message_id=1,
        date=datetime.now(tz=timezone.utc),
        chat=Chat(id=999, type="private"),
        from_user=user,
    )
    callback = CallbackQuery(
        id="cb-deny",
        from_user=user,
        chat_instance="ci",
        data=NavigationCallback(section=Section.SERVER_STATUS).pack(),
        message=message,
    )

    async def handler(event: Any, data: dict[str, Any]) -> str:
        raise AssertionError("handler must not run for an unauthorized user")

    result = await middleware(handler, callback, {})
    assert result is None
    assert captured == [(ACCESS_DENIED_TEXT, True)]


def test_main_menu_puts_server_status_first() -> None:
    texts = [b.text for row in main_menu_keyboard().inline_keyboard for b in row]
    assert texts[0] == "📊 Server Status"


def test_server_status_keyboard_buttons() -> None:
    texts = [b.text for row in server_status_keyboard().inline_keyboard for b in row]
    assert texts == ["🔄 Refresh", "⬅️ Back"]


def test_server_status_module_has_no_direct_lvm_or_shell() -> None:
    path = ROOT / "services" / "server_status.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"system", "popen", "eval", "exec"}:
                pytest.fail(f"forbidden call: {func.id}")
            if isinstance(func, ast.Attribute) and func.attr in {
                "system",
                "popen",
                "Popen",
                "check_output",
                "call",
            }:
                pytest.fail(f"forbidden call: {func.attr}")
    for forbidden in (
        "import subprocess",
        "os.system",
        "shell=True",
        "/usr/sbin/lvs",
        "/usr/sbin/pvs",
        "/usr/sbin/vgs",
        "pvesh",
        " qm",
    ):
        assert forbidden not in source
    assert "from utils.subprocess import" in source
    assert "run_command" in source
    assert "hermes-storage-status" in source


def test_handlers_do_not_invoke_lvm() -> None:
    source = (ROOT / "bot" / "handlers" / "server_status.py").read_text(encoding="utf-8")
    for forbidden in ("lvs", "pvs", "vgs", "subprocess", "os.system", "shell=True"):
        assert forbidden not in source


def test_format_bytes_as_gb_rounding() -> None:
    assert format_bytes_as_gb(EXPECTED_RAM_USED) == "31.4 GB"
    assert format_bytes_as_gb(374 * 1024**3) == "374 GB"
    assert format_uptime(58 * 86400 + 4 * 3600) == "58d 4h"
