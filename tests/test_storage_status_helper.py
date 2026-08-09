"""Tests for the root-owned hermes-storage-status helper."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "deploy" / "hermes-storage-status"
SOURCE = HELPER.read_text(encoding="utf-8")

# 794.30 GiB thin pool at 37.15% data usage.
THIN_POOL_BYTES = 852873048064  # illustrative exact byte total
PHYSICAL_PV_BYTES = 999653638144  # ~930.51 GiB


def _lvs_json(
    *,
    lv_size: int = THIN_POOL_BYTES,
    data_percent: str = "37.15",
    rows: list | None = None,
) -> str:
    if rows is None:
        rows = [{"lv_size": str(lv_size), "data_percent": data_percent}]
    return json.dumps({"report": [{"lv": rows}]})


def _pvs_json(
    *,
    rows: list[dict[str, object]] | None = None,
    pve_sizes: list[int] | None = None,
) -> str:
    if rows is None:
        sizes = pve_sizes if pve_sizes is not None else [PHYSICAL_PV_BYTES]
        rows = [{"pv_size": str(size), "vg_name": "pve"} for size in sizes]
    return json.dumps({"report": [{"pv": rows}]})


def _patch_source(
    tmp_path: Path,
    *,
    lvs_script: str,
    pvs_script: str,
) -> Path:
    fake_lvs = tmp_path / "lvs"
    fake_pvs = tmp_path / "pvs"
    fake_lvs.write_text(lvs_script)
    fake_pvs.write_text(pvs_script)
    fake_lvs.chmod(0o755)
    fake_pvs.chmod(0o755)

    patched = SOURCE.replace(
        'LVS_BINARY = "/usr/sbin/lvs"',
        f'LVS_BINARY = "{fake_lvs}"',
    ).replace(
        'PVS_BINARY = "/usr/sbin/pvs"',
        f'PVS_BINARY = "{fake_pvs}"',
    )
    script = tmp_path / "hermes-storage-status-test"
    script.write_text(patched)
    script.chmod(0o755)
    return script


def _run_patched(
    tmp_path: Path,
    *,
    lvs_json: str | None = None,
    pvs_json: str | None = None,
    lvs_rc: int = 0,
    pvs_rc: int = 0,
    extra_args: list[str] | None = None,
    lvs_script: str | None = None,
    pvs_script: str | None = None,
) -> subprocess.CompletedProcess[str]:
    if lvs_script is None:
        payload = lvs_json if lvs_json is not None else _lvs_json()
        lvs_script = f"#!/bin/sh\ncat <<'EOF'\n{payload}\nEOF\nexit {lvs_rc}\n"
    if pvs_script is None:
        payload = pvs_json if pvs_json is not None else _pvs_json()
        pvs_script = f"#!/bin/sh\ncat <<'EOF'\n{payload}\nEOF\nexit {pvs_rc}\n"
    script = _patch_source(tmp_path, lvs_script=lvs_script, pvs_script=pvs_script)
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
    result = _run_patched(tmp_path, extra_args=["evil"])
    assert result.returncode == 2
    assert "invalid_request" in result.stderr


def test_lvs_and_pvs_argv_shape(tmp_path: Path) -> None:
    lvs_log = tmp_path / "lvs.args"
    pvs_log = tmp_path / "pvs.args"
    lvs_script = (
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{lvs_log}"\ncat <<\'EOF\'\n{_lvs_json()}\nEOF\nexit 0\n'
    )
    pvs_script = (
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{pvs_log}"\ncat <<\'EOF\'\n{_pvs_json()}\nEOF\nexit 0\n'
    )
    result = _run_patched(tmp_path, lvs_script=lvs_script, pvs_script=pvs_script)
    assert result.returncode == 0
    lvs_argv = lvs_log.read_text().splitlines()
    assert lvs_argv == [
        "--reportformat",
        "json",
        "--units",
        "b",
        "--nosuffix",
        "-o",
        "lv_size,data_percent",
        "pve/data",
    ]
    assert "--readonly" not in lvs_argv
    pvs_argv = pvs_log.read_text().splitlines()
    assert pvs_argv == [
        "--reportformat",
        "json",
        "--units",
        "b",
        "--nosuffix",
        "--readonly",
        "-o",
        "pv_size,vg_name",
    ]
    assert "--readonly" in pvs_argv
    assert "pve" not in pvs_argv
    assert not any(arg.startswith("/dev/") for arg in pvs_argv)


def test_success_calculates_thin_pool_usage(tmp_path: Path) -> None:
    result = _run_patched(tmp_path)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    vm = payload["vm_storage"]
    assert vm["total_bytes"] == THIN_POOL_BYTES
    assert vm["usage_percent"] == 37.15
    expected_used = int(THIN_POOL_BYTES * 37.15 / 100.0)
    assert vm["used_bytes"] == expected_used
    assert vm["free_bytes"] == THIN_POOL_BYTES - expected_used
    assert payload["physical_storage_total_bytes"] == PHYSICAL_PV_BYTES
    blob = result.stdout.lower()
    for forbidden in ("nvme", "/dev/", "serial", "vm-", "snapshot", "hostname"):
        assert forbidden not in blob


def test_data_percent_zero(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json=_lvs_json(data_percent="0"))
    assert result.returncode == 0
    vm = json.loads(result.stdout)["vm_storage"]
    assert vm["usage_percent"] == 0.0
    assert vm["used_bytes"] == 0
    assert vm["free_bytes"] == THIN_POOL_BYTES


def test_data_percent_one_hundred(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json=_lvs_json(data_percent="100"))
    assert result.returncode == 0
    vm = json.loads(result.stdout)["vm_storage"]
    assert vm["usage_percent"] == 100.0
    assert vm["used_bytes"] == THIN_POOL_BYTES
    assert vm["free_bytes"] == 0


def test_malformed_lvs_json(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json="{not-json")
    assert result.returncode == 4


def test_missing_thin_pool_rows(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json=_lvs_json(rows=[]))
    assert result.returncode == 4


def test_multiple_unexpected_lv_rows(tmp_path: Path) -> None:
    rows = [
        {"lv_size": str(THIN_POOL_BYTES), "data_percent": "10"},
        {"lv_size": "1000", "data_percent": "20"},
    ]
    result = _run_patched(tmp_path, lvs_json=_lvs_json(rows=rows))
    assert result.returncode == 4


def test_missing_required_fields(tmp_path: Path) -> None:
    result = _run_patched(
        tmp_path,
        lvs_json=json.dumps({"report": [{"lv": [{"lv_size": str(THIN_POOL_BYTES)}]}]}),
    )
    assert result.returncode == 4


def test_negative_data_percent(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json=_lvs_json(data_percent="-1"))
    assert result.returncode == 4


def test_out_of_range_data_percent(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_json=_lvs_json(data_percent="100.01"))
    assert result.returncode == 4


def test_helper_timeout(tmp_path: Path) -> None:
    lvs_script = "#!/bin/sh\nsleep 60\n"
    patched = (
        SOURCE.replace(
            'LVS_BINARY = "/usr/sbin/lvs"',
            f'LVS_BINARY = "{tmp_path / "lvs"}"',
        )
        .replace(
            'PVS_BINARY = "/usr/sbin/pvs"',
            f'PVS_BINARY = "{tmp_path / "pvs"}"',
        )
        .replace("LVM_TIMEOUT_SECONDS = 30", "LVM_TIMEOUT_SECONDS = 0.1")
    )
    (tmp_path / "lvs").write_text(lvs_script)
    (tmp_path / "lvs").chmod(0o755)
    (tmp_path / "pvs").write_text("#!/bin/sh\necho '{}'\n")
    (tmp_path / "pvs").chmod(0o755)
    script = tmp_path / "timeout-helper"
    script.write_text(patched)
    script.chmod(0o755)
    result = subprocess.run(
        [sys.executable, str(script)],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        timeout=5,
        cwd="/",
    )
    assert result.returncode == 5
    assert "timeout" in result.stderr


def test_helper_nonzero_exit(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, lvs_rc=1)
    assert result.returncode == 4


def test_oversized_lvs_output(tmp_path: Path) -> None:
    huge = "x" * 70_000
    lvs_script = f"#!/bin/sh\nprintf '%s\\n' '{huge}'\nexit 0\n"
    result = _run_patched(tmp_path, lvs_script=lvs_script)
    assert result.returncode == 4


def test_ignores_pvs_from_other_vgs(tmp_path: Path) -> None:
    result = _run_patched(
        tmp_path,
        pvs_json=_pvs_json(
            rows=[
                {"pv_size": "999", "vg_name": "other"},
                {"pv_size": str(PHYSICAL_PV_BYTES), "vg_name": "pve"},
                {"pv_size": "1234", "vg_name": "data"},
            ]
        ),
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)["physical_storage_total_bytes"] == PHYSICAL_PV_BYTES


def test_single_pve_pv_returns_its_size(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, pvs_json=_pvs_json(pve_sizes=[PHYSICAL_PV_BYTES]))
    assert result.returncode == 0
    assert json.loads(result.stdout)["physical_storage_total_bytes"] == PHYSICAL_PV_BYTES


def test_sums_multiple_pve_pvs(tmp_path: Path) -> None:
    result = _run_patched(tmp_path, pvs_json=_pvs_json(pve_sizes=[1000, 2000]))
    assert result.returncode == 0
    assert json.loads(result.stdout)["physical_storage_total_bytes"] == 3000


def test_no_pve_pv_fails(tmp_path: Path) -> None:
    result = _run_patched(
        tmp_path,
        pvs_json=_pvs_json(rows=[{"pv_size": "1000", "vg_name": "other"}]),
    )
    assert result.returncode == 4


def test_malformed_pve_pv_size_fails(tmp_path: Path) -> None:
    result = _run_patched(
        tmp_path,
        pvs_json=_pvs_json(
            rows=[
                {"pv_size": "not-a-number", "vg_name": "pve"},
                {"pv_size": "1000", "vg_name": "other"},
            ]
        ),
    )
    assert result.returncode == 4


def test_helper_source_has_no_shell_true() -> None:
    assert "shell=True" not in SOURCE
    assert "os.system" not in SOURCE
    assert 'LV_TARGET = "pve/data"' in SOURCE
    assert 'VG_TARGET = "pve"' in SOURCE
    assert '"pv_size,vg_name"' in SOURCE
    # Must not pass VG/device names as positional pvs arguments.
    assert ",\n        VG_TARGET,\n    ]" not in SOURCE
    assert '"pv_size",\n        VG_TARGET' not in SOURCE
