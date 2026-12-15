"""Typed application configuration loaded from the environment / `.env`."""

from __future__ import annotations

import os
import re
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values, load_dotenv
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
ENV_DEVELOPMENT_FILE = PROJECT_ROOT / ".env.development"
LOCAL_DIR = PROJECT_ROOT / ".local"

# Proxmox VMIDs are positive integers; reject absurdly large values.
MAX_VMID = 999_999_999

# Production helper paths only — not overridable to arbitrary executables.
VM_CONTROL_HELPER_PATH = "/usr/local/sbin/hermes-vm-control"
VM_LIST_HELPER_PATH = "/usr/local/sbin/hermes-vm-list"
STORAGE_STATUS_HELPER_PATH = "/usr/local/sbin/hermes-storage-status"
DEFAULT_HELPER_PREFIX = ("sudo", "-n")

DEFAULT_DATABASE_PATH = Path("/var/lib/hermes-relay/hermes.db")
PRODUCTION_DATABASE_PATH = DEFAULT_DATABASE_PATH
DEFAULT_TIMEZONE = "UTC"
DEFAULT_REMINDER_NOTIFICATION_TIME = "07:30"
DEFAULT_REMINDER_START_DAYS_BEFORE = 7
# Legacy default kept only for migrating old reminder_rules rows.
DEFAULT_REMINDER_OFFSETS = (DEFAULT_REMINDER_START_DAYS_BEFORE,)
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# Scheduler may poll this often in development; notification frequency stays daily.
MIN_REMINDER_CHECK_INTERVAL_SECONDS = 30


class HermesEnvironment(StrEnum):
    """Explicit runtime environment. Never inferred from missing helpers."""

    DEVELOPMENT = "development"
    PRODUCTION = "production"
    TEST = "test"


class ConfigurationError(RuntimeError):
    """Raised when the configuration is missing or invalid.

    The message is safe to print: it never contains the bot token or raw env blobs.
    """


def _split_csv(raw: str | None) -> list[str]:
    """Split a comma separated env value, dropping blanks and stray whitespace."""
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def parse_hermes_env(raw: str | None) -> HermesEnvironment:
    """Parse ``HERMES_ENV``. Missing values default to production (fail-closed)."""
    if raw is None or not str(raw).strip():
        return HermesEnvironment.PRODUCTION
    value = str(raw).strip().lower()
    try:
        return HermesEnvironment(value)
    except ValueError as exc:
        raise ConfigurationError(
            "HERMES_ENV must be one of: development, production, test."
        ) from exc


def parse_allowed_user_ids(raw: str | None) -> frozenset[int]:
    """Parse ``ALLOWED_USER_IDS`` into a set of integers."""
    parsed: set[int] = set()
    for part in _split_csv(raw):
        try:
            user_id = int(part)
        except ValueError as exc:
            raise ConfigurationError("ALLOWED_USER_IDS contains a non-numeric entry.") from exc
        if user_id <= 0:
            raise ConfigurationError("ALLOWED_USER_IDS contains a non-positive entry.")
        parsed.add(user_id)
    return frozenset(parsed)


def parse_vm_allowlist(raw: str | None) -> frozenset[int]:
    """Parse a mandatory comma-separated VMID allowlist.

    Fail closed: missing, empty, or malformed input raises
    :class:`ConfigurationError`. Duplicates are normalized away.
    """
    if raw is None or not str(raw).strip():
        raise ConfigurationError(
            "HERMES_VM_ALLOWLIST is required and must contain at least one "
            "positive integer VM ID (for example HERMES_VM_ALLOWLIST=101,102,107)."
        )

    parts = _split_csv(raw)
    if not parts:
        raise ConfigurationError(
            "HERMES_VM_ALLOWLIST is required and must contain at least one "
            "positive integer VM ID (for example HERMES_VM_ALLOWLIST=101,102,107)."
        )

    allowed: set[int] = set()
    for part in parts:
        # Strict: digits only, no signs, no floats, no leading zeros, no ranges.
        if not part.isdigit() or (len(part) > 1 and part.startswith("0")):
            raise ConfigurationError(
                "HERMES_VM_ALLOWLIST contains an invalid VM ID. "
                "Use comma-separated positive integers only."
            )
        value = int(part)
        if value <= 0 or value > MAX_VMID:
            raise ConfigurationError("HERMES_VM_ALLOWLIST contains an out-of-range VM ID.")
        allowed.add(value)

    if not allowed:
        raise ConfigurationError(
            "HERMES_VM_ALLOWLIST is required and must contain at least one positive integer VM ID."
        )
    return frozenset(allowed)


