"""Server Status: parsing, formatting, handlers, and safety invariants."""

from __future__ import annotations

import ast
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
from models.server_status import ServerStatus
from services.container import build_services
from services.rate_limit import RateLimiter
from services.server_status import (
    ServerStatusError,
    ServerStatusService,
    parse_meminfo,
    parse_uptime,
    ram_used_bytes,
)
from tests.conftest import make_settings
from utils.formatters import format_bytes_as_gb, format_uptime

ROOT = Path(__file__).resolve().parent.parent

MEMINFO_SAMPLE = """\
MemTotal:       65220608 kB
MemFree:         1234567 kB
MemAvailable:   32288240 kB
Buffers:          100000 kB
Cached:         20000000 kB
"""

# 65220608 KiB ≈ 62.2 GiB; 32288240 KiB ≈ 30.8 GiB; used ≈ 31.4 GiB
EXPECTED_RAM_TOTAL = 65220608 * 1024
EXPECTED_RAM_AVAILABLE = 32288240 * 1024
EXPECTED_RAM_USED = EXPECTED_RAM_TOTAL - EXPECTED_RAM_AVAILABLE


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
) -> ServerStatusService:
    meminfo_path = tmp_path / "meminfo"
    uptime_path = tmp_path / "uptime"
    if meminfo is not None:
        meminfo_path.write_text(meminfo, encoding="utf-8")
    uptime_path.write_text(uptime, encoding="utf-8")
    return ServerStatusService(
        meminfo_path=meminfo_path if meminfo is not None else tmp_path / "missing-meminfo",
        uptime_path=uptime_path,
        root_path=str(tmp_path),
    )


# ---------------------------------------------------------------- parsing


def test_parse_meminfo_uses_mem_available() -> None:
    total, available = parse_meminfo(MEMINFO_SAMPLE)
    assert total == EXPECTED_RAM_TOTAL
    assert available == EXPECTED_RAM_AVAILABLE
    # MemFree must not be used as "free".
    assert available != 1234567 * 1024


def test_ram_used_is_total_minus_available() -> None:
    total, available = parse_meminfo(MEMINFO_SAMPLE)
    assert ram_used_bytes(total, available) == EXPECTED_RAM_USED


def test_parse_meminfo_caps_available_above_total() -> None:
    text = "MemTotal: 1000 kB\nMemAvailable: 2000 kB\n"
    total, available = parse_meminfo(text)
    assert total == 1000 * 1024
    assert available == total


@pytest.mark.parametrize(
    "text",
    [
        "",
        "MemTotal: 1000 kB\n",
        "MemAvailable: 500 kB\n",
        "MemTotal: not-a-number kB\nMemAvailable: 500 kB\n",
        "MemTotal: -1 kB\nMemAvailable: 500 kB\n",
        "MemTotal: 0 kB\nMemAvailable: 0 kB\n",
    ],
)
def test_parse_meminfo_rejects_missing_or_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        parse_meminfo(text)


def test_parse_uptime() -> None:
    assert parse_uptime("5025600.12 12345.67\n") == 5025600
    assert parse_uptime("3661.9") == 3661
    assert parse_uptime("45.0") == 45


@pytest.mark.parametrize("text", ["", "not-a-number", "-1.0 0.0"])
def test_parse_uptime_rejects_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        parse_uptime(text)


# ---------------------------------------------------------------- formatting


def test_format_bytes_as_gb_rounding() -> None:
    assert format_bytes_as_gb(EXPECTED_RAM_USED) == "31.4 GB"
    assert format_bytes_as_gb(EXPECTED_RAM_AVAILABLE) == "30.8 GB"
    assert format_bytes_as_gb(EXPECTED_RAM_TOTAL) == "62.2 GB"
    assert format_bytes_as_gb(374 * 1024**3) == "374 GB"
    assert format_bytes_as_gb(900 * 1024**3) == "900 GB"
    assert format_bytes_as_gb(None) == "—"


def test_format_uptime_minutes_hours_days() -> None:
    assert format_uptime(45) == "45s"
    assert format_uptime(14 * 60) == "14m"
    assert format_uptime(4 * 3600 + 32 * 60) == "4h 32m"
    assert format_uptime(3 * 86400 + 7 * 3600) == "3d 7h"
    assert format_uptime(58 * 86400 + 4 * 3600) == "58d 4h"


def test_render_server_status_layout() -> None:
    status = ServerStatus(
        ram_total_bytes=EXPECTED_RAM_TOTAL,
        ram_used_bytes=EXPECTED_RAM_USED,
        ram_available_bytes=EXPECTED_RAM_AVAILABLE,
        disk_total_bytes=900 * 1024**3,
        disk_used_bytes=374 * 1024**3,
        disk_free_bytes=526 * 1024**3,
        uptime_seconds=58 * 86400 + 4 * 3600,
    )
    text = render_server_status(status)
    assert text.startswith("📊 <b>Server Status</b>")
    assert "🧠 <b>RAM</b>" in text
    assert "Used: 31.4 GB" in text
    assert "Free: 30.8 GB" in text
    assert "Total: 62.2 GB" in text
    assert "💾 <b>Disk</b>" in text
    assert "Used: 374 GB" in text
    assert "Free: 526 GB" in text
    assert "Total: 900 GB" in text
    assert "⏱ <b>Uptime</b>" in text
    assert "58d 4h" in text


