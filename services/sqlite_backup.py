"""Transactionally copy a SQLite database and prove the copy restores."""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
from pathlib import Path


def backup_sqlite(source: Path, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    origin = sqlite3.connect(source)
    copy = sqlite3.connect(dest)
    try:
        origin.backup(copy)
    finally:
        copy.close()
        origin.close()
    dest.chmod(0o600)
    checksum = hashlib.sha256(dest.read_bytes()).hexdigest()
    check = sqlite3.connect(dest)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise RuntimeError("SQLite backup failed integrity check")
        with tempfile.TemporaryDirectory() as folder:
            restored = Path(folder) / "restored.db"
            restored_conn = sqlite3.connect(restored)
            try:
                check.backup(restored_conn)
                original = sqlite3.connect(source)
                try:
                    original_count = original.execute(
                        "SELECT COUNT(*) FROM expiration_items"
                    ).fetchone()
                finally:
                    original.close()
                restored_count = restored_conn.execute(
                    "SELECT COUNT(*) FROM expiration_items"
                ).fetchone()
            finally:
                restored_conn.close()
        if original_count != restored_count:
            raise RuntimeError("SQLite restore count mismatch")
    finally:
        check.close()
    return checksum
