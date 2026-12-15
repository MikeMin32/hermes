"""Configuration loading and validation tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from config.settings import (
    ConfigurationError,
    load_settings,
    parse_allowed_user_ids,
    parse_vm_allowlist,
)
from tests.conftest import make_settings


def test_parse_allowed_user_ids() -> None:
    assert parse_allowed_user_ids("111, 222,") == frozenset({111, 222})
    with pytest.raises(ConfigurationError):
        parse_allowed_user_ids("abc")


def test_missing_vm_allowlist_fails() -> None:
    with pytest.raises(ConfigurationError):
        parse_vm_allowlist(None)
    with pytest.raises(ConfigurationError):
        parse_vm_allowlist("")
    with pytest.raises(ConfigurationError):
        parse_vm_allowlist("   ")


def test_empty_vm_allowlist_fails() -> None:
    with pytest.raises(ConfigurationError):
        parse_vm_allowlist(",,,")


def test_malformed_vm_allowlist_fails() -> None:
    for bad in ("abc", "1.5", "-1", "0", "08", "101-108", "101;102", "1e2"):
        with pytest.raises(ConfigurationError):
            parse_vm_allowlist(bad)


def test_vm_allowlist_duplicates_normalized() -> None:
    assert parse_vm_allowlist("101,101,102") == frozenset({101, 102})


def test_vm_allowlist_rejects_too_large() -> None:
    with pytest.raises(ConfigurationError):
        parse_vm_allowlist("1000000000")


def test_settings_defaults() -> None:
    settings = make_settings()
    assert settings.vm_control_helper == "/usr/local/sbin/hermes-vm-control"
    assert settings.vm_list_helper == "/usr/local/sbin/hermes-vm-list"
    assert settings.storage_status_helper == "/usr/local/sbin/hermes-storage-status"
    assert settings.rate_limit_max_calls == 3
    assert settings.rate_limit_window_seconds == 60.0
    assert settings.vm_allowlist == frozenset({101, 108})


def test_helper_paths_not_overridable() -> None:
    with pytest.raises(ValidationError):
        make_settings(vm_control_helper="/tmp/evil")
    with pytest.raises(ValidationError):
        make_settings(vm_list_helper="/opt/hermes/evil")
    with pytest.raises(ValidationError):
        make_settings(storage_status_helper="/tmp/evil-storage")


def test_rate_limit_bounds() -> None:
    with pytest.raises(ValidationError):
        make_settings(rate_limit_max_calls=0)
    with pytest.raises(ValidationError):
        make_settings(rate_limit_max_calls=11)
    with pytest.raises(ValidationError):
        make_settings(rate_limit_window_seconds=10)
    with pytest.raises(ValidationError):
        make_settings(rate_limit_window_seconds=4000)
    make_settings(rate_limit_max_calls=1, rate_limit_window_seconds=30)


def test_load_settings_requires_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HELPER_COMMAND_PREFIX=sudo,-n\n"
    )
    for key in list(os.environ):
        if key.startswith(
            (
                "BOT_",
                "ALLOWED_",
                "HERMES_",
                "HELPER_",
                "COMMAND_",
                "PROXMOX_",
                "PENDING_",
                "RATE_",
                "LOG_",
                "EXPIRING_",
                "REMINDER_",
                "EXPIRATION_",
                "VM_CONTROL_",
            )
        ):
            monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigurationError, match="HERMES_VM_ALLOWLIST"):
        load_settings(env_file, development_file=None)


def test_load_settings_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HERMES_ENV=production\n"
        "HERMES_VM_FEATURE_ENABLED=true\n"
        "HERMES_VM_ALLOWLIST=101,102,101\n"
        "HELPER_COMMAND_PREFIX=sudo,-n\n"
        "RATE_LIMIT_MAX_CALLS=3\n"
    )
    for key in list(os.environ):
        if key.startswith(
            (
                "BOT_",
                "ALLOWED_",
                "HERMES_",
                "HELPER_",
                "COMMAND_",
                "PROXMOX_",
                "PENDING_",
                "RATE_",
                "LOG_",
                "EXPIRING_",
                "REMINDER_",
                "EXPIRATION_",
                "VM_CONTROL_",
            )
        ):
            monkeypatch.delenv(key, raising=False)
    root = tmp_path / "allowed-vms"
    root.write_text("101\n102\n")
    settings = load_settings(env_file, development_file=None, root_vm_allowlist_path=root)
    assert settings.vm_allowlist == frozenset({101, 102})
    assert isinstance(settings.bot_token, SecretStr)
    assert settings.rate_limit_max_calls == 3
    assert settings.vm_read_rate_limit_max_calls == 10
    assert settings.status_read_rate_limit_max_calls == 10
    assert settings.hermes_env.value == "production"
    assert settings.vm_feature_enabled is True
