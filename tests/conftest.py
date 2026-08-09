"""Shared test fixtures.

No test touches a real Proxmox node or the real Telegram API: settings are
constructed directly and subprocess execution is mocked.
"""

from __future__ import annotations

import logging
import sys
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import HermesEnvironment, Settings
from database.connection import Database
from repositories.expiration_repository import ExpirationRepository
from repositories.reminder_repository import ReminderRepository
from services.container import ServiceContainer, build_services
from services.expiration_service import ExpirationService
from services.reminder_service import ReminderService
from utils.logging import get_audit_logger


def make_settings(**overrides: object) -> Settings:
    """Build a Settings instance with production-like defaults."""
    db_path = overrides.pop(
        "database_path",
        Path(tempfile.mkdtemp(prefix="hermes-test-")) / "hermes.db",
    )
    values: dict[str, object] = {
        "hermes_env": HermesEnvironment.TEST,
        "vm_feature_enabled": True,
        "bot_token": SecretStr("123456789:AAExampleTokenForTestsOnly"),
        "allowed_user_ids": frozenset({111, 222}),
        "vm_allowlist": frozenset({101, 108}),
        # Empty prefix for unit tests that mock run_command (no real sudo).
        "helper_command_prefix": (),
        "rate_limit_max_calls": 3,
        "rate_limit_window_seconds": 60.0,
        "vm_read_rate_limit_max_calls": 10,
        "vm_read_rate_limit_window_seconds": 60.0,
        "status_read_rate_limit_max_calls": 10,
        "status_read_rate_limit_window_seconds": 60.0,
        "database_path": db_path,
        "timezone": "UTC",
        "reminder_notification_time": "07:30",
        "reminder_start_days_before": 7,
        "reminder_check_interval_seconds": 60,
        "reminder_catchup_window_hours": 36,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def database(tmp_path: Path) -> AsyncIterator[Database]:
    db = Database(tmp_path / "hermes.db")
    await db.initialize()
    try:
        yield db
    finally:
        await db.close()


@pytest.fixture
async def services(tmp_path: Path) -> AsyncIterator[ServiceContainer]:
    settings = make_settings(database_path=tmp_path / "hermes.db")
    container = build_services(settings)
    await container.database.initialize()
    await container.expiration.ensure_global_rules()
    try:
        yield container
    finally:
        await container.database.close()


@pytest.fixture
async def expiration_service(database: Database, settings: Settings) -> ExpirationService:
    items = ExpirationRepository(database)
    reminders = ReminderRepository(database)
    service = ExpirationService(settings, items, reminders)
    await service.ensure_global_rules()
    return service


@pytest.fixture
async def reminder_service(
    database: Database, settings: Settings, expiration_service: ExpirationService
) -> ReminderService:
    return ReminderService(
        settings,
        expiration_service,
        ExpirationRepository(database),
        ReminderRepository(database),
    )


class RecordingHandler(logging.Handler):
    """Collects formatted records so audit output can be asserted on."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture
def audit_log() -> Iterator[RecordingHandler]:
    """Capture the audit trail."""
    from utils.logging import SanitizingFormatter

    handler = RecordingHandler()
    handler.setFormatter(SanitizingFormatter("%(message)s"))
    logger = get_audit_logger()
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
