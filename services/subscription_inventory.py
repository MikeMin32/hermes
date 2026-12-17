"""Read-only inventory of Hermes expiration rows for VM Control import.

The function never writes and never deletes. Linked VM Control proxies are
reported as already linked so the importer does not create a second record.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

_CATEGORY = {
    "proxy": "PROXY_RECORD",
    "device": "DEVICE",
    "subscription": "GENERIC",
    "domain": "DOMAIN",
    "server": "SERVER",
    "other": "OTHER",
}

_STATUS = {"active": "ACTIVE", "paused": "PAUSED", "archived": "ARCHIVED"}


def inventory_path(path: Path) -> dict:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT * FROM expiration_items ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    outcomes = [_outcome(row) for row in rows]
    by_category: dict[str, int] = {}
    for item in outcomes:
        by_category[item["category"]] = by_category.get(item["category"], 0) + 1
    return {
        "total": len(outcomes),
        "byCategory": by_category,
        "alreadyLinked": sum(item["outcome"] == "already-linked" for item in outcomes),
        "toCreate": sum(item["outcome"] == "create" for item in outcomes),
        "active": sum(item["status"] == "ACTIVE" for item in outcomes),
        "archived": sum(item["status"] == "ARCHIVED" for item in outcomes),
        "unknownExpiration": sum(item["expirationDate"] is None for item in outcomes),
        "invalid": sum(item["outcome"] == "invalid" for item in outcomes),
        "outcomes": outcomes,
    }


def _outcome(row: sqlite3.Row) -> dict:
    item_type = str(row["item_type"])
    category = _CATEGORY.get(item_type, "OTHER")
    name = str(row["display_name"] or "").strip()
    status = _STATUS.get(str(row["status"]), "ACTIVE")
    expiration = row["expiration_date"]
    linked = row["external_source"] == "vm-control" and row["external_id"]
    if not name or item_type not in _CATEGORY:
        outcome = "invalid"
    elif linked:
        outcome = "already-linked"
    else:
        outcome = "create"
    return {
        "hermesItemId": int(row["id"]),
        "displayName": name,
        "category": category,
        "expirationDate": expiration,
        "status": status,
        "notes": row["notes"],
        "reminderMode": row["reminder_mode"],
        "outcome": outcome,
        "externalId": row["external_id"],
    }
