"""Secret redaction and Telegram output truncation."""

from __future__ import annotations

import logging

import pytest

from utils.formatters import (
    TELEGRAM_MESSAGE_LIMIT,
    VM_NETWORK_LABELS,
    escape,
    format_output_block,
    format_uptime,
    format_vm_label,
    format_vm_status_line,
    optional,
    truncate,
)
from utils.logging import SanitizingFormatter, log_action, setup_logging
from utils.sanitization import REDACTED, sanitize, sanitize_args, sanitize_mapping, summarize_error

# --------------------------------------------------------------- credentials


def test_removes_credentials_from_a_proxy_url() -> None:
    cleaned = sanitize("http://proxyuser:sup3rs3cret@proxy.example.com:8080")
    assert "sup3rs3cret" not in cleaned
    assert "proxyuser" not in cleaned
    assert "proxy.example.com:8080" in cleaned


@pytest.mark.parametrize("scheme", ["http", "https", "socks5", "socks5h"])
def test_removes_credentials_from_every_proxy_scheme(scheme) -> None:
    cleaned = sanitize(f"{scheme}://user:pass123@1.2.3.4:9999")
    assert "pass123" not in cleaned
    assert REDACTED in cleaned


def test_removes_credentials_without_a_scheme() -> None:
    cleaned = sanitize("proxy is mobileuser:hunter2@109.229.219.69:8000")
    assert "hunter2" not in cleaned
    assert "109.229.219.69:8000" in cleaned


def test_redacts_a_telegram_bot_token() -> None:
    cleaned = sanitize("BOT_TOKEN=123456789:AAHqwertyuiopasdfghjklzxcvbnm1234567")
    assert "AAHqwertyuiopasdfghjklzxcvbnm1234567" not in cleaned
    assert REDACTED in cleaned


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2",
        "PASSWORD: hunter2",
        'proxy_password="hunter2"',
        "api_key=abc123def456",
        "secret: hunter2",
        "token=abc123def456",
        "authorization: Bearer_hunter2",
    ],
)
def test_redacts_secret_assignments(text) -> None:
    cleaned = sanitize(text)
    assert "hunter2" not in cleaned
    assert "abc123def456" not in cleaned
    assert REDACTED in cleaned


def test_redacts_secret_command_line_flags() -> None:
    cleaned = sanitize("mycmd --password hunter2 --other keep")
    assert "hunter2" not in cleaned
    assert "keep" in cleaned


def test_keeps_harmless_text_intact() -> None:
    text = "Rotating proxy for VM107, new IP 109.229.220.14"
    assert sanitize(text) == text


def test_handles_empty_input() -> None:
    assert sanitize("") == ""
    assert sanitize(None) == ""


def test_sanitize_args_is_element_wise() -> None:
    args = sanitize_args(["curl", "--proxy", "http://u:p@host:1", "https://example.com"])
    assert args[0] == "curl"
    assert "u:p@" not in args[2]
    assert args[3] == "https://example.com"


def test_sanitize_mapping_redacts_by_key_name() -> None:
    cleaned = sanitize_mapping({"PROXY_PASSWORD": "hunter2", "VMID": 108, "host": "example.com"})
    assert cleaned["PROXY_PASSWORD"] == REDACTED
    assert cleaned["VMID"] == 108
    assert cleaned["host"] == "example.com"


def test_summarize_error_returns_the_meaningful_last_line() -> None:
    stderr = (
        "Traceback (most recent call last):\n"
        '  File "/usr/local/sbin/hermes-vm-control", line 42, in main\n'
        "    raise RuntimeError('Operation rejected')\n"
        "RuntimeError: Operation rejected\n"
    )
    summary = summarize_error(stderr)
    assert summary == "RuntimeError: Operation rejected"
    assert "\n" not in summary


def test_summarize_error_sanitizes_and_truncates() -> None:
    summary = summarize_error("failed via http://u:hunter2@host:8080", limit=200)
    assert "hunter2" not in summary

    long_summary = summarize_error("x" * 500, limit=100)
    assert len(long_summary) <= 100


def test_summarize_error_handles_empty_input() -> None:
    assert summarize_error("") == ""
    assert summarize_error(None) == ""
    assert summarize_error("   \n  \n") == ""


# ------------------------------------------------------------------- logging


def test_log_formatter_redacts_secrets() -> None:
    formatter = SanitizingFormatter("%(message)s")
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="connecting to %s",
        args=("http://user:hunter2@proxy:8080",),
        exc_info=None,
    )
    rendered = formatter.format(record)
    assert "hunter2" not in rendered
    assert REDACTED in rendered


def test_audit_line_contains_the_required_fields(audit_log) -> None:
    log_action(
        user_id=123456789,
        username="mike",
        action="vm_reboot",
        vmid=108,
        result="success",
        duration_seconds=2.41,
    )
    line = audit_log.lines[-1]
    assert "user_id=123456789" in line
    assert "username=mike" in line
    assert "action=vm_reboot" in line
    assert "vmid=108" in line
    assert "result=success" in line
    assert "duration=2.41s" in line


