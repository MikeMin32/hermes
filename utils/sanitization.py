"""Redaction helpers used before anything reaches a log record or Telegram.

Everything that may have touched a proxy URL, a token or an environment file is
passed through :func:`sanitize` first. The patterns are deliberately broad: a
false positive only costs a redacted substring, while a false negative leaks a
credential.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

REDACTED = "***"

# scheme://user:password@host  ->  scheme://***:***@host
_URL_CREDENTIALS_RE = re.compile(
    r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^:/@\s]+):(?P<password>[^@/\s]+)@"
)

# user:password@host:port with no scheme, the common proxy shorthand.
_BARE_CREDENTIALS_RE = re.compile(
    r"(?<![\w:/])(?P<user>[A-Za-z0-9._%\-]{2,64}):(?P<password>[^\s:@/]{2,128})@"
    r"(?P<host>[A-Za-z0-9.\-]+(?::\d{1,5})?)"
)

# Telegram bot tokens: <digits>:<35+ base64-ish chars>
_TELEGRAM_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{30,}\b")

_SECRET_KEY_NAMES = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "auth",
    "authorization",
    "credential",
    "credentials",
    "proxy_pass",
    "proxy_password",
    "private_key",
    "session_key",
)

# key=value / key: value / "key": "value" assignments of a secret-looking name.
_ASSIGNMENT_RE = re.compile(
    r"(?P<prefix>(?<![\w.])[\"']?(?:{names})[\"']?\s*[=:]\s*)"
    r"(?P<quote>[\"']?)(?P<value>[^\s,;\"'&]+)(?P=quote)".format(
        names="|".join(re.escape(name) for name in _SECRET_KEY_NAMES)
    ),
    re.IGNORECASE,
)

# Long `-p <secret>` / `--password <secret>` style command line flags.
_SECRET_FLAG_RE = re.compile(
    r"(?P<flag>--?(?:password|passwd|pwd|token|secret|api[-_]?key|auth)(?:=|\s+))"
    r"(?P<value>[^\s]+)",
    re.IGNORECASE,
)


def _redact_url_credentials(match: re.Match[str]) -> str:
    return f"{match.group('scheme')}{REDACTED}:{REDACTED}@"


def _redact_bare_credentials(match: re.Match[str]) -> str:
    return f"{REDACTED}:{REDACTED}@{match.group('host')}"


def _redact_assignment(match: re.Match[str]) -> str:
    quote = match.group("quote")
    return f"{match.group('prefix')}{quote}{REDACTED}{quote}"


def _redact_flag(match: re.Match[str]) -> str:
    return f"{match.group('flag')}{REDACTED}"


def sanitize(text: str | None) -> str:
    """Remove credentials and other secret-looking values from ``text``."""
    if not text:
        return ""
    cleaned = _URL_CREDENTIALS_RE.sub(_redact_url_credentials, text)
    cleaned = _BARE_CREDENTIALS_RE.sub(_redact_bare_credentials, cleaned)
    cleaned = _TELEGRAM_TOKEN_RE.sub(REDACTED, cleaned)
    cleaned = _ASSIGNMENT_RE.sub(_redact_assignment, cleaned)
    cleaned = _SECRET_FLAG_RE.sub(_redact_flag, cleaned)
    return cleaned


_SECRET_ARG_FLAGS = frozenset(
    {
        "--password",
        "--passwd",
        "--pwd",
        "--token",
        "--secret",
        "--api-key",
        "--api_key",
        "--apikey",
        "--auth",
        "--credential",
        "--credentials",
    }
)


def sanitize_args(args: Iterable[str]) -> tuple[str, ...]:
    """Sanitize an argument list for logging and result storage.

    Each element is sanitized individually, and the value *following* a
    secret-looking flag is redacted as well — splitting ``--password secret``
    across two arguments must not defeat redaction.
    """
    result: list[str] = []
    redact_next = False
    for raw in args:
        arg = str(raw)
        if redact_next:
            result.append(REDACTED)
            redact_next = False
            continue
        if arg.lower() in _SECRET_ARG_FLAGS:
            redact_next = True
            result.append(arg)
            continue
        result.append(sanitize(arg))
    return tuple(result)


def sanitize_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Redact values whose key looks like a secret, sanitizing the rest."""
    result: dict[str, Any] = {}
    for key, value in mapping.items():
        if any(name in key.lower() for name in _SECRET_KEY_NAMES):
            result[key] = REDACTED
        elif isinstance(value, str):
            result[key] = sanitize(value)
        else:
            result[key] = value
    return result


def summarize_error(text: str | None, limit: int = 300) -> str:
    """Build a short, sanitized single-line error summary.

    Prefers the last non-empty lines of output, which is where Python
    tracebacks and CLI tools put the actual reason.
    """
    cleaned = sanitize(text).strip()
    if not cleaned:
        return ""
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return ""
    interesting = [
        line
        for line in lines
        if not line.startswith(("Traceback (most recent call last)", 'File "', '  File "'))
    ]
    candidates = interesting or lines
    summary = candidates[-1]
    if len(summary) > limit:
        summary = summary[: limit - 1].rstrip() + "…"
    return summary
