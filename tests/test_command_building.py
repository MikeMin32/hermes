"""Exact argv contracts for privileged helpers."""

from __future__ import annotations

import pytest

from services.proxmox import build_vm_list_command
from services.server_status import build_storage_status_command
from services.vm_control import (
    VmControlError,
    VmControlResultCategory,
    build_vm_control_command,
    validate_operation,
    validate_vmid,
)
from tests.conftest import make_settings


def test_vm_control_command_uses_helper_not_qm() -> None:
    settings = make_settings(helper_command_prefix=("sudo", "-n"))
    cmd = build_vm_control_command(settings, "reboot", 101)
    assert cmd == ["sudo", "-n", "/usr/local/sbin/hermes-vm-control", "reboot", "101"]
    assert "qm" not in cmd


def test_vm_list_command_uses_list_helper() -> None:
    settings = make_settings(helper_command_prefix=("sudo", "-n"))
    cmd = build_vm_list_command(settings)
    assert cmd == ["sudo", "-n", "/usr/local/sbin/hermes-vm-list"]
    assert "qm" not in cmd


def test_storage_status_command_uses_storage_helper() -> None:
    settings = make_settings(helper_command_prefix=("sudo", "-n"))
    cmd = build_storage_status_command(settings)
    assert cmd == ["sudo", "-n", "/usr/local/sbin/hermes-storage-status"]
    assert "lvs" not in cmd
    assert "pvs" not in cmd
    assert "vgs" not in cmd
    assert "qm" not in cmd


def test_vm_control_rejects_malformed_vmid() -> None:
    with pytest.raises(VmControlError) as exc:
        validate_vmid("107")  # type: ignore[arg-type]
    assert exc.value.category is VmControlResultCategory.VALIDATION_FAILED


def test_vm_control_rejects_unsupported_operations() -> None:
    for op in (
        "stop",
        "destroy",
        "reset",
        "clone",
        "migrate",
        "status",
        "delete",
        "start;bash",
        "shutdown --force",
        "--force",
    ):
        with pytest.raises(VmControlError):
            validate_operation(op)


def test_vm_control_allowlist() -> None:
    settings = make_settings(vm_allowlist=frozenset({100, 101}))
    build_vm_control_command(settings, "start", 100)
    with pytest.raises(VmControlError) as exc:
        build_vm_control_command(settings, "start", 999)
    assert exc.value.category is VmControlResultCategory.NOT_ALLOWED


def test_proxmox_service_has_no_qm_methods() -> None:
    from services.proxmox import ProxmoxService

    service = ProxmoxService(make_settings())
    for name in ("_qm", "start_vm", "shutdown_vm", "reboot_vm", "guest_exec", "get_local_ip"):
        assert not hasattr(service, name)
