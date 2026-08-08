"""Async SQLite connection manager with schema migrations."""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import aiosqlite

from database.migrations import MIGRATIONS

logger = logging.getLogger(__name__)


class DatabaseError(RuntimeError):
    """Internal database failure (never show raw details to Telegram)."""


class MigrationError(DatabaseError):
    """Raised when a schema migration fails."""


class Database:
    """Owns the aiosqlite connection and applies migrations on initialize."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path) if not isinstance(path, Path) else path
        self._connection: aiosqlite.Connection | None = None
        self._initialized = False

    @property
    def path(self) -> Path:
        return self._path

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    async def initialize(self) -> None:
        """Open the database, apply migrations, and harden file permissions."""
        if self._initialized and self._connection is not None:
            return

        try:
            self._ensure_parent()
            self._connection = await aiosqlite.connect(self._path)
            self._connection.row_factory = aiosqlite.Row
            await self._connection.execute("PRAGMA foreign_keys = ON")
            await self._connection.execute("PRAGMA journal_mode = WAL")
            await self._connection.execute("PRAGMA busy_timeout = 5000")
            await self._migrate()
            await self._connection.commit()
            self._harden_permissions()
            self._initialized = True
            logger.info("Database ready")
        except MigrationError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            logger.error("Database initialization failed: %s", type(exc).__name__)
            raise DatabaseError("Database initialization failed") from exc

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
        self._initialized = False

    def require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise DatabaseError("Database is not initialized")
        return self._connection

    async def execute(self, sql: str, params: tuple | list = ()) -> aiosqlite.Cursor:
        if not self._initialized:
            raise DatabaseError("Database is not initialized")
        conn = self.require_connection()
        return await conn.execute(sql, params)

    async def executemany(self, sql: str, seq_of_params) -> aiosqlite.Cursor:
        if not self._initialized:
            raise DatabaseError("Database is not initialized")
        conn = self.require_connection()
        return await conn.executemany(sql, seq_of_params)

    async def commit(self) -> None:
        if not self._initialized:
            raise DatabaseError("Database is not initialized")
        await self.require_connection().commit()

    async def fetchone(self, sql: str, params: tuple | list = ()) -> aiosqlite.Row | None:
        cursor = await self.execute(sql, params)
        return await cursor.fetchone()

    async def fetchall(self, sql: str, params: tuple | list = ()) -> list[aiosqlite.Row]:
        cursor = await self.execute(sql, params)
        rows = await cursor.fetchall()
        return list(rows)

    def _ensure_parent(self) -> None:
        if str(self._path) == ":memory:":
            return
        parent = self._path.parent
        if not parent.exists():
            parent.mkdir(parents=True, mode=0o750)
            try:
                os.chmod(parent, 0o750)
            except OSError:
                logger.debug("Could not chmod database parent directory")

    def _harden_permissions(self) -> None:
        if str(self._path) == ":memory:" or not self._path.exists():
            return
        try:
            os.chmod(self._path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            logger.debug("Could not chmod database file")

    async def _migrate(self) -> None:
        conn = self.require_connection()
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        cursor = await conn.execute("SELECT version FROM schema_migrations ORDER BY version")
        applied = {int(row[0]) for row in await cursor.fetchall()}

        for version, upgrade in MIGRATIONS:
            if version in applied:
                continue
            try:
                await upgrade(conn)
                await conn.execute(
                    """
                    INSERT INTO schema_migrations(version, applied_at)
                    VALUES (?, datetime('now'))
                    """,
                    (version,),
                )
                await conn.commit()
                logger.info("Applied database migration v%s", version)
            except MigrationError:
                raise
            except Exception as exc:
                logger.error("Migration v%s failed: %s", version, type(exc).__name__)
                raise MigrationError(f"Migration v{version} failed") from exc

    async def current_version(self) -> int:
        if not self._initialized:
            raise DatabaseError("Database is not initialized")
        row = await self.fetchone("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
        return int(row["v"]) if row else 0
