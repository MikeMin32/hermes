"""Tests for the root-owned hermes-vm-list helper."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "deploy" / "hermes-vm-list"
SOURCE = HELPER.read_text(encoding="utf-8")


def _run_patched(
    tmp_path: Path,
    *,
    allow_lines: list[str],
    qm_json: str | None = None,
    qm_text: str | None = None,
    extra_args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    allow = tmp_path / "allowed-vms"
    allow.write_text("\n".join(allow_lines) + "\n")
    fake_qm = tmp_path / "qm"
    if qm_json is not None:
        # Respond to --output-format json
        fake_qm.write_text(
            "#!/bin/sh\n"
            'if echo "$*" | grep -q output-format; then\n'
            f"  cat <<'EOF'\n{qm_json}\nEOF\n"
            "  exit 0\n"
            "fi\n"
            "echo fail >&2\n"
            "exit 1\n"
        )
    elif qm_text is not None:
        fake_qm.write_text(
            "#!/bin/sh\n"
            'if echo "$*" | grep -q output-format; then\n'
            "  exit 1\n"
            "fi\n"
            f"cat <<'EOF'\n{qm_text}\nEOF\n"
        )
    else:
        fake_qm.write_text("#!/bin/sh\necho '[]'\n")
    fake_qm.chmod(0o755)

    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{allow}")',
    ).replace(
        'QM_BINARY = "/usr/sbin/qm"',
        f'QM_BINARY = "{fake_qm}"',
    )
    script = tmp_path / "hermes-vm-list-test"
    script.write_text(patched)
    script.chmod(0o755)
    argv = [sys.executable, str(script), *(extra_args or [])]
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        timeout=10,
        cwd="/",
    )


def test_rejects_all_arguments(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["101"], extra_args=["101"])
    assert result.returncode == 2
    assert "invalid_request" in result.stderr


def test_returns_only_safe_fields(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {
                "vmid": 101,
                "name": "secret-name",
                "status": "running",
                "uptime": 86400,
                "pid": 1234,
                "mem": 8192,
            },
            {"vmid": 999, "name": "other", "status": "stopped"},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101", "108"], qm_json=payload)
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data == [{"vmid": 101, "status": "running", "uptime": 86400}]
    assert "secret-name" not in result.stdout
    assert "pid" not in result.stdout
    assert "mem" not in result.stdout
    assert "name" not in result.stdout


def test_filters_non_allowlisted(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"vmid": 101, "status": "running", "uptime": 1},
            {"vmid": 102, "status": "stopped"},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101"], qm_json=payload)
    data = json.loads(result.stdout)
    assert [row["vmid"] for row in data] == [101]


def test_stopped_uptime_is_null(tmp_path: Path) -> None:
    payload = json.dumps([{"vmid": 108, "status": "stopped"}])
    result = _run_patched(tmp_path, allow_lines=["108"], qm_json=payload)
    data = json.loads(result.stdout)
    assert data[0]["uptime"] is None


def test_missing_allowlist_fails(tmp_path: Path) -> None:
    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{tmp_path / "nope"}")',
    )
    script = tmp_path / "list"
    script.write_text(patched)
    result = subprocess.run(
        [sys.executable, str(script)],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=10,
    )
    assert result.returncode == 6


def test_never_returns_raw_qm_on_failure(tmp_path: Path) -> None:
    fake_qm = tmp_path / "qm"
    fake_qm.write_text("#!/bin/sh\necho 'RAW name=prod path=/etc/pve' >&2\nexit 1\n")
    fake_qm.chmod(0o755)
    allow = tmp_path / "allowed-vms"
    allow.write_text("101\n")
    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{allow}")',
    ).replace(
        'QM_BINARY = "/usr/sbin/qm"',
        f'QM_BINARY = "{fake_qm}"',
    )
    script = tmp_path / "list"
    script.write_text(patched)
    result = subprocess.run(
        [sys.executable, str(script)],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=10,
    )
    assert result.returncode != 0
    assert "RAW" not in result.stdout
    assert "prod" not in result.stdout + result.stderr
    assert "/etc/pve" not in result.stdout + result.stderr


def test_source_invariants() -> None:
    assert "/opt/hermes" not in SOURCE
    assert "shell=True" not in SOURCE
    assert "os.system" not in SOURCE
    assert "eval(" not in SOURCE
    assert "from bot" not in SOURCE
    assert "from services" not in SOURCE
    assert 'QM_BINARY = "/usr/sbin/qm"' in SOURCE
