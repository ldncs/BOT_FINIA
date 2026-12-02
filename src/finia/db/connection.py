"""Gerenciamento de conexão SQLite, transações atômicas e migrações."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path


def utc_now_iso() -> str:
    """Retorna timestamp UTC atual em formato ISO-8601."""
    return datetime.now(UTC).isoformat()


def new_uuid() -> str:
    """Gera um identificador UUID v4 em texto."""
    return str(uuid.uuid4())


class Database:
    """Wrapper thread-safe para SQLite com transações atômicas e migrações."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")

    def migrate(self) -> None:
        """Aplica migrações SQL pendentes em ordem determinística."""
        with self.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            migrations_pkg = resources.files("finia.db.migrations")
            sql_files = sorted(
                (entry for entry in migrations_pkg.iterdir() if entry.name.endswith(".sql")),
                key=lambda e: e.name,
            )
            for sql_file in sql_files:
                if sql_file.name in applied:
                    continue
                sql_script = sql_file.read_text(encoding="utf-8")
                # executescript emite COMMIT implícito antes; por isso rodamos statements
                # individualmente dentro da mesma transação.
                for statement in _split_sql_statements(sql_script):
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (sql_file.name, utc_now_iso()),
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Abre transação atômica com rollback automático em erro."""
        with self._lock:
            in_tx = self._conn.in_transaction
            if not in_tx:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except Exception:
                if not in_tx and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if not in_tx and self._conn.in_transaction:
                    self._conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Fornece acesso de leitura protegido por lock."""
        with self._lock:
            yield self._conn

    def close(self) -> None:
        """Fecha a conexão SQLite."""
        with self._lock:
            self._conn.close()


def _split_sql_statements(script: str) -> list[str]:
    """Divide um script SQL em declarações executáveis ignorando comentários vazios."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer.append(line)
        if sqlite3.complete_statement("\n".join(buffer)):
            stmt = "\n".join(buffer).strip()
            if stmt:
                statements.append(stmt)
            buffer.clear()
    if buffer:
        stmt = "\n".join(buffer).strip()
        if stmt:
            statements.append(stmt)
    return statements
