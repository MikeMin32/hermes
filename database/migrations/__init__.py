"""Schema migrations for the Hermes SQLite database."""

from __future__ import annotations

from collections.abc import Sequence

from database.migrations.m001_initial import upgrade as upgrade_001
from database.migrations.m002_daily_digest_reminders import upgrade as upgrade_002
from database.migrations.m003_vm_control_proxies import upgrade as upgrade_003
from database.migrations.m004_vm_control_links import upgrade as upgrade_004

# Ordered list of (version, upgrade coroutine).
MIGRATIONS: Sequence[tuple[int, object]] = [
    (1, upgrade_001),
    (2, upgrade_002),
    (3, upgrade_003),
    (4, upgrade_004),
]

__all__ = ["MIGRATIONS"]