def parse_reminder_offsets(
    raw: str | None, *, default: tuple[int, ...] = DEFAULT_REMINDER_OFFSETS
) -> tuple[int, ...]:
    if raw is None or not str(raw).strip():
        return default
    values: list[int] = []
    for part in _split_csv(raw):
        try:
            value = int(part)
        except ValueError as exc:
            raise ConfigurationError(
                "REMINDER_DEFAULT_OFFSETS contains a non-integer entry."
            ) from exc
        if value < 0 or value > 3650:
            raise ConfigurationError(
                "REMINDER_DEFAULT_OFFSETS contains an out-of-range day offset."
            )
        values.append(value)
    if not values:
        raise ConfigurationError("REMINDER_DEFAULT_OFFSETS must contain at least one offset.")
    if len(values) > 20:
        raise ConfigurationError("REMINDER_DEFAULT_OFFSETS has too many entries.")
    # Normalize: unique, descending for display consistency in settings.
    return tuple(sorted(set(values), reverse=True))


def parse_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError("Boolean setting has an invalid value.")


def is_production_database_path(path: Path) -> bool:
    """Return True when *path* is the production SQLite location."""
    if str(path) == ":memory:":
        return False
    try:
        return path.expanduser().resolve() == PRODUCTION_DATABASE_PATH.resolve()
    except OSError:
        return path.expanduser() == PRODUCTION_DATABASE_PATH


def is_under_local_dir(path: Path) -> bool:
    """Return True when *path* resolves under the repository ``.local/`` directory."""
    if str(path) == ":memory:":
        return False
    try:
        resolved = path.expanduser().resolve()
        local_root = LOCAL_DIR.resolve()
        resolved.relative_to(local_root)
        return True
    except (OSError, ValueError):
        return False


def resolve_database_path(raw: str | Path) -> Path:
    """Resolve a database path; relative paths are rooted at the project directory."""
    text = str(raw).strip()
    if text == ":memory:":
        return Path(":memory:")
    path = Path(text).expanduser()
    if not path.is_absolute():
        return (PROJECT_ROOT / path).resolve()
    return path.resolve()


def validate_development_database_path(path: Path) -> None:
    """Refuse development mode pointing at production or non-local databases."""
    if str(path) == ":memory:":
        raise ConfigurationError(
            "HERMES_DATABASE_PATH=:memory: is not allowed for development mode."
        )
    if is_production_database_path(path):
        raise ConfigurationError(
            "Development mode refuses the production database path "
            "(/var/lib/hermes-relay/hermes.db)."
        )
    # Reject other obvious system locations even if not the exact production file.
    parts = {part.lower() for part in path.parts}
    if "var" in parts and "lib" in parts:
        raise ConfigurationError(
            "Development mode refuses database paths under system directories such as /var/lib/."
        )
    if not is_under_local_dir(path):
        raise ConfigurationError(
            "Development mode requires HERMES_DATABASE_PATH under the repository "
            ".local/ directory (for example ./.local/hermes-dev.db)."
        )


def apply_dotenv_precedence(
    *,
    env_file: Path | None = ENV_FILE,
    development_file: Path | None = ENV_DEVELOPMENT_FILE,
) -> None:
    """Load dotenv files with documented precedence.

    Precedence (highest wins):

    1. Process environment variables already set in the OS/shell
    2. Optional ``.env.development`` (non-secret local overrides)
    3. ``.env`` (secrets such as ``BOT_TOKEN`` / ``ALLOWED_USER_IDS`` and base config)

    Neither file is rewritten. Missing files are skipped.
    """
    pre_existing = set(os.environ)
    if env_file is not None and env_file.is_file():
        load_dotenv(env_file, override=False)
    if development_file is not None and development_file.is_file():
        for key, value in dotenv_values(development_file).items():
            if key is None or value is None:
                continue
            if key in pre_existing:
                continue
            os.environ[key] = value


