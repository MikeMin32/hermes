#!/usr/bin/env python3
"""Print a read-only Hermes subscription inventory.

Opens the database with SQLite's read-only URI mode. It does not write,
migrate, or delete. Pass the database path as the only argument.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.subscription_inventory import conflicts_against, inventory_path  # noqa: E402
from services.vm_control_proxy_client import VmControlProxyClient  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: inventory-hermes.py DATABASE", file=sys.stderr)
        return 2
    path = Path(sys.argv[1]).resolve()
    probe = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        probe.execute("SELECT COUNT(*) FROM expiration_items").fetchone()
    finally:
        probe.close()
    report = inventory_path(path)
    base = os.environ.get("VM_CONTROL_URL", "").strip()
    token = os.environ.get("VM_CONTROL_TOKEN", "").strip()
    if base and token:
        remote = asyncio.run(VmControlProxyClient(base, token).list_subscriptions())
        report["conflicts"] = conflicts_against(report, remote)
    else:
        report["conflicts"] = "not-compared"
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
