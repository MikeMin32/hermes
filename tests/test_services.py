"""Service-level tests with mocked subprocesses."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from models.command import CommandResult
from models.virtual_machine import VirtualMachine
from services.proxmox import ProxmoxError, ProxmoxService, parse_helper_list_json
from services.rate_limit import RateLimiter
from services.vm_control import VmControlResultCategory, VmControlService
from tests.conftest import make_settings


def _ok(stdout: str = "", *, args: tuple[str, ...] = ("cmd",)) -> CommandResult:
    return CommandResult(args=args, returncode=0, stdout=stdout, stderr="", duration_seconds=0.1)


def _fail(rc: int = 1) -> CommandResult:
    return CommandResult(
        args=("cmd",),
        returncode=rc,
        stdout="raw secret 10.0.0.5",
        stderr="traceback with /etc/shadow",
        duration_seconds=0.1,
    )


def test_parse_helper_list_json() -> None:
    machines = parse_helper_list_json(
        '[{"vmid":101,"status":"running","uptime":5},{"vmid":108,"status":"stopped","uptime":null}]'
    )
    assert machines[0] == VirtualMachine(vmid=101, status="running", uptime_seconds=5)
    assert machines[1].uptime_seconds is None


def test_parse_helper_list_json_drops_unknown_status() -> None:
    machines = parse_helper_list_json(
        '[{"vmid":101,"status":"migrating-secret","uptime":5},{"vmid":108,"status":"running","uptime":1}]'
    )
    assert [m.vmid for m in machines] == [108]


@pytest.mark.asyncio
async def test_list_vms_uses_helper_and_filters_allowlist() -> None:
    settings = make_settings(vm_allowlist=frozenset({101}))
    service = ProxmoxService(settings)
    payload = (
        '[{"vmid":101,"status":"running","uptime":1},{"vmid":108,"status":"stopped","uptime":null}]'
    )
    with patch.object(service, "_run", new=AsyncMock(return_value=_ok(payload))):
        machines = await service.list_vms()
    assert [m.vmid for m in machines] == [101]


@pytest.mark.asyncio
async def test_list_vms_unavailable() -> None:
    service = ProxmoxService(make_settings())
    missing = CommandResult(
        args=("helper",),
        returncode=127,
        stdout="",
        stderr="",
        duration_seconds=0.0,
        executable_missing=True,
    )
    with (
        patch.object(service, "_run", new=AsyncMock(return_value=missing)),
        pytest.raises(ProxmoxError),
    ):
        await service.list_vms()


@pytest.mark.asyncio
async def test_get_vm_rejects_non_allowlisted() -> None:
    service = ProxmoxService(make_settings(vm_allowlist=frozenset({101})))
    assert await service.get_vm(999) is None


@pytest.mark.asyncio
async def test_vm_control_strips_output_and_categorizes() -> None:
    service = VmControlService(make_settings())
    with patch("services.vm_control.run_command", new=AsyncMock(return_value=_fail(4))):
        result, category = await service.run("reboot", 101)
    assert category is VmControlResultCategory.COMMAND_FAILED
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.asyncio
async def test_vm_control_maps_configuration_error() -> None:
    service = VmControlService(make_settings())
    with patch("services.vm_control.run_command", new=AsyncMock(return_value=_fail(6))):
        _result, category = await service.run("start", 101)
    assert category is VmControlResultCategory.CONFIGURATION_ERROR


def test_rate_limiter_default_three() -> None:
    limiter = RateLimiter(max_calls=3, window_seconds=60)
    assert limiter.allow(111) is True
    assert limiter.allow(111) is True
    assert limiter.allow(111) is True
    assert limiter.allow(111) is False


@pytest.mark.asyncio
async def test_list_vms_coalesces_inflight() -> None:
    import asyncio

    settings = make_settings(vm_allowlist=frozenset({101}))
    service = ProxmoxService(settings)
    calls = {"n": 0}
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run(*args, **kwargs):
        calls["n"] += 1
        started.set()
        await release.wait()
        return _ok('[{"vmid":101,"status":"running","uptime":1}]')

    with patch.object(service, "_run", new=slow_run):
        t1 = asyncio.create_task(service.list_vms())
        await started.wait()
        t2 = asyncio.create_task(service.list_vms())
        await asyncio.sleep(0.01)
        release.set()
        results = await asyncio.gather(t1, t2)
    assert calls["n"] == 1
    assert [m.vmid for m in results[0]] == [101]
    assert [m.vmid for m in results[1]] == [101]
