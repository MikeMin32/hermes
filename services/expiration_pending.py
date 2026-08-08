"""Opaque, expiring confirmations for Expiration Registry actions.

Separated from VM pending actions so privileged Proxmox operations never share
storage with ordinary database confirmations.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock
from typing import Any


class ExpPendingOutcome(StrEnum):
    OK = "ok"
    NOT_FOUND = "not_found"
    WRONG_USER = "wrong_user"
    EXPIRED = "expired"
    ALREADY_USED = "already_used"


class ExpPendingKind(StrEnum):
    CREATE = "create"
    RENEW = "renew"
    ARCHIVE = "archive"
    GLOBAL_REMINDERS = "global_reminders"
    DELETE_OVERRIDE = "delete_override"


@dataclass(slots=True, frozen=True)
class ExpPendingAction:
    action_id: str
    user_id: int
    kind: ExpPendingKind
    payload: dict[str, Any]
    created_at: float
    expires_at: float


@dataclass(slots=True)
class _Stored:
    action: ExpPendingAction
    used: bool = False


class ExpirationPendingStore:
    """In-memory one-time confirmations for registry mutations."""

    def __init__(self, *, ttl_seconds: float = 45.0) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl_seconds = ttl_seconds
        self._actions: dict[str, _Stored] = {}
        self._lock = Lock()

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def create(
        self,
        *,
        user_id: int,
        kind: ExpPendingKind,
        payload: dict[str, Any],
    ) -> ExpPendingAction:
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            raise ValueError("user_id must be a positive int")
        now = time.monotonic()
        action = ExpPendingAction(
            action_id=secrets.token_urlsafe(18),
            user_id=user_id,
            kind=kind,
            payload=dict(payload),
            created_at=now,
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._purge_unlocked(now)
            self._actions[action.action_id] = _Stored(action=action)
        return action

    def peek(self, action_id: str) -> ExpPendingAction | None:
        with self._lock:
            now = time.monotonic()
            self._purge_unlocked(now, keep=action_id)
            stored = self._actions.get(action_id)
            if stored is None or stored.used or stored.action.expires_at <= now:
                if stored is not None and stored.action.expires_at <= now:
                    self._actions.pop(action_id, None)
                return None
            return stored.action

    def consume(
        self, *, action_id: str, user_id: int
    ) -> tuple[ExpPendingOutcome, ExpPendingAction | None]:
        with self._lock:
            now = time.monotonic()
            self._purge_unlocked(now, keep=action_id)
            stored = self._actions.get(action_id)
            if stored is None:
                return ExpPendingOutcome.NOT_FOUND, None
            if stored.used:
                return ExpPendingOutcome.ALREADY_USED, stored.action
            if stored.action.expires_at <= now:
                self._actions.pop(action_id, None)
                return ExpPendingOutcome.EXPIRED, stored.action
            if stored.action.user_id != user_id:
                return ExpPendingOutcome.WRONG_USER, None
            stored.used = True
            self._actions.pop(action_id, None)
            return ExpPendingOutcome.OK, stored.action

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


class NavigationSessionStore:
    """Server-side opaque sessions for search / multi-step navigation state."""

    def __init__(self, *, ttl_seconds: float = 1800.0) -> None:
        self._ttl_seconds = ttl_seconds
        self._sessions: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = Lock()

    def create(self, *, user_id: int, data: dict[str, Any]) -> str:
        session_id = secrets.token_urlsafe(12)
        with self._lock:
            self._purge_unlocked()
            self._sessions[session_id] = (
                time.monotonic() + self._ttl_seconds,
                {"user_id": user_id, **data},
            )
        return session_id

    def get(self, session_id: str, *, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            self._purge_unlocked()
            entry = self._sessions.get(session_id)
            if entry is None:
                return None
            expires_at, data = entry
            if expires_at <= time.monotonic():
                self._sessions.pop(session_id, None)
                return None
            if data.get("user_id") != user_id:
                return None
            return dict(data)

    def update(self, session_id: str, *, user_id: int, data: dict[str, Any]) -> bool:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return False
            expires_at, existing = entry
            if expires_at <= time.monotonic() or existing.get("user_id") != user_id:
                return False
            existing.update(data)
            self._sessions[session_id] = (expires_at, existing)
            return True

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def _purge_unlocked(self) -> None:
        now = time.monotonic()
        stale = [key for key, (expires_at, _) in self._sessions.items() if expires_at <= now]
        for key in stale:
            self._sessions.pop(key, None)
