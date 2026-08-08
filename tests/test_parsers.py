"""Parser tests for sanitized helper list JSON."""

from __future__ import annotations

from models.virtual_machine import VirtualMachine
from services.proxmox import parse_helper_list_json


def test_virtual_machine_model_has_no_sensitive_fields() -> None:
    fields = set(VirtualMachine.__dataclass_fields__)
    assert fields == {"vmid", "status", "uptime_seconds"}


def test_parse_helper_list_json() -> None:
    machines = parse_helper_list_json(
        '[{"vmid":100,"status":"running","uptime":3661},{"vmid":101,"status":"stopped","uptime":null}]'
    )
    assert [vm.vmid for vm in machines] == [100, 101]
    assert machines[0].uptime_seconds == 3661
    assert machines[1].uptime_seconds is None
