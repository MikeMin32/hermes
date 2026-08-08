"""Timezone-aware date helpers for the Expiration Registry."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DOT_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_SLASH_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


class DateParseError(ValueError):
    """Raised when a user-supplied date string is invalid or ambiguous."""


def zoneinfo_or_raise(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception as exc:
        raise ValueError("Invalid timezone") from exc


def today_in_timezone(tz_name: str) -> date:
    return datetime.now(tz=zoneinfo_or_raise(tz_name)).date()


def now_in_timezone(tz_name: str) -> datetime:
    return datetime.now(tz=zoneinfo_or_raise(tz_name))


def parse_user_date(raw: str) -> date:
    """Parse a supported user date format into a :class:`date`.

    Accepted forms: ``YYYY-MM-DD``, ``DD.MM.YYYY``, ``DD/MM/YYYY``.
    Impossible calendar dates are rejected (no silent overflow).
    """
    text = (raw or "").strip()
    if not text:
        raise DateParseError("empty")

    match = _ISO_RE.fullmatch(text)
    if match:
        year, month, day = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        return _strict_date(year, month, day)

    match = _DOT_RE.fullmatch(text) or _SLASH_RE.fullmatch(text)
    if match:
        day, month, year = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        return _strict_date(year, month, day)

    raise DateParseError("unsupported format")


def _strict_date(year: int, month: int, day: int) -> date:
    if year < 1970 or year > 2100:
        raise DateParseError("out of range")
    if month < 1 or month > 12:
        raise DateParseError("invalid month")
    max_day = calendar.monthrange(year, month)[1]
    if day < 1 or day > max_day:
        raise DateParseError("invalid day")
    return date(year, month, day)


def format_date_iso(value: date) -> str:
    return value.isoformat()


def format_date_display(value: date) -> str:
    return value.strftime("%d %b %Y")


def add_calendar_months(value: date, months: int) -> date:
    """Add calendar months, clamping the day to the target month's length."""
    if months == 0:
        return value
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def add_calendar_years(value: date, years: int) -> date:
    return add_calendar_months(value, years * 12)


def add_days(value: date, days: int) -> date:
    return value + timedelta(days=days)


def days_until(expiration: date, today: date) -> int:
    return (expiration - today).days


def combine_local_time(day: date, hhmm: str, tz_name: str) -> datetime:
    """Combine a local calendar day with ``HH:MM`` in the configured timezone."""
    hour_s, minute_s = hhmm.split(":", 1)
    hour, minute = int(hour_s), int(minute_s)
    tz = zoneinfo_or_raise(tz_name)
    return datetime.combine(day, time(hour=hour, minute=minute), tzinfo=tz)