class Settings(BaseModel):
    """Validated runtime settings.

    ``BOT_TOKEN`` is wrapped in :class:`SecretStr` so that accidental logging or
    ``repr()`` of the settings object cannot leak it.
    """

    model_config = {"frozen": True, "extra": "forbid"}

    hermes_env: HermesEnvironment = HermesEnvironment.PRODUCTION
    vm_feature_enabled: bool = True

    bot_token: SecretStr
    allowed_user_ids: frozenset[int]
    vm_allowlist: frozenset[int] = frozenset()

    vm_control_helper: str = VM_CONTROL_HELPER_PATH
    vm_list_helper: str = VM_LIST_HELPER_PATH
    storage_status_helper: str = STORAGE_STATUS_HELPER_PATH
    helper_command_prefix: tuple[str, ...] = DEFAULT_HELPER_PREFIX

    command_timeout_seconds: float = Field(default=120.0, gt=0)
    proxmox_action_timeout_seconds: float = Field(default=120.0, gt=0)

    pending_action_ttl_seconds: float = Field(default=45.0, gt=0, le=300)
    rate_limit_max_calls: int = Field(default=3, ge=1, le=10)
    rate_limit_window_seconds: float = Field(default=60.0, ge=30, le=3600)
    # Helper-backed VM list/details reads (separate from privileged action limit).
    vm_read_rate_limit_max_calls: int = Field(default=10, ge=1, le=60)
    vm_read_rate_limit_window_seconds: float = Field(default=60.0, ge=30, le=3600)
    # Lightweight Server Status open/refresh reads (local /proc + disk_usage).
    status_read_rate_limit_max_calls: int = Field(default=10, ge=1, le=60)
    status_read_rate_limit_window_seconds: float = Field(default=60.0, ge=30, le=3600)

    database_path: Path = DEFAULT_DATABASE_PATH
    timezone: str = DEFAULT_TIMEZONE
    expiring_soon_days: int = Field(default=30, ge=1, le=365)
    reminder_check_interval_seconds: int = Field(
        default=300, ge=MIN_REMINDER_CHECK_INTERVAL_SECONDS, le=3600
    )
    reminder_notification_time: str = DEFAULT_REMINDER_NOTIFICATION_TIME
    reminder_start_days_before: int = Field(
        default=DEFAULT_REMINDER_START_DAYS_BEFORE, ge=0, le=365
    )
    # Legacy fields retained for old reminder_rules rows / migrations.
    reminder_default_offsets: tuple[int, ...] = DEFAULT_REMINDER_OFFSETS
    reminder_daily_after_expiration: bool = True
    reminder_catchup_window_hours: int = Field(default=36, ge=1, le=168)
    expiration_page_size: int = Field(default=8, ge=5, le=10)
    expiration_notes_max_length: int = Field(default=500, ge=50, le=2000)
    expiration_name_max_length: int = Field(default=80, ge=1, le=200)
    expiration_search_min_length: int = Field(default=2, ge=1, le=10)
    expiration_search_max_length: int = Field(default=64, ge=8, le=128)
    reminder_max_offsets: int = Field(default=20, ge=1, le=50)

    log_level: str = "INFO"
    vm_control_url: str | None = None
    vm_control_token: SecretStr | None = None

    @field_validator("vm_control_url", mode="before")
    @classmethod
    def _validate_vm_control_url(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        parsed = urlparse(text)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "VM_CONTROL_URL must be an absolute http(s) URL without credentials"
            )
        return text.rstrip("/")

    @field_validator("vm_control_token", mode="before")
    @classmethod
    def _validate_vm_control_token(cls, value: object) -> SecretStr | None:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            text = value.get_secret_value().strip()
        else:
            text = str(value).strip()
        if not text:
            return None
        return SecretStr(text)

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        level = str(value).strip().upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if level not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return level

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        name = value.strip()
        try:
            ZoneInfo(name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("HERMES_TIMEZONE is not a valid IANA timezone") from exc
        return name

    @field_validator("reminder_notification_time")
    @classmethod
    def _validate_notification_time(cls, value: str) -> str:
        text = value.strip()
        match = _TIME_RE.fullmatch(text)
        if not match:
            raise ValueError("REMINDER_NOTIFICATION_TIME must be HH:MM")
        return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"

    @field_validator("reminder_default_offsets")
    @classmethod
    def _validate_offsets(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if not value:
            raise ValueError("reminder_default_offsets must not be empty")
        cleaned = tuple(sorted(set(int(v) for v in value), reverse=True))
        for offset in cleaned:
            if offset < 0 or offset > 3650:
                raise ValueError("reminder offset out of range")
        return cleaned

    @field_validator("database_path", mode="before")
    @classmethod
    def _validate_database_path(cls, value: object) -> Path:
        path = Path(str(value)).expanduser()
        if str(path) != ":memory:" and not path.is_absolute():
            raise ValueError("HERMES_DATABASE_PATH must be an absolute path")
        return path

    @field_validator("vm_control_helper")
    @classmethod
    def _validate_control_helper(cls, value: str) -> str:
        path = value.strip()
        if path != VM_CONTROL_HELPER_PATH:
            raise ValueError(f"VM_CONTROL_HELPER must be exactly {VM_CONTROL_HELPER_PATH}")
        return path

    @field_validator("vm_list_helper")
    @classmethod
    def _validate_list_helper(cls, value: str) -> str:
        path = value.strip()
        if path != VM_LIST_HELPER_PATH:
            raise ValueError(f"VM_LIST_HELPER must be exactly {VM_LIST_HELPER_PATH}")
        return path

    @field_validator("storage_status_helper")
    @classmethod
    def _validate_storage_helper(cls, value: str) -> str:
        path = value.strip()
        if path != STORAGE_STATUS_HELPER_PATH:
            raise ValueError(f"STORAGE_STATUS_HELPER must be exactly {STORAGE_STATUS_HELPER_PATH}")
        return path

    @field_validator("helper_command_prefix")
    @classmethod
    def _validate_helper_prefix(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        # Production: sudo -n. Empty prefix is rejected at load time for safety
        # except when explicitly allowed for isolated unit tests via the model,
        # or when the VM feature is disabled (validated in model_validator).
        if value and value != DEFAULT_HELPER_PREFIX:
            raise ValueError("helper_command_prefix must be empty or exactly ('sudo', '-n')")
        return value

    @field_validator("vm_allowlist")
    @classmethod
    def _validate_allowlist_entries(cls, value: frozenset[int]) -> frozenset[int]:
        for vmid in value:
            if not isinstance(vmid, int) or isinstance(vmid, bool):
                raise ValueError("vm_allowlist entries must be integers")
            if vmid <= 0 or vmid > MAX_VMID:
                raise ValueError("vm_allowlist contains an out-of-range VM ID")
        return value

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> Settings:
        if self.vm_feature_enabled:
            if not self.vm_allowlist:
                raise ValueError("vm_allowlist must contain at least one VM ID")
            if not self.helper_command_prefix:
                # Empty prefix is only for unit tests that construct Settings with
                # vm_feature_enabled=True and helper_command_prefix=(). load_settings
                # still rejects empty HELPER_COMMAND_PREFIX when the VM feature is on.
                pass
        if self.hermes_env == HermesEnvironment.DEVELOPMENT:
            validate_development_database_path(self.database_path)
        return self

    def proxy_sync_configured(self) -> bool:
        return bool(self.vm_control_url and self.vm_control_token)

    def is_authorized(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.allowed_user_ids

    def is_allowed_vmid(self, vmid: int) -> bool:
        return self.vm_feature_enabled and vmid in self.vm_allowlist


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number.") from exc


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer.") from exc


def load_settings(
    env_file: Path | None = ENV_FILE,
    *,
    development_file: Path | None = ENV_DEVELOPMENT_FILE,
    root_vm_allowlist_path: Path | None = None,
) -> Settings:
    """Load and validate settings, failing fast with a readable message.

    When ``HERMES_ENV=production`` and the VM feature is enabled, the root-owned
    helper allowlist must exactly match ``HERMES_VM_ALLOWLIST``. Pass
    ``root_vm_allowlist_path`` only in tests; production uses
    ``/etc/hermes-relay/allowed-vms``.
    """
    apply_dotenv_precedence(env_file=env_file, development_file=development_file)

    hermes_env = parse_hermes_env(_env("HERMES_ENV"))
    # Default fail-closed: VM feature on unless explicitly disabled.
    vm_feature_enabled = parse_bool(_env("HERMES_VM_FEATURE_ENABLED"), default=True)

    token = _env("BOT_TOKEN")
    if not token:
        raise ConfigurationError(
            "BOT_TOKEN is not set. Copy .env.example to .env and set BOT_TOKEN "
            "to the token issued by @BotFather."
        )
    if ":" not in token:
        raise ConfigurationError(
            "BOT_TOKEN does not look like a Telegram bot token "
            "(expected the form <bot_id>:<secret>). The value is not shown for safety."
        )

    allowed = parse_allowed_user_ids(_env("ALLOWED_USER_IDS"))
    if not allowed:
        raise ConfigurationError(
            "ALLOWED_USER_IDS is empty. Set at least one numeric Telegram user ID."
        )

    if vm_feature_enabled:
        # Mandatory fail-closed VM allowlist — no implicit "all VMs" mode.
        vm_allowlist = parse_vm_allowlist(_env("HERMES_VM_ALLOWLIST"))
        prefix_raw = _env("HELPER_COMMAND_PREFIX", "sudo,-n")
        prefix = tuple(_split_csv(prefix_raw))
        if not prefix:
            raise ConfigurationError(
                "HELPER_COMMAND_PREFIX must be set to sudo,-n when the VM feature is enabled."
            )
    else:
        vm_allowlist = frozenset()
        prefix = ()

    vm_control_url = _env("VM_CONTROL_URL")
    vm_control_token = _env("VM_CONTROL_TOKEN")
    if (vm_control_url is None) != (vm_control_token is None):
        raise ConfigurationError(
            "VM_CONTROL_URL and VM_CONTROL_TOKEN must both be set, or both left unset."
        )

    database_raw = _env("HERMES_DATABASE_PATH", str(DEFAULT_DATABASE_PATH)) or str(
        DEFAULT_DATABASE_PATH
    )
    try:
        database_path = resolve_database_path(database_raw)
    except OSError as exc:
        raise ConfigurationError("HERMES_DATABASE_PATH could not be resolved.") from exc

    if hermes_env == HermesEnvironment.DEVELOPMENT:
        validate_development_database_path(database_path)

    try:
        settings = Settings(
            hermes_env=hermes_env,
            vm_feature_enabled=vm_feature_enabled,
            bot_token=SecretStr(token),
            allowed_user_ids=allowed,
            vm_allowlist=vm_allowlist,
            vm_control_helper=VM_CONTROL_HELPER_PATH,
            vm_list_helper=VM_LIST_HELPER_PATH,
            storage_status_helper=STORAGE_STATUS_HELPER_PATH,
            helper_command_prefix=prefix,
            command_timeout_seconds=_env_float("COMMAND_TIMEOUT_SECONDS", 120.0),
            proxmox_action_timeout_seconds=_env_float("PROXMOX_ACTION_TIMEOUT_SECONDS", 120.0),
            pending_action_ttl_seconds=_env_float("PENDING_ACTION_TTL_SECONDS", 45.0),
            rate_limit_max_calls=_env_int("RATE_LIMIT_MAX_CALLS", 3),
            rate_limit_window_seconds=_env_float("RATE_LIMIT_WINDOW_SECONDS", 60.0),
            vm_read_rate_limit_max_calls=_env_int("VM_READ_RATE_LIMIT_MAX_CALLS", 10),
            vm_read_rate_limit_window_seconds=_env_float("VM_READ_RATE_LIMIT_WINDOW_SECONDS", 60.0),
            status_read_rate_limit_max_calls=_env_int("STATUS_READ_RATE_LIMIT_MAX_CALLS", 10),
            status_read_rate_limit_window_seconds=_env_float(
                "STATUS_READ_RATE_LIMIT_WINDOW_SECONDS", 60.0
            ),
            database_path=database_path,
            timezone=_env("HERMES_TIMEZONE", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE,
            expiring_soon_days=_env_int("EXPIRING_SOON_DAYS", 30),
            reminder_check_interval_seconds=_env_int("REMINDER_CHECK_INTERVAL_SECONDS", 300),
            reminder_notification_time=_env(
                "REMINDER_NOTIFICATION_TIME", DEFAULT_REMINDER_NOTIFICATION_TIME
            )
            or DEFAULT_REMINDER_NOTIFICATION_TIME,
            reminder_start_days_before=_env_int(
                "REMINDER_START_DAYS_BEFORE", DEFAULT_REMINDER_START_DAYS_BEFORE
            ),
            reminder_default_offsets=parse_reminder_offsets(
                _env("REMINDER_DEFAULT_OFFSETS"),
                default=DEFAULT_REMINDER_OFFSETS,
            ),
            reminder_daily_after_expiration=parse_bool(
                _env("REMINDER_DAILY_AFTER_EXPIRATION"), default=True
            ),
            reminder_catchup_window_hours=_env_int("REMINDER_CATCHUP_WINDOW_HOURS", 36),
            expiration_page_size=_env_int("EXPIRATION_PAGE_SIZE", 8),
            expiration_notes_max_length=_env_int("EXPIRATION_NOTES_MAX_LENGTH", 500),
            log_level=_env("LOG_LEVEL", "INFO") or "INFO",
            vm_control_url=vm_control_url,
            vm_control_token=vm_control_token,
        )
    except ValidationError as exc:
        # Avoid dumping raw env values; keep loc + msg only.
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigurationError(f"Invalid configuration: {details}") from exc

    # Imported lazily to keep settings bootstrapping free of circular imports.
    from config.root_allowlist import verify_production_vm_allowlists

    verify_production_vm_allowlists(settings, root_allowlist_path=root_vm_allowlist_path)
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return load_settings()
