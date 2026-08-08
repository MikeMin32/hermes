"""Tests for the root-owned hermes-vm-list helper (pvesh JSON-only)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "deploy" / "hermes-vm-list"
SOURCE = HELPER.read_text(encoding="utf-8")


def _patch_source(
    tmp_path: Path,
    *,
    allow_lines: list[str],
    pvesh_script: str,
    node_name: str = "1tech2",
) -> Path:
    allow = tmp_path / "allowed-vms"
    allow.write_text("\n".join(allow_lines) + "\n")
    fake_pvesh = tmp_path / "pvesh"
    fake_pvesh.write_text(pvesh_script)
    fake_pvesh.chmod(0o755)

    patched = (
        SOURCE.replace(
            'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
            f'ALLOWLIST_PATH = Path("{allow}")',
        )
        .replace(
            'PVESH_BINARY = "/usr/bin/pvesh"',
            f'PVESH_BINARY = "{fake_pvesh}"',
        )
        .replace(
            "raw = socket.gethostname()",
            f'raw = "{node_name}"',
        )
    )
    script = tmp_path / "hermes-vm-list-test"
    script.write_text(patched)
    script.chmod(0o755)
    return script


def _run_patched(
    tmp_path: Path,
    *,
    allow_lines: list[str],
    pvesh_json: str | None = None,
    pvesh_rc: int = 0,
    extra_args: list[str] | None = None,
    pvesh_script: str | None = None,
    node_name: str = "1tech2",
) -> subprocess.CompletedProcess[str]:
    if pvesh_script is None:
        if pvesh_json is None:
            pvesh_json = "[]"
        pvesh_script = f"#!/bin/sh\ncat <<'EOF'\n{pvesh_json}\nEOF\nexit {pvesh_rc}\n"
    script = _patch_source(
        tmp_path,
        allow_lines=allow_lines,
        pvesh_script=pvesh_script,
        node_name=node_name,
    )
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
    result = _run_patched(tmp_path, allow_lines=["101"], extra_args=["evil"])
    assert result.returncode == 2
    assert "invalid_request" in result.stderr


def test_pvesh_argv_shape(tmp_path: Path) -> None:
    args_log = tmp_path / "args.log"
    script = (
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{args_log}"\n'
        'echo \'[{"vmid":101,"status":"running","uptime":10}]\'\n'
        "exit 0\n"
    )
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_script=script, node_name="1tech2")
    assert result.returncode == 0
    recorded = args_log.read_text().splitlines()
    assert recorded == [
        "get",
        "/nodes/1tech2/qemu",
        "--output-format",
        "json",
    ]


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
                "cpus": 4,
                "netin": 999,
                "netout": 888,
            },
            {"vmid": 999, "name": "other", "status": "stopped"},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101", "108"], pvesh_json=payload)
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data == [{"vmid": 101, "status": "running", "uptime": 86400}]
    blob = result.stdout + result.stderr
    assert "secret-name" not in blob
    assert "pid" not in result.stdout
    assert "mem" not in result.stdout
    assert "cpus" not in result.stdout
    assert "netin" not in result.stdout
    assert "name" not in result.stdout


def test_filters_non_allowlisted(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"vmid": 101, "status": "running", "uptime": 1},
            {"vmid": 102, "status": "stopped"},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json=payload)
    data = json.loads(result.stdout)
    assert [row["vmid"] for row in data] == [101]


def test_running_and_stopped(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"vmid": 101, "status": "running", "uptime": 120},
            {"vmid": 108, "status": "stopped", "uptime": 0},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101", "108"], pvesh_json=payload)
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data == [
        {"vmid": 101, "status": "running", "uptime": 120},
        {"vmid": 108, "status": "stopped", "uptime": 0},
    ]


def test_stopped_missing_uptime_is_null(tmp_path: Path) -> None:
    payload = json.dumps([{"vmid": 108, "status": "stopped"}])
    result = _run_patched(tmp_path, allow_lines=["108"], pvesh_json=payload)
    data = json.loads(result.stdout)
    assert data[0]["uptime"] is None


def test_missing_allowlist_fails(tmp_path: Path) -> None:
    fake_pvesh = tmp_path / "pvesh"
    fake_pvesh.write_text("#!/bin/sh\necho '[]'\n")
    fake_pvesh.chmod(0o755)
    patched = SOURCE.replace(
        'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
        f'ALLOWLIST_PATH = Path("{tmp_path / "nope"}")',
    ).replace(
        'PVESH_BINARY = "/usr/bin/pvesh"',
        f'PVESH_BINARY = "{fake_pvesh}"',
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


def test_empty_allowlist_fails(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["# none"], pvesh_json="[]")
    assert result.returncode == 6


def test_malformed_allowlist_fails(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["101", "not-a-number"], pvesh_json="[]")
    assert result.returncode == 6


def test_invalid_json_fails(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json="not-json{")
    assert result.returncode == 4
    assert "command_failed" in result.stderr


def test_unexpected_json_root_type_fails(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json='{"vmid":101}')
    assert result.returncode == 4


def test_missing_vmid_skipped(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"status": "running", "uptime": 1},
            {"vmid": 101, "status": "running", "uptime": 2},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json=payload)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [{"vmid": 101, "status": "running", "uptime": 2}]


def test_invalid_vmid_skipped(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"vmid": "00101", "status": "running", "uptime": 1},
            {"vmid": -1, "status": "running", "uptime": 1},
            {"vmid": "abc", "status": "running", "uptime": 1},
            {"vmid": 101, "status": "running", "uptime": 9},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json=payload)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [{"vmid": 101, "status": "running", "uptime": 9}]


def test_unknown_status_omitted_not_echoed(tmp_path: Path) -> None:
    payload = json.dumps(
        [
            {"vmid": 101, "status": "migrating-secret-name", "uptime": 1},
            {"vmid": 108, "status": "running", "uptime": 2},
        ]
    )
    result = _run_patched(tmp_path, allow_lines=["101", "108"], pvesh_json=payload)
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data == [{"vmid": 108, "status": "running", "uptime": 2}]
    assert "migrating-secret-name" not in result.stdout
    assert "migrating-secret-name" not in result.stderr


def test_pvesh_command_failure(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_json="[]", pvesh_rc=1)
    assert result.returncode == 4
    assert "command_failed" in result.stderr


def test_pvesh_timeout(tmp_path: Path) -> None:
    script = "#!/bin/sh\nsleep 5\n"
    # Patch timeout in the helper copy so the test stays fast.
    allow = tmp_path / "allowed-vms"
    allow.write_text("101\n")
    fake_pvesh = tmp_path / "pvesh"
    fake_pvesh.write_text(script)
    fake_pvesh.chmod(0o755)
    patched = (
        SOURCE.replace(
            'ALLOWLIST_PATH = Path("/etc/hermes-relay/allowed-vms")',
            f'ALLOWLIST_PATH = Path("{allow}")',
        )
        .replace(
            'PVESH_BINARY = "/usr/bin/pvesh"',
            f'PVESH_BINARY = "{fake_pvesh}"',
        )
        .replace(
            "raw = socket.gethostname()",
            'raw = "1tech2"',
        )
        .replace("timeout=60", "timeout=0.2")
    )
    helper = tmp_path / "list-timeout"
    helper.write_text(patched)
    helper.chmod(0o755)
    result = subprocess.run(
        [sys.executable, str(helper)],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=10,
    )
    assert result.returncode == 5
    assert "timeout" in result.stderr


def test_invalid_node_name_fails_closed(tmp_path: Path) -> None:
    for bad in ("../etc", "node;id", "node$(id)", "node`id`", "node/path", "", "-bad"):
        result = _run_patched(
            tmp_path,
            allow_lines=["101"],
            pvesh_json='[{"vmid":101,"status":"running","uptime":1}]',
            node_name=bad,
        )
        assert result.returncode == 6, repr(bad)
        assert "configuration_error" in result.stderr


def test_never_returns_raw_pvesh_on_failure(tmp_path: Path) -> None:
    script = "#!/bin/sh\necho 'RAW name=prod path=/etc/pve' >&2\nexit 1\n"
    result = _run_patched(tmp_path, allow_lines=["101"], pvesh_script=script)
    assert result.returncode == 4
    blob = result.stdout + result.stderr
    assert "RAW" not in blob
    assert "prod" not in blob
    assert "/etc/pve" not in blob


def test_no_qm_list_usage() -> None:
    assert "/usr/sbin/qm" not in SOURCE
    assert "QM_BINARY" not in SOURCE
    assert 'PVESH_BINARY = "/usr/bin/pvesh"' in SOURCE
    assert "pvesh" in SOURCE


def test_source_invariants() -> None:
    assert "/opt/hermes" not in SOURCE
    assert "shell=True" not in SOURCE
    assert "os.system" not in SOURCE
    assert "eval(" not in SOURCE
    assert "from bot" not in SOURCE
    assert "from services" not in SOURCE
    assert "_parse_qm_list_text" not in SOURCE
    assert "subprocess.run" in SOURCE
    assert "create_subprocess_shell" not in SOURCE
    assert "--output-format" in SOURCE
    assert "/nodes/" in SOURCE
