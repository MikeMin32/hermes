"""Server-side pending confirmation store for privileged VM actions.

Callbacks only carry an opaque action ID. Operation and VMID are bound here and
re-checked at confirmation time, so a replayed or forged callback cannot change
what runs.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock


class PendingActionOutcome(StrEnum):
    """Result of attempting to consume a pending action."""

    OK = "ok"
    NOT_FOUND = "not_found"
    WRONG_USER = "wrong_user"
    EXPIRED = "expired"
    ALREADY_USED = "already_used"
    MISMATCH = "mismatch"


@dataclass(slots=True, frozen=True)
class PendingAction:
    action_id: str
    user_id: int
    vmid: int
    operation: str
    created_at: float
    expires_at: float


@dataclass(slots=True)
class _StoredAction:
    action: PendingAction
    used: bool = False


class PendingActionStore:
    """In-memory, process-local pending action registry."""

    def __init__(self, *, ttl_seconds: float = 45.0) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl_seconds = ttl_seconds
        self._actions: dict[str, _StoredAction] = {}
        self._lock = Lock()

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def create(self, *, user_id: int, vmid: int, operation: str) -> PendingAction:
        """Create a one-time pending action with a random opaque ID."""
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            raise ValueError("user_id must be a positive int")
        if not isinstance(vmid, int) or isinstance(vmid, bool) or vmid <= 0:
            raise ValueError("vmid must be a positive int")
        if not operation or not isinstance(operation, str):
            raise ValueError("operation must be a non-empty string")

        now = time.monotonic()
        action = PendingAction(
            action_id=secrets.token_urlsafe(24),
            user_id=user_id,
            vmid=vmid,
            operation=operation,
            created_at=now,
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._purge_unlocked(now)
            self._actions[action.action_id] = _StoredAction(action=action)
        return action

    def peek(self, action_id: str) -> PendingAction | None:
        """Return a pending action without consuming it, or ``None``."""
        outcome, action = self.inspect(action_id=action_id, user_id=None)
        if outcome is PendingActionOutcome.OK:
            return action
        return None

    def inspect(
        self, *, action_id: str, user_id: int | None
    ) -> tuple[PendingActionOutcome, PendingAction | None]:
        """Validate a pending action without consuming it.

        When ``user_id`` is provided, a mismatched owner yields ``WRONG_USER``
        without revealing the bound VM/operation. When ``user_id`` is ``None``,
        ownership is not checked (used only by :meth:`peek`).
        """
        with self._lock:
            now = time.monotonic()
            self._purge_unlocked(now, keep=action_id)
            stored = self._actions.get(action_id)
            if stored is None:
                return PendingActionOutcome.NOT_FOUND, None
            if stored.used:
                return PendingActionOutcome.ALREADY_USED, stored.action
            if stored.action.expires_at <= now:
                self._actions.pop(action_id, None)
                return PendingActionOutcome.EXPIRED, stored.action
            if user_id is not None and stored.action.user_id != user_id:
                return PendingActionOutcome.WRONG_USER, None
            return PendingActionOutcome.OK, stored.action

    def consume(
        self,
        *,
        action_id: str,
        user_id: int,
        expected_vmid: int | None = None,
        expected_operation: str | None = None,
    ) -> tuple[PendingActionOutcome, PendingAction | None]:
        """Atomically validate and consume a pending action.

        Marks the action used before returning ``OK`` so a concurrent replay
        cannot execute twice.
        """
        with self._lock:
            now = time.monotonic()
            # Purge other stale entries, but keep this ID so expiry can be
            # reported distinctly from "not found".
            self._purge_unlocked(now, keep=action_id)
            stored = self._actions.get(action_id)
            if stored is None:
                return PendingActionOutcome.NOT_FOUND, None
            if stored.used:
                return PendingActionOutcome.ALREADY_USED, stored.action
            if stored.action.expires_at <= now:
                self._actions.pop(action_id, None)
                return PendingActionOutcome.EXPIRED, stored.action
            if stored.action.user_id != user_id:
                return PendingActionOutcome.WRONG_USER, None
            if expected_vmid is not None and stored.action.vmid != expected_vmid:
                return PendingActionOutcome.MISMATCH, None
            if expected_operation is not None and stored.action.operation != expected_operation:
                return PendingActionOutcome.MISMATCH, None

            stored.used = True
            # Drop immediately after consume so the ID cannot be reused.
            self._actions.pop(action_id, None)
            return PendingActionOutcome.OK, stored.action

    def invalidate(self, action_id: str) -> None:
        with self._lock:
            self._actions.pop(action_id, None)

    def _purge_unlocked(self, now: float, *, keep: str | None = None) -> None:
        stale = [
            key
            for key, stored in self._actions.items()
            if key != keep and (stored.used or stored.action.expires_at <= now)
        ]
        for key in stale:
            self._actions.pop(key, None)
