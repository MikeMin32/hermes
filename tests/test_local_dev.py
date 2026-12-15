"""Local development environment, database safety, and seed invariants."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from bot.keyboards.main import main_menu_keyboard
from config.settings import (
    LOCAL_DIR,
    ConfigurationError,
    HermesEnvironment,
    apply_dotenv_precedence,
    is_under_local_dir,
    load_settings,
    parse_hermes_env,
    resolve_database_path,
    validate_development_database_path,
)
from services.container import build_services
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parent.parent


def _clear_hermes_env(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_parse_hermes_env_defaults_and_rejects() -> None:
    assert parse_hermes_env(None) is HermesEnvironment.PRODUCTION
    assert parse_hermes_env("development") is HermesEnvironment.DEVELOPMENT
    assert parse_hermes_env("PRODUCTION") is HermesEnvironment.PRODUCTION
    assert parse_hermes_env("test") is HermesEnvironment.TEST
    with pytest.raises(ConfigurationError):
        parse_hermes_env("staging")


def test_load_development_mode_without_vm_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hermes_env(monkeypatch)
    local_db = LOCAL_DIR / "pytest-dev.db"
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HERMES_ENV=development\n"
        "HERMES_VM_FEATURE_ENABLED=false\n"
        f"HERMES_DATABASE_PATH={local_db}\n"
        "REMINDER_CHECK_INTERVAL_SECONDS=30\n"
    )
    settings = load_settings(env_file, development_file=None)
    assert settings.hermes_env is HermesEnvironment.DEVELOPMENT
    assert settings.vm_feature_enabled is False
    assert settings.vm_allowlist == frozenset()
    assert settings.helper_command_prefix == ()
    assert settings.reminder_check_interval_seconds == 30
    assert is_under_local_dir(settings.database_path)


def test_load_production_mode_still_requires_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hermes_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HERMES_ENV=production\n"
        "HERMES_VM_FEATURE_ENABLED=true\n"
        "HELPER_COMMAND_PREFIX=sudo,-n\n"
    )
    with pytest.raises(ConfigurationError, match="HERMES_VM_ALLOWLIST"):
        load_settings(env_file, development_file=None)


def test_invalid_hermes_env_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hermes_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\n"
        "ALLOWED_USER_IDS=111\n"
        "HERMES_ENV=local\n"
        "HERMES_VM_ALLOWLIST=101\n"
        "HELPER_COMMAND_PREFIX=sudo,-n\n"
    )
    with pytest.raises(ConfigurationError, match="HERMES_ENV"):
        load_settings(env_file, development_file=None)


def test_missing_helper_does_not_infer_development(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hermes_env(monkeypatch)
    env_file = tmp_path / ".env"
    # No HERMES_ENV → production. VM enabled by default → allowlist required.
    env_file.write_text(
        "BOT_TOKEN=123456789:AAExampleTokenForTestsOnlyXXXXXX\nALLOWED_USER_IDS=111\n"
    )
    with pytest.raises(ConfigurationError, match="HERMES_VM_ALLOWLIST"):
        load_settings(env_file, development_file=None)


def test_vm_feature_disabled_hides_menu() -> None:
    settings = make_settings(vm_feature_enabled=False, vm_allowlist=frozenset())
    texts = [b.text for row in main_menu_keyboard(settings).inline_keyboard for b in row]
    assert texts == ["📊 Server Status", "⏳ Expirations"]


def test_vm_feature_enabled_shows_menu() -> None:
    settings = make_settings(vm_feature_enabled=True)
    texts = [b.text for row in main_menu_keyboard(settings).inline_keyboard for b in row]
    assert texts == ["📊 Server Status", "🖥 Virtual Machines", "⏳ Expirations"]


def test_vm_feature_disabled_skips_vm_services() -> None:
    settings = make_settings(vm_feature_enabled=False, vm_allowlist=frozenset())
    container = build_services(settings)
    assert container.proxmox is None
    assert container.vm_control is None


def test_vm_feature_enabled_instantiates_vm_services() -> None:
    settings = make_settings(vm_feature_enabled=True)
    container = build_services(settings)
    assert container.proxmox is not None
    assert container.vm_control is not None


def test_production_vm_mode_rejects_empty_allowlist() -> None:
    with pytest.raises(ValidationError):
        make_settings(
            hermes_env=HermesEnvironment.PRODUCTION,
            vm_feature_enabled=True,
            vm_allowlist=frozenset(),
        )


def test_development_rejects_production_database_path() -> None:
    with pytest.raises(ConfigurationError):
        validate_development_database_path(Path("/var/lib/hermes-relay/hermes.db"))
    with pytest.raises(ConfigurationError):
        make_settings(
            hermes_env=HermesEnvironment.DEVELOPMENT,
            vm_feature_enabled=False,
            vm_allowlist=frozenset(),
            database_path=Path("/var/lib/hermes-relay/hermes.db"),
        )


def test_development_accepts_local_database_path() -> None:
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    path = (LOCAL_DIR / "accepted-dev.db").resolve()
    validate_development_database_path(path)
    settings = make_settings(
        hermes_env=HermesEnvironment.DEVELOPMENT,
        vm_feature_enabled=False,
        vm_allowlist=frozenset(),
        helper_command_prefix=(),
        database_path=path,
    )
    assert settings.database_path == path


def test_resolve_relative_database_path_under_project() -> None:
    resolved = resolve_database_path("./.local/hermes-dev.db")
    assert resolved.is_absolute()
    assert is_under_local_dir(resolved)


def test_dotenv_development_overrides_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hermes_env(monkeypatch)
    base = tmp_path / ".env"
    base.write_text("HERMES_TIMEZONE=UTC\nLOG_LEVEL=WARNING\n")
    dev = tmp_path / ".env.development"
    dev.write_text("HERMES_TIMEZONE=Europe/Kyiv\n")
    apply_dotenv_precedence(env_file=base, development_file=dev)
    assert os.environ["HERMES_TIMEZONE"] == "Europe/Kyiv"
    assert os.environ["LOG_LEVEL"] == "WARNING"


def test_gitignore_covers_secrets_and_local_runtime() -> None:
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (
        ".env",
        ".env.local",
        ".env.development",
        ".env.*.local",
        ".local/",
        "data/",
        "*.db",
        "*.db-shm",
        "*.db-wal",
        "*.sqlite",
        "*.sqlite3",
        "!.env.example",
        "!.env.development.example",
    ):
        assert pattern in text


def test_git_ignores_env_and_local_dir() -> None:
    probe_env = ROOT / ".env"
    created_env = False
    if not probe_env.exists():
        probe_env.write_text("# pytest probe — not a real secret\n", encoding="utf-8")
        created_env = True
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    probe_db = LOCAL_DIR / "gitignore-probe.db"
    probe_db.write_text("probe", encoding="utf-8")
    try:
        env_check = subprocess.run(
            ["git", "check-ignore", "-v", ".env"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert ".env" in env_check.stdout
        local_check = subprocess.run(
            ["git", "check-ignore", "-v", ".local/gitignore-probe.db"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert ".local" in local_check.stdout or "*.db" in local_check.stdout
        # Normal git add . must not stage the probe db.
        add = subprocess.run(
            ["git", "add", "-n", "."],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert "gitignore-probe.db" not in add.stdout
        assert "gitignore-probe.db" not in add.stderr
    finally:
        if created_env:
            probe_env.unlink(missing_ok=True)
        probe_db.unlink(missing_ok=True)


def test_development_examples_contain_no_real_token() -> None:
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "AAExampleTokenReplaceMe" in example
    assert "BOT_TOKEN=123456789:AAExampleTokenReplaceMe" in example

    dev_example = (ROOT / ".env.development.example").read_text(encoding="utf-8")
    assert "BOT_TOKEN=" not in dev_example
    assert "ALLOWED_USER_IDS=" not in dev_example
    assert "HERMES_ENV=development" in dev_example
    assert "HERMES_VM_FEATURE_ENABLED=false" in dev_example

    seed = (ROOT / "scripts" / "seed_dev_data.py").read_text(encoding="utf-8")
    assert "BOT_TOKEN=" not in seed


def test_seed_script_refuses_production_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hermes_env(monkeypatch)
    monkeypatch.setenv("HERMES_ENV", "production")
    monkeypatch.setenv("HERMES_VM_FEATURE_ENABLED", "false")
    monkeypatch.setenv("BOT_TOKEN", "123456789:AAExampleTokenForTestsOnlyXXXXXX")
    monkeypatch.setenv("ALLOWED_USER_IDS", "111")
    monkeypatch.setenv("HERMES_DATABASE_PATH", str(LOCAL_DIR / "should-not-seed.db"))
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "seed_dev_data.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )
    assert result.returncode != 0
    assert "development" in result.stderr.lower() or "refusing" in result.stderr.lower()


def test_seed_script_refuses_production_db_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hermes_env(monkeypatch)
    monkeypatch.setenv("HERMES_ENV", "development")
    monkeypatch.setenv("HERMES_VM_FEATURE_ENABLED", "false")
    monkeypatch.setenv("BOT_TOKEN", "123456789:AAExampleTokenForTestsOnlyXXXXXX")
    monkeypatch.setenv("ALLOWED_USER_IDS", "111")
    monkeypatch.setenv("HERMES_DATABASE_PATH", "/var/lib/hermes-relay/hermes.db")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "seed_dev_data.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )
    assert result.returncode != 0


async def test_seed_idempotent_and_covers_scenarios(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.seed_dev_data import assert_safe_to_seed, seed

    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    db_path = (LOCAL_DIR / "pytest-seed.db").resolve()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)

    settings = make_settings(
        hermes_env=HermesEnvironment.DEVELOPMENT,
        vm_feature_enabled=False,
        vm_allowlist=frozenset(),
        helper_command_prefix=(),
        database_path=db_path,
    )
    assert_safe_to_seed(settings)
    first = await seed(settings, mode="all")
    second = await seed(settings, mode="all")
    assert first > 0
    assert second == 0

    services = build_services(settings)
    await services.database.initialize()
    rows = await services.database.fetchall(
        "SELECT item_type, display_name, expiration_date, status, reminder_mode, notes "
        "FROM expiration_items"
    )
    types = {str(r["item_type"]) for r in rows}
    assert types == {"proxy", "device", "subscription", "domain", "server", "other"}
    names = {str(r["display_name"]) for r in rows}
    assert "Test Proxy A" in names
    assert sum(1 for n in names if n.startswith("Test Proxy ")) >= 10
    assert "example-test.invalid" in names
    assert "Test Device Paused" in names
    assert "archived-test.invalid" in names
    assert "Test Reminder Today" in names
    assert "Test Reminder Tomorrow" in names
    assert "Test Reminder In Seven Days" in names
    assert "Test Reminder In Six Days" in names
    assert "Test Reminder Outside Window" in names
    assert "Test Reminder Overdue" in names

    today = datetime.now(tz=timezone.utc).date()
    by_name = {str(r["display_name"]): r for r in rows}
    assert date.fromisoformat(str(by_name["Test Reminder Today"]["expiration_date"])) == today
    assert date.fromisoformat(str(by_name["Test Reminder Tomorrow"]["expiration_date"])) == (
        today + timedelta(days=1)
    )
    assert str(by_name["Test Device Paused"]["status"]) == "paused"
    assert str(by_name["archived-test.invalid"]["status"]) == "archived"
    assert str(by_name["Test Subscription Quiet"]["reminder_mode"]) == "none"
    assert str(by_name["Test Subscription Alpha"]["reminder_mode"]) == "global"
    assert str(by_name["Test Proxy A"]["reminder_mode"]) == "global"
    assert "Test Reminder Outside Window" in names
    assert "Test Reminder In Seven Days" in names

    await services.database.close()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def test_reset_dev_script_only_targets_repo_local() -> None:
    script = (ROOT / "scripts" / "reset_dev.sh").read_text(encoding="utf-8")
    assert "rm -rf --" in script
    assert 'EXPECTED="${RESOLVED_ROOT}/.local"' in script
    assert "/var/lib" not in script or "refuse" in script.lower()


def test_seed_script_has_no_sudo_or_root_ops() -> None:
    text = (ROOT / "scripts" / "seed_dev_data.py").read_text(encoding="utf-8")
    assert "sudo" not in text.lower() or "never" in text.lower()
    assert "geteuid" in text  # refuses root
    assert "Proxmox" not in text or "never touches VM" in text
