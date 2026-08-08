"""Tests for server-side pending confirmation actions."""

from __future__ import annotations

import threading
import time

from services.pending_actions import PendingActionOutcome, PendingActionStore


def test_create_returns_unguable_id() -> None:
    store = PendingActionStore(ttl_seconds=45)
    a = store.create(user_id=111, vmid=100, operation="reboot")
    b = store.create(user_id=111, vmid=100, operation="reboot")
    assert a.action_id != b.action_id
    assert len(a.action_id) >= 16


def test_consume_success() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="start")
    outcome, action = store.consume(action_id=pending.action_id, user_id=111)
    assert outcome is PendingActionOutcome.OK
    assert action is not None
    assert action.vmid == 100
    assert action.operation == "start"


def test_inspect_does_not_consume() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="start")
    outcome, action = store.inspect(action_id=pending.action_id, user_id=111)
    assert outcome is PendingActionOutcome.OK
    assert action is not None
    outcome2, action2 = store.consume(action_id=pending.action_id, user_id=111)
    assert outcome2 is PendingActionOutcome.OK
    assert action2 is not None


def test_wrong_user_rejected() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="shutdown")
    outcome, action = store.inspect(action_id=pending.action_id, user_id=222)
    assert outcome is PendingActionOutcome.WRONG_USER
    assert action is None
    outcome, action = store.consume(action_id=pending.action_id, user_id=222)
    assert outcome is PendingActionOutcome.WRONG_USER
    assert action is None


def test_expired_rejected() -> None:
    store = PendingActionStore(ttl_seconds=0.01)
    pending = store.create(user_id=111, vmid=100, operation="reboot")
    time.sleep(0.02)
    outcome, _ = store.inspect(action_id=pending.action_id, user_id=111)
    assert outcome is PendingActionOutcome.EXPIRED
    outcome, _ = store.consume(action_id=pending.action_id, user_id=111)
    assert outcome is PendingActionOutcome.NOT_FOUND


def test_already_used_cannot_replay() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="start")
    first, _ = store.consume(action_id=pending.action_id, user_id=111)
    second, _ = store.consume(action_id=pending.action_id, user_id=111)
    assert first is PendingActionOutcome.OK
    assert second in {
        PendingActionOutcome.ALREADY_USED,
        PendingActionOutcome.NOT_FOUND,
    }


def test_concurrent_consume_exactly_once() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="reboot")
    results: list[PendingActionOutcome] = []
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        outcome, _ = store.consume(action_id=pending.action_id, user_id=111)
        results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(PendingActionOutcome.OK) == 1
    assert len(results) == 8


def test_mismatch_detected() -> None:
    store = PendingActionStore(ttl_seconds=45)
    pending = store.create(user_id=111, vmid=100, operation="reboot")
    outcome, _ = store.consume(
        action_id=pending.action_id,
        user_id=111,
        expected_vmid=999,
    )
    assert outcome is PendingActionOutcome.MISMATCH


def test_unknown_id() -> None:
    store = PendingActionStore(ttl_seconds=45)
    outcome, action = store.consume(action_id="does-not-exist", user_id=111)
    assert outcome is PendingActionOutcome.NOT_FOUND
    assert action is None