def test_render_partial_failure_shows_unavailable() -> None:
    status = ServerStatus(
        disk_total_bytes=100 * 1024**3,
        disk_used_bytes=40 * 1024**3,
        disk_free_bytes=60 * 1024**3,
        uptime_seconds=3600,
    )
    text = render_server_status(status)
    assert "🧠 <b>RAM</b>\nUnavailable" in text
    assert "Used: 40.0 GB" in text
    assert "1h 0m" in text


# ---------------------------------------------------------------- service


async def test_service_collects_ram_disk_uptime(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    usage = _disk_usage(900 * 1024**3, 374 * 1024**3, 526 * 1024**3)
    with patch("services.server_status.shutil.disk_usage", return_value=usage):
        status = await service.get_status()
    assert status.ram_total_bytes == EXPECTED_RAM_TOTAL
    assert status.ram_available_bytes == EXPECTED_RAM_AVAILABLE
    assert status.ram_used_bytes == EXPECTED_RAM_USED
    assert status.disk_total_bytes == 900 * 1024**3
    assert status.uptime_seconds == 5025600


async def test_service_degrades_when_meminfo_missing(tmp_path: Path) -> None:
    service = make_service(tmp_path, meminfo=None)
    with patch(
        "services.server_status.shutil.disk_usage",
        return_value=_disk_usage(100, 40, 60),
    ):
        status = await service.get_status()
    assert not status.has_ram
    assert status.has_disk
    assert status.has_uptime


async def test_service_raises_when_all_sources_fail(tmp_path: Path) -> None:
    service = ServerStatusService(
        meminfo_path=tmp_path / "missing-mem",
        uptime_path=tmp_path / "missing-up",
        root_path=str(tmp_path / "missing-root"),
    )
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
        meminfo_path=meminfo_path,
        uptime_path=uptime_path,
        root_path=str(tmp_path),
    )
    monkeypatch.setattr(
        "services.server_status.shutil.disk_usage",
        lambda path: _disk_usage(900 * 1024**3, 374 * 1024**3, 526 * 1024**3),
    )
    return container


async def test_authorized_open_renders_status(services, telegram) -> None:
    await status_handlers.open_section(make_callback(), services)
    assert "Server Status" in telegram.last_text
    assert "31.4 GB" in telegram.last_text
    assert "374 GB" in telegram.last_text
    assert "58d 4h" in telegram.last_text


async def test_refresh_edits_message_and_toasts(services, telegram) -> None:
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    assert any(alert == "Refreshing…" for alert, _ in telegram.alerts)
    assert "Server Status" in telegram.last_text
    keyboard = telegram.keyboards[-1]
    assert keyboard is not None
    texts = [b.text for row in keyboard.inline_keyboard for b in row]
    assert texts == ["🔄 Refresh", "⬅️ Back"]


async def test_status_read_rate_limit(services, telegram, audit_log) -> None:
    services.status_read_rate_limiter = RateLimiter(max_calls=2, window_seconds=60.0)
    await status_handlers.open_section(make_callback(), services)
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    await status_handlers.show_status(make_callback(), ServerStatusCallback(refresh=True), services)
    assert any("Too many" in (alert or "") for alert, _ in telegram.alerts)
    assert any("server_status_read" in line and "rate_limited" in line for line in audit_log.lines)


async def test_generic_error_hides_internals(services, telegram, monkeypatch) -> None:
    async def boom() -> ServerStatus:
        raise ServerStatusError("Unable to read server status.")

    monkeypatch.setattr(services.server_status, "get_status", boom)
    await status_handlers.open_section(make_callback(), services)
    assert telegram.last_text == "⚠️ Unable to read server status."
    assert "/proc" not in telegram.last_text
    assert "Traceback" not in telegram.last_text
    assert "meminfo" not in telegram.last_text


async def test_unexpected_exception_is_generic(services, telegram, monkeypatch) -> None:
    async def boom() -> ServerStatus:
        raise RuntimeError("/proc/meminfo permission denied at /secret/path")

    monkeypatch.setattr(services.server_status, "get_status", boom)
    await status_handlers.open_section(make_callback(), services)
    assert telegram.last_text == "⚠️ Unable to read server status."
    assert "/proc" not in telegram.last_text
    assert "/secret" not in telegram.last_text
    assert "permission" not in telegram.last_text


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
    refresh = server_status_keyboard().inline_keyboard[0][0].callback_data
    assert refresh == ServerStatusCallback(refresh=True).pack()


def test_server_status_module_has_no_subprocess_or_shell() -> None:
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
                "run",
                "Popen",
                "check_output",
                "call",
            }:
                pytest.fail(f"forbidden call: {func.attr}")
    for forbidden in ("subprocess", "os.system", "shell=True", "sudo", "pvesh", " qm"):
        assert forbidden not in source