def test_audit_line_handles_a_missing_username(audit_log) -> None:
    log_action(user_id=1, username=None, action="vm_start", vmid=101, result="failure")
    line = audit_log.lines[-1]
    assert "username=-" in line
    assert "result=failure" in line


def test_audit_line_sanitizes_the_error_summary(audit_log) -> None:
    log_action(
        user_id=1,
        username="mike",
        action="vm_reboot",
        vmid=107,
        result="command_failed",
        request_id="abc123",
        error="failed for http://u:hunter2@proxy:8080",
    )
    assert "hunter2" not in audit_log.lines[-1]
    assert "request_id=abc123" in audit_log.lines[-1]


def test_audit_line_drops_sensitive_extra_keys(audit_log) -> None:
    log_action(
        user_id=1,
        username="mike",
        action="vm_start",
        vmid=1,
        result="success",
        stdout="SECRET_STDOUT",
        stderr="SECRET_STDERR",
        ip="10.0.0.5",
        name="prod-vm",
    )
    line = audit_log.lines[-1]
    assert "SECRET_STDOUT" not in line
    assert "SECRET_STDERR" not in line
    assert "10.0.0.5" not in line
    assert "prod-vm" not in line


def test_setup_logging_is_idempotent() -> None:
    """Re-running setup must not accumulate duplicate handlers."""
    setup_logging("INFO")
    root_handlers = len(logging.getLogger().handlers)
    audit_handlers = len(logging.getLogger("hermes.audit").handlers)
    setup_logging("DEBUG")
    assert len(logging.getLogger().handlers) == root_handlers
    assert len(logging.getLogger("hermes.audit").handlers) == audit_handlers


# ---------------------------------------------------------------- truncation


def test_truncate_leaves_short_text_alone() -> None:
    assert truncate("short", 100) == "short"


def test_truncate_shortens_long_text() -> None:
    result = truncate("x" * 500, 100)
    assert len(result) <= 100
    assert result.endswith("…")


def test_truncate_prefers_a_line_boundary() -> None:
    text = "line one\nline two\nline three that is long enough to be cut off here"
    result = truncate(text, 30)
    assert len(result) <= 30
    assert result.endswith("…")


def test_truncate_handles_a_zero_limit() -> None:
    assert truncate("anything", 0) == ""


def test_output_block_is_escaped_and_bounded() -> None:
    block = format_output_block("<script>alert(1)</script>", limit=200)
    assert "<script>" not in block
    assert "&lt;script&gt;" in block
    assert block.startswith("<pre>")
    assert block.endswith("</pre>")


def test_output_block_keeps_the_tail_of_long_output() -> None:
    text = "\n".join(f"line {index}" for index in range(500))
    block = format_output_block(text, limit=300)
    assert len(block) < 400
    assert "line 499" in block


def test_output_block_is_empty_for_blank_input() -> None:
    assert format_output_block("") == ""
    assert format_output_block("   \n ") == ""


def test_a_truncated_page_fits_the_telegram_limit() -> None:
    huge = "A" * 10000
    assert len(truncate(huge, TELEGRAM_MESSAGE_LIMIT - 16)) <= TELEGRAM_MESSAGE_LIMIT


# ----------------------------------------------------------------- formatting


def test_escape_protects_html_parse_mode() -> None:
    assert escape("<b>&</b>") == "&lt;b&gt;&amp;&lt;/b&gt;"
    assert escape(None) == "—"


def test_optional_falls_back_for_missing_values() -> None:
    assert optional(None) == "—"
    assert optional("") == "—"
    assert optional("   ") == "—"
    assert optional(0, fallback="Not checked") == "0"
    assert optional(None, fallback="Not checked") == "Not checked"


def test_format_uptime() -> None:
    assert format_uptime(302400) == "3d 12h"
    assert format_uptime(3600) == "1h 0m"
    assert format_uptime(840) == "14m"
    assert format_uptime(30) == "30s"
    assert format_uptime(None) == "—"
    assert format_uptime(-1) == "—"


def test_format_vm_label_includes_mapped_network_id() -> None:
    assert format_vm_label(103) == "VM103 - 95.134.115"
    assert format_vm_label(104) == "VM104 - 102.135.20"
    assert format_vm_label(105) == "VM105 - 9.142.199"
    assert format_vm_label(106) == "VM106 - 109.229.219"
    assert format_vm_label(108) == "VM108 - 155.103.170"
    assert format_vm_label(109) == "VM109 - 91.124.242"


def test_format_vm_label_falls_back_without_mapping() -> None:
    assert format_vm_label(101) == "VM101"
    assert format_vm_label(999) == "VM999"


def test_format_vm_status_line_with_and_without_mapping() -> None:
    assert format_vm_status_line(103, "running") == "VM103 - 95.134.115 - Running"
    assert format_vm_status_line(101, "stopped") == "VM101 - Stopped"


def test_vm_network_labels_are_three_octets_only() -> None:
    for vmid, label in VM_NETWORK_LABELS.items():
        parts = label.split(".")
        assert len(parts) == 3, vmid
        assert all(part.isdigit() for part in parts), label
        # Never a fourth octet / full IPv4 in the display map.
        assert label.count(".") == 2
