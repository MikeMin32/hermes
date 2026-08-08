"""Production dual-allowlist startup verification."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from config.root_allowlist import (
    parse_root_owned_vm_allowlist,
    verify_production_vm_allowlists,
)
from config.settings import ConfigurationError, HermesEnvironment, load_settings
from tests.conftest import make_settings


def test_parse_root_allowlist_ok(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("# comment\n101\n108\n")
    assert parse_root_owned_vm_allowlist(path) == frozenset({101, 108})


def test_parse_root_allowlist_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="missing"):
        parse_root_owned_vm_allowlist(tmp_path / "nope")


def test_parse_root_allowlist_empty(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("# only comments\n")
    with pytest.raises(ConfigurationError, match="empty"):
        parse_root_owned_vm_allowlist(path)


def test_parse_root_allowlist_malformed(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("101\n00108\n")
    with pytest.raises(ConfigurationError, match="malformed"):
        parse_root_owned_vm_allowlist(path)


def test_parse_root_allowlist_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("101\n")
    path.chmod(0o000)
    try:
        with pytest.raises(ConfigurationError, match="unreadable"):
            parse_root_owned_vm_allowlist(path)
    finally:
        path.chmod(0o644)


def test_verify_skipped_outside_production(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("999\n")
    settings = make_settings(
        hermes_env=HermesEnvironment.TEST,
        vm_allowlist=frozenset({101}),
    )
    verify_production_vm_allowlists(settings, root_allowlist_path=path)


def test_verify_skipped_when_vm_disabled(tmp_path: Path) -> None:
    path = tmp_path / "missing"
    settings = make_settings(
        hermes_env=HermesEnvironment.PRODUCTION,
        vm_feature_enabled=False,
        vm_allowlist=frozenset(),
        helper_command_prefix=(),
    )
    verify_production_vm_allowlists(settings, root_allowlist_path=path)


def test_verify_requires_exact_match(tmp_path: Path) -> None:
    path = tmp_path / "allowed-vms"
    path.write_text("101\n")
    settings = make_settings(
        hermes_env=HermesEnvironment.PRODUCTION,
        vm_allowlist=frozenset({101, 108}),
        helper_command_prefix=("sudo", "-n"),
    )
    with pytest.raises(ConfigurationError, match="does not match"):
        verify_production_vm_allowlists(settings, root_allowlist_path=path)


def test_load_settings_production_requires_root_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HERMES_ENV=production\n"
        "HERMES_VM_FEATURE_ENABLED=true\n"
        "HERMES_VM_ALLOWLIST=101,108\n"
        "HELPER_COMMAND_PREFIX=sudo,-n\n"
    )
    for key in list(os.environ):
        if key.startswith(("BOT_", "ALLOWED_", "HERMES_", "HELPER_", "RATE_", "VM_READ_")):
            monkeypatch.delenv(key, raising=False)
    root = tmp_path / "allowed-vms"
    root.write_text("101\n")
    with pytest.raises(ConfigurationError, match="does not match"):
        load_settings(env_file, development_file=None, root_vm_allowlist_path=root)
