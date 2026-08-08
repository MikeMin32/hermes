"""Tests for the root-owned hermes-vm-control helper."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "deploy" / "hermes-vm-control"
SOURCE = HELPER.read_text(encoding="utf-8")


def _run(
    *args: str,
    allowlist: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    full_env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/tmp",
    }
    # Patch allowlist path by writing a temp file and rewriting via env is not
    # supported — helpers hardcode /etc/hermes-relay/allowed-vms. For unit tests
    # we invoke the helper's functions by exec'ing with a monkeypatched path
    # through a wrapper script.
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, str(HELPER), *args],
        check=False,
        capture_output=True,
        text=True,
        env=full_env,
        timeout=10,
        cwd="/",
    )


def _run_with_allowlist(
    tmp_path: Path, *args: str, lines: list[str], qm_script: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a copy of the helper that reads allowlist/qm from tmp_path."""
    allow = tmp_path / "allowed-vms"
    allow.write_text("\n".join(lines) + "\n")
    fake_qm = tmp_path / "qm"
    if qm_script is None:
        qm_script = "#!/bin/sh\nexit 0\n"
    fake_qm.write_text(qm_script)
    fake_qm.chmod(0o755)

    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{allow}")',
    ).replace(
        'QM_BINARY = "/usr/sbin/qm"',
        f'QM_BINARY = "{fake_qm}"',
    )
    script = tmp_path / "hermes-vm-control-test"
    script.write_text(patched)
    script.chmod(0o755)
    return subprocess.run(
        [sys.executable, str(script), *args],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        timeout=10,
        cwd="/",
    )


def test_rejects_missing_args() -> None:
    result = _run()
    assert result.returncode == 2
    assert "invalid_request" in result.stderr


def test_rejects_extra_args(tmp_path: Path) -> None:
    result = _run_with_allowlist(tmp_path, "start", "100", "extra", lines=["100"])
    assert result.returncode == 2


def test_rejects_force_stop_reset_destroy(tmp_path: Path) -> None:
    for op in ("stop", "reset", "destroy", "clone", "migrate", "STOP"):
        result = _run_with_allowlist(tmp_path, op, "100", lines=["100"])
        assert result.returncode == 2, op


def test_rejects_malformed_vmids(tmp_path: Path) -> None:
    adversarial = (
        "",
        "0",
        "-1",
        "1.5",
        "abc",
        "08",
        "00101",
        "VM100",
        "101;id",
        "101 && id",
        "$(id)",
        "`id`",
        "../101",
        "101\n102",
        "101 102",
        "999999999999999999999999",
    )
    for bad in adversarial:
        result = _run_with_allowlist(tmp_path, "start", bad, lines=["100", "101"])
        assert result.returncode == 2, repr(bad)


def test_rejects_invalid_operations(tmp_path: Path) -> None:
    for op in (
        "start;bash",
        "shutdown --force",
        "stop",
        "reset",
        "destroy",
        "delete",
        "migrate",
        "snapshot",
        "--force",
    ):
        result = _run_with_allowlist(tmp_path, op, "100", lines=["100"])
        assert result.returncode == 2, op


def test_missing_allowlist_fails_closed(tmp_path: Path) -> None:
    # Patched path points to a non-existent file.
    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{tmp_path / "missing"}")',
    )
    script = tmp_path / "helper"
    script.write_text(patched)
    result = subprocess.run(
        [sys.executable, str(script), "start", "100"],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=10,
    )
    assert result.returncode == 6
    assert "configuration_error" in result.stderr


def test_empty_allowlist_fails_closed(tmp_path: Path) -> None:
    result = _run_with_allowlist(tmp_path, "start", "100", lines=["# only comments"])
    assert result.returncode == 6


def test_malformed_allowlist_fails_closed(tmp_path: Path) -> None:
    result = _run_with_allowlist(tmp_path, "start", "100", lines=["100", "not-a-number"])
    assert result.returncode == 6


def test_non_allowlisted_rejected(tmp_path: Path) -> None:
    result = _run_with_allowlist(tmp_path, "reboot", "999", lines=["100", "101"])
    assert result.returncode == 3
    assert "not_allowed" in result.stderr


def test_allowlisted_ops_succeed(tmp_path: Path) -> None:
    for op in ("start", "shutdown", "reboot"):
        result = _run_with_allowlist(tmp_path, op, "100", lines=["100"])
        assert result.returncode == 0, op
        assert result.stdout == ""
        assert "success" in result.stderr


def test_no_raw_qm_output(tmp_path: Path) -> None:
    result = _run_with_allowlist(
        tmp_path,
        "shutdown",
        "100",
        lines=["100"],
        qm_script=(
            "#!/bin/sh\necho 'SECRET_STDOUT name=prod-vm 10.0.0.5';\n"
            "echo 'SECRET_STDERR' >&2\nexit 1\n"
        ),
    )
    assert result.returncode == 4
    blob = result.stdout + result.stderr
    assert "SECRET_STDOUT" not in blob
    assert "SECRET_STDERR" not in blob
    assert "prod-vm" not in blob
    assert "10.0.0.5" not in blob


def test_uses_absolute_qm_path(tmp_path: Path) -> None:
    log = tmp_path / "args.log"
    result = _run_with_allowlist(
        tmp_path,
        "reboot",
        "100",
        lines=["100"],
        qm_script=f'#!/bin/sh\necho "$0 $@" > {log}\nexit 0\n',
    )
    assert result.returncode == 0
    recorded = log.read_text().strip().split()
    assert recorded[0].endswith("/qm")
    assert recorded[1:] == ["reboot", "100"]


def test_source_invariants() -> None:
    assert "/opt/hermes" not in SOURCE
    assert "shell=True" not in SOURCE
    assert "os.system" not in SOURCE
    assert "eval(" not in SOURCE
    assert "import hermes" not in SOURCE
    assert "from bot" not in SOURCE
    assert "from services" not in SOURCE
    assert "from config" not in SOURCE
    assert 'QM_BINARY = "/usr/sbin/qm"' in SOURCE
    assert 'frozenset({"start", "shutdown", "reboot"})' in SOURCE
    assert "LD_PRELOAD" in SOURCE
    assert '"stop"' not in SOURCE
    assert '"reset"' not in SOURCE
    assert '"destroy"' not in SOURCE
