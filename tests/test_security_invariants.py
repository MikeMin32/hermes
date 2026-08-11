"""Repository-wide security invariants."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from bot.keyboards.main import main_menu_keyboard
from bot.views import render_vm_details
from models.virtual_machine import VirtualMachine, VmDetails
from services.proxmox import build_vm_list_command
from services.server_status import build_storage_status_command
from services.vm_control import build_vm_control_command
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parent.parent


def _python_files() -> list[Path]:
    files: list[Path] = []
    for folder in (
        "bot",
        "config",
        "database",
        "models",
        "repositories",
        "services",
        "utils",
        "tests",
    ):
        files.extend((ROOT / folder).rglob("*.py"))
    files.append(ROOT / "app.py")
    return files


def test_proxy_manager_absent_from_menu() -> None:
    texts = [button.text for row in main_menu_keyboard().inline_keyboard for button in row]
    assert texts == ["📊 Server Status", "🖥 Virtual Machines", "⏳ Expirations"]
    assert "Proxy Manager" not in texts


def test_no_proxy_manager_modules() -> None:
    for rel in (
        "services/proxy_manager.py",
        "services/gost.py",
        "services/rdp.py",
        "bot/handlers/proxy_manager.py",
        "bot/keyboards/proxy_manager.py",
        "bot/callbacks/proxy_manager.py",
        "models/proxy_assignment.py",
    ):
        assert not (ROOT / rel).exists(), rel


def test_vm_details_expose_only_safe_fields() -> None:
    text = render_vm_details(
        VmDetails(vm=VirtualMachine(vmid=107, status="running", uptime_seconds=3661))
    )
    assert "VM107" in text
    for forbidden in ("Name:", "Local IP", "RDP", "GOST", "proxy", "Proxy", "10.0.0."):
        assert forbidden not in text


def test_vm_details_network_label_is_not_a_full_ip() -> None:
    text = render_vm_details(
        VmDetails(vm=VirtualMachine(vmid=108, status="running", uptime_seconds=60))
    )
    assert "VM108 - 155.103.170" in text
    assert "155.103.170." not in text
    for forbidden in ("Name:", "Local IP", "RDP", "GOST", "proxy", "Proxy"):
        assert forbidden not in text


def test_bot_never_invokes_qm_directly() -> None:
    settings = make_settings(helper_command_prefix=("sudo", "-n"))
    list_cmd = build_vm_list_command(settings)
    storage_cmd = build_storage_status_command(settings)
    control_cmd = build_vm_control_command(settings, "start", 101)
    for cmd in (list_cmd, storage_cmd, control_cmd):
        assert "qm" not in cmd
        assert "lvs" not in cmd
        assert "pvs" not in cmd
        assert "vgs" not in cmd
        assert cmd[0] == "sudo"
        assert "/usr/local/sbin/" in cmd[2]


def test_no_shell_true_os_system_eval() -> None:
    offenders: list[str] = []
    for path in _python_files():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if (
                        kw.arg == "shell"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                    ):
                        offenders.append(f"{path}:shell=True")
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "system"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                ):
                    offenders.append(f"{path}:os.system")
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                    # Allow ast-free documentation strings only — real calls are bad.
                    offenders.append(f"{path}:{node.func.id}")
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "create_subprocess_shell"
                ):
                    offenders.append(f"{path}:create_subprocess_shell")
    assert offenders == []


def test_helpers_do_not_reference_opt_hermes_or_project_imports() -> None:
    control = (ROOT / "deploy" / "hermes-vm-control").read_text(encoding="utf-8")
    listing = (ROOT / "deploy" / "hermes-vm-list").read_text(encoding="utf-8")
    storage = (ROOT / "deploy" / "hermes-storage-status").read_text(encoding="utf-8")
    for source in (control, listing, storage):
        assert "/opt/hermes" not in source
        assert "from bot" not in source
        assert "from services" not in source
        assert "from config" not in source
        assert "shell=True" not in source
        assert "os.system" not in source
        assert "eval(" not in source
        assert "LD_PRELOAD" in source  # environment scrub list
        assert "dangerous_prefixes" in source or "PYTHON" in source
    assert 'QM_BINARY = "/usr/sbin/qm"' in control
    assert 'PVESH_BINARY = "/usr/bin/pvesh"' in listing
    assert "/usr/sbin/qm" not in listing
    assert "QM_BINARY" not in listing
    assert 'LVS_BINARY = "/usr/sbin/lvs"' in storage
    assert 'PVS_BINARY = "/usr/sbin/pvs"' in storage
    assert 'LV_TARGET = "pve/data"' in storage
    assert "/dev/" not in storage


def test_sudoers_least_privilege() -> None:
    text = (ROOT / "deploy" / "sudoers.example").read_text(encoding="utf-8")
    active = [
        line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")
    ]
    joined = "\n".join(active)
    assert "/usr/local/sbin/hermes-vm-list" in joined
    assert '/usr/local/sbin/hermes-vm-list ""' in joined
    assert "/usr/local/sbin/hermes-storage-status" in joined
    assert '/usr/local/sbin/hermes-storage-status ""' in joined
    assert "/usr/local/sbin/hermes-vm-control" in joined
    assert "qm *" not in joined
    assert "/usr/sbin/qm" not in joined
    assert "/usr/sbin/lvs" not in joined
    assert "/usr/sbin/pvs" not in joined
    assert "/usr/sbin/vgs" not in joined
    assert " ALL" not in joined.replace("ALL=(root)", "")
    assert "SETENV" not in joined
    assert "/bin/sh" not in joined
    assert "/bin/bash" not in joined
    assert "python" not in joined.lower()
    assert "!setenv" in joined or "setenv" in text.lower()
    # No fragile argv wildcards for control helper VMIDs.
    assert "[0-9]" not in joined
    assert "start *" not in joined


def test_systemd_hardening_options() -> None:
    text = (ROOT / "deploy" / "hermes-relay.service").read_text(encoding="utf-8")
    assert "NoNewPrivileges=no" in text
    assert "RestrictRealtime=yes" in text
    assert "UMask=0027" in text
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in text
    assert "MemoryDenyWriteExecute=yes" in text
    assert "AmbientCapabilities=" in text
    assert "root:hermes" in text
    assert "0640" in text
    assert "/usr/local/sbin/hermes-storage-status" in text


def test_env_example_mandatory_allowlist() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "HERMES_VM_ALLOWLIST=101,102,107,108" in text
    assert "HERMES_ENV=production" in text
    assert "HERMES_VM_FEATURE_ENABLED=true" in text
    assert "RATE_LIMIT_MAX_CALLS=3" in text
    assert "VM_READ_RATE_LIMIT_MAX_CALLS=10" in text
    assert "STATUS_READ_RATE_LIMIT_MAX_CALLS=10" in text
    assert "chown root:hermes" in text
    assert "chmod 0640" in text
    assert "HERMES_DATABASE_PATH=/var/lib/hermes-relay/hermes.db" in text
    assert "HERMES_TIMEZONE=UTC" in text
    assert "REMINDER_NOTIFICATION_TIME=07:30" in text
    assert "REMINDER_START_DAYS_BEFORE=7" in text
    assert "PROXY_MANAGER" not in text
    assert "GOST_" not in text
    assert "RDP_" not in text
    assert "QM_BINARY" not in text
    assert "VM_CONTROL_HELPER" not in text


def test_no_permanent_delete_expiration_sql_in_handlers() -> None:
    handlers = (ROOT / "bot" / "handlers" / "expirations.py").read_text(encoding="utf-8")
    assert "DELETE FROM expiration_items" not in handlers
    assert "permanent delete" not in handlers.lower()


def test_backup_script_exists_and_uses_sqlite_backup() -> None:
    script = ROOT / "deploy" / "backup-hermes-db"
    assert script.is_file()
    text = script.read_text(encoding="utf-8")
    assert ".backup" in text
    assert "shell=True" not in text


def test_settings_reject_arbitrary_helper_path() -> None:
    with pytest.raises(ValidationError):
        make_settings(vm_control_helper="/tmp/evil-helper")


def test_allowed_vms_example_exists() -> None:
    path = ROOT / "deploy" / "allowed-vms.example"
    assert path.is_file()
    body = path.read_text(encoding="utf-8")
    assert "101" in body
