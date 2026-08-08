"""Practical rejection of obviously sensitive user input.

This is not a complete secret detector. It only blocks common private-key
markers and token-assignment patterns so the Expiration Registry does not
become an accidental credentials vault.
"""

from __future__ import annotations

import re

# Markers that strongly indicate secrets or private material.
_MARKER_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"BEGIN PRIVATE KEY",
        r"BEGIN RSA PRIVATE KEY",
        r"BEGIN OPENSSH PRIVATE KEY",
        r"BOT_TOKEN\s*=",
        r"PASSWORD\s*=",
        r"SECRET\s*=",
        r"API_KEY\s*=",
        r"ACCESS_TOKEN\s*=",
        r"PRIVATE_KEY\s*=",
        r"-----BEGIN",
    )
)

# Private / link-local IPv4 patterns (practical infrastructure leak guard).
_PRIVATE_IPV4_RE = re.compile(
    r"(?<!\d)(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}"
    r"|127\.\d{1,3}\.\d{1,3}\.\d{1,3})(?!\d)"
)


class SensitiveInputError(ValueError):
    """Raised when user input looks like it contains secrets."""


def contains_sensitive_markers(text: str | None) -> bool:
    if not text:
        return False
    if any(pattern.search(text) for pattern in _MARKER_PATTERNS):
        return True
    return bool(_PRIVATE_IPV4_RE.search(text))


def reject_sensitive_input(text: str | None, *, field: str = "value") -> str:
    """Return stripped text or raise :class:`SensitiveInputError`."""
    value = (text or "").strip()
    if contains_sensitive_markers(value):
        raise SensitiveInputError(field)
    return value
