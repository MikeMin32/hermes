"""Schema migrations for the Hermes SQLite database."""

from __future__ import annotations

from collections.abc import Sequence

from database.migrations.m001_initial import upgrade as upgrade_001

# Ordered list of (version, upgrade coroutine factory name).
MIGRATIONS: Sequence[tuple[int, object]] = [
    (1, upgrade_001),
]

__all__ = ["MIGRATIONS"]
