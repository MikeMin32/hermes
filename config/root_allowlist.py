"""Root-owned VM allowlist parsing and production sync checks.

The file ``/etc/hermes-relay/allowed-vms`` is root-owned and readable by the
unprivileged bot (mode 0644). It must never be writable by ``hermes``.
"""

from __future__ import annotations

from pathlib import Path

from config.settings import MAX_VMID, ConfigurationError, HermesEnvironment, Settings

ROOT_VM_ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")


def parse_root_owned_vm_allowlist(path: Path) -> frozenset[int]:
    """Parse the helper allowlist file.

    Fail closed: missing, unreadable, empty, or malformed → ConfigurationError.
    Parsing rules match ``deploy/hermes-vm-control`` / ``deploy/hermes-vm-list``.
    """
    try:
        if not path.is_file():
            raise ConfigurationError(
                "Root VM allowlist is missing. Install /etc/hermes-relay/allowed-vms "
                "(root:root) and ensure it matches HERMES_VM_ALLOWLIST."
            )
        text = path.read_text(encoding="utf-8")
    except ConfigurationError:
        raise
    except OSError as exc:
        raise ConfigurationError(
            "Root VM allowlist is unreadable. Check ownership/permissions on "
            "/etc/hermes-relay/allowed-vms (must be readable by hermes, not writable)."
        ) from exc

    allowed: set[int] = set()
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not line.isdigit() or (len(line) > 1 and line.startswith("0")):
            raise ConfigurationError(
                f"Root VM allowlist is malformed at line {lineno}. "
                "Use one positive integer VM ID per line."
            )
        value = int(line)
        if value <= 0 or value > MAX_VMID:
            raise ConfigurationError(
                f"Root VM allowlist has an out-of-range VM ID at line {lineno}."
            )
        allowed.add(value)

    if not allowed:
        raise ConfigurationError(
            "Root VM allowlist is empty. Add at least one VM ID and match HERMES_VM_ALLOWLIST."
        )
    return frozenset(allowed)


def verify_production_vm_allowlists(
    settings: Settings,
    *,
    root_allowlist_path: Path | None = None,
) -> None:
    """Require exact match between app and root allowlists in production VM mode.

    No-op when not production or when the VM feature is disabled. Never logs or
    raises the raw allowlist contents in a Telegram-facing path — this runs at
    process startup only.
    """
    if settings.hermes_env is not HermesEnvironment.PRODUCTION:
        return
    if not settings.vm_feature_enabled:
        return

    path = root_allowlist_path if root_allowlist_path is not None else ROOT_VM_ALLOWLIST_PATH
    root = parse_root_owned_vm_allowlist(path)
    if root != settings.vm_allowlist:
        only_bot = sorted(settings.vm_allowlist - root)
        only_root = sorted(root - settings.vm_allowlist)
        # Counts only — never dump full infrastructure inventory to stderr if huge,
        # but small differing ID lists are needed for operators to fix sync.
        raise ConfigurationError(
            "HERMES_VM_ALLOWLIST does not match the root-owned helper allowlist at "
            f"{path}. "
            f"only_in_bot={only_bot or '[]'} only_in_root={only_root or '[]'}. "
            "Run deploy/verify-allowlists and fix both sides before starting."
        )
