"""Per-VM lock registry tests."""

from __future__ import annotations

import asyncio

import pytest

from services.locks import VmLockRegistry


@pytest.mark.asyncio
async def test_lock_allows_one_holder() -> None:
    registry = VmLockRegistry("vm")
    async with registry.acquire(100, "start") as first:
        assert first is True
        async with registry.acquire(100, "reboot") as second:
            assert second is False
    async with registry.acquire(100, "start") as third:
        assert third is True


@pytest.mark.asyncio
async def test_different_vms_do_not_block() -> None:
    registry = VmLockRegistry("vm")
    async with registry.acquire(100, "a") as a, registry.acquire(101, "b") as b:
        assert a and b


@pytest.mark.asyncio
async def test_is_busy() -> None:
    registry = VmLockRegistry("vm")
    assert registry.is_busy(1) is False
    async with registry.acquire(1, "op"):
        assert registry.is_busy(1) is True
        assert registry.current_action(1) == "op"


@pytest.mark.asyncio
async def test_concurrent_attempts() -> None:
    registry = VmLockRegistry("vm")
    results: list[bool] = []

    async def attempt() -> None:
        async with registry.acquire(5, "op") as ok:
            results.append(ok)
            if ok:
                await asyncio.sleep(0.05)

    await asyncio.gather(attempt(), attempt(), attempt())
    assert results.count(True) == 1
    assert results.count(False) == 2
