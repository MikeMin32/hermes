#!/usr/bin/env python3
"""Seed safe fake Expiration Registry data for local development only.

Hard safety checks (refuse to run otherwise):

* ``HERMES_ENV`` must be ``development``
* database path must resolve under the repository ``.local/`` directory
* production / system database paths are refused
* never touches VM functionality, root, or sudo

Usage:

    python scripts/seed_dev_data.py
    python scripts/seed_dev_data.py --reset
    python scripts/seed_dev_data.py --mode reminders
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import (  # noqa: E402
    LOCAL_DIR,
    ConfigurationError,
    HermesEnvironment,
    Settings,
    apply_dotenv_precedence,
    is_production_database_path,
    is_under_local_dir,
    load_settings,
    resolve_database_path,
)
from models.expiration import (  # noqa: E402
    ItemType,
    ReminderMode,
    RenewalUnit,
)
from services.container import build_services  # noqa: E402

SEED_USER_ID = 900001
SEED_MARKER = "[dev-seed]"


@dataclass(frozen=True, slots=True)
class SeedSpec:
    key: str
    item_type: ItemType
    display_name: str
    day_offset: int
    renewal_period_value: int | None
    renewal_period_unit: RenewalUnit
    reminder_mode: ReminderMode
    notes: str | None
    status: str = "active"  # active | paused | archived


def _utc_today() -> date:
    return datetime.now(tz=timezone.utc).date()


def _specs(*, mode: str) -> list[SeedSpec]:
    """Build deterministic fake records relative to the current UTC date."""
    specs: list[SeedSpec] = []

    # 12 proxies for pagination (page size default 8).
    proxy_offsets = (-5, -1, 0, 1, 3, 6, 7, 10, 14, 30, 45, 60)
    for index, offset in enumerate(proxy_offsets, start=1):
        letter = chr(ord("A") + index - 1)
        specs.append(
            SeedSpec(
                key=f"proxy-{index:02d}",
                item_type=ItemType.PROXY,
                display_name=f"Test Proxy {letter}",
                day_offset=offset,
                renewal_period_value=30 if index % 2 else None,
                renewal_period_unit=RenewalUnit.DAYS if index % 2 else RenewalUnit.NONE,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} pagination proxy #{index}" if index <= 2 else None,
            )
        )

    specs.extend(
        [
            SeedSpec(
                key="device-alpha",
                item_type=ItemType.DEVICE,
                display_name="Test Device Alpha",
                day_offset=7,
                renewal_period_value=12,
                renewal_period_unit=RenewalUnit.MONTHS,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} harmless device note",
            ),
            SeedSpec(
                key="device-paused",
                item_type=ItemType.DEVICE,
                display_name="Test Device Paused",
                day_offset=3,
                renewal_period_value=None,
                renewal_period_unit=RenewalUnit.NONE,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} paused inside 7-day window",
                status="paused",
            ),
            SeedSpec(
                key="subscription-alpha",
                item_type=ItemType.SUBSCRIPTION,
                display_name="Test Subscription Alpha",
                day_offset=6,
                renewal_period_value=1,
                renewal_period_unit=RenewalUnit.YEARS,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} inside reminder window",
            ),
            SeedSpec(
                key="subscription-none",
                item_type=ItemType.SUBSCRIPTION,
                display_name="Test Subscription Quiet",
                day_offset=2,
                renewal_period_value=None,
                renewal_period_unit=RenewalUnit.NONE,
                reminder_mode=ReminderMode.NONE,
                notes=f"{SEED_MARKER} reminders disabled inside window",
            ),
            SeedSpec(
                key="domain-alpha",
                item_type=ItemType.DOMAIN,
                display_name="example-test.invalid",
                day_offset=3,
                renewal_period_value=1,
                renewal_period_unit=RenewalUnit.YEARS,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} fake domain (.invalid)",
            ),
            SeedSpec(
                key="domain-archived",
                item_type=ItemType.DOMAIN,
                display_name="archived-test.invalid",
                day_offset=2,
                renewal_period_value=None,
                renewal_period_unit=RenewalUnit.NONE,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} archived inside 7-day window",
                status="archived",
            ),
            SeedSpec(
                key="server-alpha",
                item_type=ItemType.SERVER,
                display_name="Test Server Alpha",
                day_offset=10,
                renewal_period_value=90,
                renewal_period_unit=RenewalUnit.DAYS,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} outside 7-day window (should not notify)",
            ),
            SeedSpec(
                key="other-license",
                item_type=ItemType.OTHER,
                display_name="Test License Alpha",
                day_offset=45,
                renewal_period_value=None,
                renewal_period_unit=RenewalUnit.NONE,
                reminder_mode=ReminderMode.GLOBAL,
                notes=f"{SEED_MARKER} beyond expiring-soon window",
            ),
        ]
    )

    if mode in {"reminders", "all"}:
        specs.extend(
            [
                SeedSpec(
                    key="reminder-outside",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder Outside Window",
                    day_offset=10,
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expires in 10 days — no digest",
                ),
                SeedSpec(
                    key="reminder-seven",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder In Seven Days",
                    day_offset=7,
                    renewal_period_value=30,
                    renewal_period_unit=RenewalUnit.DAYS,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expires in 7 days",
                ),
                SeedSpec(
                    key="reminder-six",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder In Six Days",
                    day_offset=6,
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expires in 6 days",
                ),
                SeedSpec(
                    key="reminder-tomorrow",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder Tomorrow",
                    day_offset=1,
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expires tomorrow",
                ),
                SeedSpec(
                    key="reminder-today",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder Today",
                    day_offset=0,
                    renewal_period_value=30,
                    renewal_period_unit=RenewalUnit.DAYS,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expires today",
                ),
                SeedSpec(
                    key="reminder-yesterday",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder Yesterday",
                    day_offset=-1,
                    renewal_period_value=None,
                    renewal_period_unit=RenewalUnit.NONE,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} expired yesterday",
                ),
                SeedSpec(
                    key="reminder-overdue",
                    item_type=ItemType.OTHER,
                    display_name="Test Reminder Overdue",
                    day_offset=-4,
                    renewal_period_value=30,
                    renewal_period_unit=RenewalUnit.DAYS,
                    reminder_mode=ReminderMode.GLOBAL,
                    notes=f"{SEED_MARKER} overdue several days",
                ),
            ]
        )

    seen: set[str] = set()
    unique: list[SeedSpec] = []
    for spec in specs:
        if spec.key in seen:
            continue
        seen.add(spec.key)
        unique.append(spec)
    return unique


def _refuse(message: str) -> None:
    print(f"Refusing to seed: {message}", file=sys.stderr)
    raise SystemExit(2)


def assert_safe_to_seed(settings: Settings) -> None:
    """Raise SystemExit if seeding would be unsafe."""
    if settings.hermes_env != HermesEnvironment.DEVELOPMENT:
        _refuse(f"HERMES_ENV must be development (got {settings.hermes_env.value}).")
    if is_production_database_path(settings.database_path):
        _refuse("production database path is not allowed.")
    if not is_under_local_dir(settings.database_path):
        _refuse("database path must resolve under the repository .local/ directory.")
    try:
        settings.database_path.resolve().relative_to(LOCAL_DIR.resolve())
    except ValueError:
        _refuse("database path escaped .local/ after resolve.")
    if os.geteuid() == 0:
        _refuse("refusing to run as root.")


def reset_development_database(settings: Settings) -> None:
    """Delete only the configured development database files under ``.local/``."""
    assert_safe_to_seed(settings)
    path = settings.database_path.resolve()
    local_root = LOCAL_DIR.resolve()
    path.relative_to(local_root)
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm"), Path(f"{path}-journal")):
        if candidate.is_file():
            candidate.unlink()
            print(f"Removed {candidate.relative_to(PROJECT_ROOT)}")


async def _existing_names(services) -> set[str]:
    rows = await services.database.fetchall(
        "SELECT display_name FROM expiration_items",
    )
    return {str(row["display_name"]) for row in rows}


async def seed(settings: Settings, *, mode: str) -> int:
    assert_safe_to_seed(settings)
    LOCAL_DIR.mkdir(mode=0o750, parents=True, exist_ok=True)

    services = build_services(settings)
    assert services.proxmox is None
    assert services.vm_control is None

    await services.database.initialize()
    await services.expiration.ensure_global_rules()

    today = _utc_today()
    existing = await _existing_names(services)
    created = 0
    skipped = 0

    for spec in _specs(mode=mode):
        if spec.display_name in existing:
            skipped += 1
            continue
        item = await services.expiration.create_record(
            user_id=SEED_USER_ID,
            item_type=spec.item_type,
            display_name=spec.display_name,
            expiration_date=today + timedelta(days=spec.day_offset),
            renewal_period_value=spec.renewal_period_value,
            renewal_period_unit=spec.renewal_period_unit,
            reminder_mode=spec.reminder_mode,
            notes=spec.notes,
        )
        if spec.status == "paused":
            await services.expiration.pause(user_id=SEED_USER_ID, item_id=item.id)
        elif spec.status == "archived":
            await services.expiration.archive(user_id=SEED_USER_ID, item_id=item.id)
        created += 1
        existing.add(spec.display_name)

    await services.database.close()
    print(f"Seed complete ({mode}): created={created} skipped={skipped}")
    return created


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed Hermes local development data.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the development database under .local/ then reseed.",
    )
    parser.add_argument(
        "--mode",
        choices=("basic", "reminders", "all"),
        default="all",
        help="Seed profile (default: all).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    apply_dotenv_precedence()
    os.environ.setdefault("HERMES_ENV", "development")
    os.environ.setdefault("HERMES_VM_FEATURE_ENABLED", "false")
    os.environ.setdefault("HERMES_DATABASE_PATH", "./.local/hermes-dev.db")

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    resolved = resolve_database_path(settings.database_path)
    if not is_under_local_dir(resolved):
        _refuse("database path must be under .local/.")

    if args.reset:
        reset_development_database(settings)

    asyncio.run(seed(settings, mode=args.mode))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
