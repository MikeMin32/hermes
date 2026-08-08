"""Structured logging setup and the infrastructure audit trail."""

from __future__ import annotations

import logging
import sys
from typing import Any

from utils.sanitization import sanitize

AUDIT_LOGGER_NAME = "hermes.audit"

_LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_AUDIT_FORMAT = "%(asctime)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class SanitizingFormatter(logging.Formatter):
    """Formatter that redacts secrets from the fully rendered log line.

    Applied as the last step so that credentials cannot slip through via
    exception text, ``%`` arguments or third-party library messages.
    """

    def format(self, record: logging.LogRecord) -> str:
        return sanitize(super().format(record))


def setup_logging(level: str = "INFO") -> None:
    """Configure root and audit logging. Safe to call more than once."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    root = logging.getLogger()
    root.setLevel(numeric_level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(SanitizingFormatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
    root.addHandler(stream)

    audit = logging.getLogger(AUDIT_LOGGER_NAME)
    audit.setLevel(logging.INFO)
    audit.propagate = False
    for handler in list(audit.handlers):
        audit.removeHandler(handler)
    audit_stream = logging.StreamHandler(sys.stdout)
    audit_stream.setFormatter(SanitizingFormatter(_AUDIT_FORMAT, datefmt=_DATE_FORMAT))
    audit.addHandler(audit_stream)

    # aiogram is chatty about every polling cycle at INFO level.
    logging.getLogger("aiogram.event").setLevel(max(numeric_level, logging.WARNING))


def get_audit_logger() -> logging.Logger:
    return logging.getLogger(AUDIT_LOGGER_NAME)


def log_action(
    *,
    user_id: int | None,
    username: str | None,
    action: str,
    vmid: int | None = None,
    result: str,
    duration_seconds: float | None = None,
    request_id: str | None = None,
    error: str | None = None,
    **extra: Any,
) -> None:
    """Append one pipe-delimited line to the audit trail.

    Store only safe metadata: user id, operation, VMID, request id, result
    category and duration. Never pass raw command output into ``error`` or
    ``extra``.
    """
    fields = [
        f"user_id={user_id if user_id is not None else '-'}",
        f"username={sanitize(username) if username else '-'}",
        f"action={action}",
    ]
    if vmid is not None:
        fields.append(f"vmid={vmid}")
    if request_id:
        fields.append(f"request_id={sanitize(request_id)}")
    fields.append(f"result={result}")
    if duration_seconds is not None:
        fields.append(f"duration={duration_seconds:.2f}s")
    for key, value in extra.items():
        # Refuse keys that often carry sensitive payloads.
        if key.lower() in {"stdout", "stderr", "output", "command", "ip", "name"}:
            continue
        fields.append(f"{key}={sanitize(str(value))}")
    if error:
        fields.append(f"error={sanitize(error)}")

    get_audit_logger().info(" | ".join(fields))
