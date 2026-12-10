"""SQLite access with WAL mode, per-thread connections and ordered migrations."""

from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
import threading
from importlib import resources
from pathlib import Path
from typing import Any, Iterator, Sequence

log = logging.getLogger(__name__)

# Tables whose contents are derived from the vault and are cleared by a full rebuild.
DERIVED_TABLES = (
    "flashcards", "projects", "memories", "memories_fts", "sources", "tasks", "questions",
    "claim_evidence", "claims", "claims_fts", "links", "chunks", "notes_fts", "note_names", "notes",
)

_MIGRATION_RE = re.compile(r"^(\d{4})_[\w-]+\.sql$")


class Database:
    """Thin wrapper around sqlite3.

    * One connection per thread (sqlite3 connections must not be shared across threads).
    * WAL journal so the web server, file watcher and MCP server can read while one writes.
    * Migrations are tracked with ``PRAGMA user_version``.
    """

    def __init__(self, path: Path | str):
        self.path = str(path)
        self._local = threading.local()
        self._lock = threading.RLock()
        self._all_connections: list[tuple[threading.Thread, sqlite3.Connection]] = []

    # ------------------------------------------------------------------ connections
    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        self._local.conn = conn
        with self._lock:
            self._all_connections.append((threading.current_thread(), conn))
        return conn

    def close(self) -> None:
        """Close this thread's connection and those of threads that have ended.

        A connection that another thread is still using is left open: closing it underneath a running query
        crashes the SQLite module. It is closed when its thread ends, or when the process exits.
        """
        me = threading.current_thread()
        with self._lock:
            still_in_use = []
            for thread, conn in self._all_connections:
                if thread is me or not thread.is_alive():
                    with contextlib.suppress(Exception):
                        conn.close()
                else:
                    still_in_use.append((thread, conn))
            self._all_connections = still_in_use
        self._local = threading.local()

    # ------------------------------------------------------------------ helpers
    def execute(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Cursor:
        return self.connect().execute(sql, params)

    def executemany(self, sql: str, rows) -> sqlite3.Cursor:
        return self.connect().executemany(sql, rows)

    def query(self, sql: str, params: Sequence[Any] | dict = ()) -> list[sqlite3.Row]:
        return self.connect().execute(sql, params).fetchall()

    def one(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Row | None:
        return self.connect().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] | dict = (), default: Any = None) -> Any:
        row = self.connect().execute(sql, params).fetchone()
        return default if row is None else row[0]

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` transaction; nested calls join the outer transaction."""
        conn = self.connect()
        depth = getattr(self._local, "tx_depth", 0)
        if depth == 0:
            conn.execute("BEGIN IMMEDIATE")
        self._local.tx_depth = depth + 1
        try:
            yield conn
        except BaseException:
            self._local.tx_depth -= 1
            if self._local.tx_depth == 0:
                conn.execute("ROLLBACK")
            raise
        else:
            self._local.tx_depth -= 1
            if self._local.tx_depth == 0:
                conn.execute("COMMIT")

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM meta WHERE key = ?", (key,))
        return default if row is None else row["value"]

    def set_meta(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def bump_epoch(self, key: str = "index_epoch") -> int:
        with self.transaction():
            current = int(self.get_meta(key, "0") or 0) + 1
            self.set_meta(key, current)
        return current

    # ------------------------------------------------------------------ migrations
    @staticmethod
    def _migrations() -> list[tuple[int, str, str]]:
        found = []
        pkg = resources.files("synapse_os.db") / "migrations"
        for entry in pkg.iterdir():
            match = _MIGRATION_RE.match(entry.name)
            if match:
                found.append((int(match.group(1)), entry.name, entry.read_text(encoding="utf-8")))
        return sorted(found)

    def migrate(self) -> int:
        conn = self.connect()
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        applied = current
        for version, name, sql in self._migrations():
            if version <= current:
                continue
            log.info("Applying migration %s", name)
            try:
                conn.execute("BEGIN IMMEDIATE")
                for statement in _split_sql(sql):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            applied = version
        return applied

    def schema_version(self) -> int:
        return self.connect().execute("PRAGMA user_version").fetchone()[0]

    def integrity_check(self) -> str:
        return self.connect().execute("PRAGMA integrity_check").fetchone()[0]

    def clear_derived(self) -> None:
        with self.transaction() as conn:
            for table in DERIVED_TABLES:
                conn.execute(f"DELETE FROM {table}")

    def backup_to(self, target: Path) -> None:
        """Consistent online copy using SQLite's backup API."""
        target.parent.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(target))
        try:
            self.connect().backup(dest)
        finally:
            dest.close()


def _split_sql(sql: str) -> list[str]:
    """Split a migration file into statements (no semicolons inside literals in our migrations)."""
    statements = []
    buffer: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buffer.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buffer).rstrip().rstrip(";"))
            buffer = []
    if buffer:
        statements.append("\n".join(buffer))
    return [s for s in statements if s.strip()]
