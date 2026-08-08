"""Tests for deploy/verify-allowlists."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "verify-allowlists"


def test_matching_allowlists(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=x\nHERMES_VM_ALLOWLIST=101,102,108\n")
    allow = tmp_path / "allowed-vms"
    allow.write_text("# comment\n101\n102\n108\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(env), str(allow)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "match" in result.stdout


def test_differing_allowlists(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("HERMES_VM_ALLOWLIST=101,102\n")
    allow = tmp_path / "allowed-vms"
    allow.write_text("101\n108\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(env), str(allow)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "differ" in result.stderr
