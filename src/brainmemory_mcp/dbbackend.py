"""Pluggable SQL backends for the application database (SQLite, PostgreSQL, MySQL).

All application SQL is written once with ``?`` placeholders and a small common
dialect; :class:`ServerBackend` translates it for PostgreSQL / MySQL. Drivers are
optional extras (``brainmemory-mcp[postgres]`` / ``[mysql]``) and imported lazily.
Memory content (the knowledge graph + FTS5 search) stays in per-space SQLite
files; only users, spaces, tokens, settings and audit live in this database.
"""

from __future__ import annotations

import re
import sqlite3
import ssl as _ssl
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ENGINES = ("sqlite", "postgresql", "mysql")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _statements(sql: str) -> list[str]:
    return [s.strip() for s in sql.split(";\n") if s.strip()]


class Backend:
    engine = "sqlite"

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        raise NotImplementedError

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        raise NotImplementedError

    def migrate(self, migrations: list[tuple[int, str, str]]) -> list[int]:
        raise NotImplementedError

    def applied(self) -> list[int]:
        try:
            return sorted(r["version"] for r in self.query("SELECT version FROM schema_migrations"))
        except Exception:
            return []

    def upsert_kv(self, table: str, key_col: str, val_col: str, key: str, value: str) -> None:
        self.execute(
            f"INSERT INTO {table}({key_col},{val_col}) VALUES(?,?) "
            f"ON CONFLICT({key_col}) DO UPDATE SET {val_col}=excluded.{val_col}",
            (key, value),
        )

    def describe(self) -> str:
        return self.engine


# --------------------------------------------------------------------------- #
class SqliteBackend(Backend):
    engine = "sqlite"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock, self._conn() as conn:
            return conn.execute(sql, tuple(params)).rowcount

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock, self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    def migrate(self, migrations: list[tuple[int, str, str]]) -> list[int]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        applied: list[int] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            for version, name, sql in migrations:
                if version in done:
                    continue
                for stmt in _statements(sql):
                    conn.execute(stmt)
                conn.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (version, name, _now()))
                applied.append(version)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return applied

    def describe(self) -> str:
        return f"sqlite:{self.path}"


# --------------------------------------------------------------------------- #
class ServerBackend(Backend):
    """PostgreSQL (psycopg 3) or MySQL/MariaDB (PyMySQL) over plain DBAPI."""

    def __init__(self, engine: str, cfg: dict[str, str]) -> None:
        if engine not in {"postgresql", "mysql"}:
            raise ValueError(f"unsupported engine: {engine}")
        self.engine = engine
        self.cfg = cfg
        for field in ("db_host", "db_name", "db_user"):
            if not cfg.get(field):
                raise ValueError(f"{field} is required for {engine}")

    # -- connection --------------------------------------------------------- #
    def _connect(self) -> Any:
        c = self.cfg
        timeout = int(c.get("db_timeout") or 30)
        ssl_mode = (c.get("db_ssl_mode") or "").strip().lower()
        if self.engine == "postgresql":
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:
                raise RuntimeError(
                    "PostgreSQL driver missing: pip install 'brainmemory-mcp[postgres]'"
                ) from exc
            kw: dict[str, Any] = dict(
                host=c["db_host"], port=int(c.get("db_port") or 5432), dbname=c["db_name"],
                user=c["db_user"], password=c.get("db_password") or "", connect_timeout=timeout,
                row_factory=dict_row, autocommit=True,
            )
            if ssl_mode:
                kw["sslmode"] = ssl_mode
            return psycopg.connect(**kw)
        try:
            import pymysql
        except ImportError as exc:
            raise RuntimeError("MySQL driver missing: pip install 'brainmemory-mcp[mysql]'") from exc
        kw = dict(
            host=c["db_host"], port=int(c.get("db_port") or 3306), database=c["db_name"],
            user=c["db_user"], password=c.get("db_password") or "", connect_timeout=timeout,
            cursorclass=pymysql.cursors.DictCursor, autocommit=True, charset="utf8mb4",
        )
        if ssl_mode in {"require", "true", "verify-ca", "verify-full"}:
            ctx = _ssl.create_default_context()
            if ssl_mode in {"require", "true"}:
                ctx.check_hostname = False
                ctx.verify_mode = _ssl.CERT_NONE
            kw["ssl"] = ctx
        return pymysql.connect(**kw)

    # -- SQL translation ---------------------------------------------------- #
    def _tr(self, sql: str) -> str:
        s = re.sub(r"(\w+)\s*=\s*\?\s+COLLATE NOCASE", r"LOWER(\1)=LOWER(?)", sql)
        if re.match(r"\s*INSERT OR IGNORE INTO", s, re.IGNORECASE):
            if self.engine == "mysql":
                s = re.sub(r"INSERT OR IGNORE INTO", "INSERT IGNORE INTO", s, count=1, flags=re.IGNORECASE)
            else:
                s = re.sub(r"INSERT OR IGNORE INTO", "INSERT INTO", s, count=1, flags=re.IGNORECASE)
                s += " ON CONFLICT DO NOTHING"
        return s.replace("?", "%s")

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(self._tr(sql), tuple(params))
            return cur.rowcount
        finally:
            conn.close()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(self._tr(sql), tuple(params))
            return [dict(r) for r in cur.fetchall()] if cur.description else []
        finally:
            conn.close()

    def upsert_kv(self, table: str, key_col: str, val_col: str, key: str, value: str) -> None:
        if self.engine == "mysql":
            self.execute(
                f"INSERT INTO {table}({key_col},{val_col}) VALUES(?,?) "
                f"ON DUPLICATE KEY UPDATE {val_col}=VALUES({val_col})",
                (key, value),
            )
        else:
            super().upsert_kv(table, key_col, val_col, key, value)

    # -- migrations --------------------------------------------------------- #
    def migrate(self, migrations: list[tuple[int, str, str]]) -> list[int]:
        conn = self._connect()
        applied: list[int] = []
        pg = self.engine == "postgresql"
        try:
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_lock(727270)" if pg else "SELECT GET_LOCK('bm_migrate', 60)")
            try:
                cur.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations (version INT PRIMARY KEY, "
                    "name VARCHAR(100) NOT NULL, applied_at VARCHAR(40) NOT NULL)"
                )
                cur.execute("SELECT version FROM schema_migrations")
                done = {r["version"] for r in cur.fetchall()}
                for version, name, sql in migrations:
                    if version in done:
                        continue
                    for stmt in _statements(sql):
                        cur.execute(stmt)
                    cur.execute(
                        "INSERT INTO schema_migrations VALUES (%s,%s,%s)", (version, name, _now())
                    )
                    applied.append(version)
            finally:
                cur.execute("SELECT pg_advisory_unlock(727270)" if pg else "SELECT RELEASE_LOCK('bm_migrate')")
        finally:
            conn.close()
        return applied

    def describe(self) -> str:
        c = self.cfg
        return f"{self.engine}://{c['db_user']}@{c['db_host']}:{c.get('db_port') or 'default'}/{c['db_name']}"

    def probe(self) -> dict[str, Any]:
        """Connectivity + DDL-permission check used by *Test connection*."""
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT version() AS v")
            version = str(list(cur.fetchone().values())[0])
            cur.execute("CREATE TABLE bm_permission_probe (id INT)")
            cur.execute("DROP TABLE bm_permission_probe")
            return {"version": version, "can_create_tables": True}
        finally:
            conn.close()


# ------------------------------------------------------------------ server DDL #
def server_ddl(engine: str) -> str:
    pg = engine == "postgresql"
    real = "DOUBLE PRECISION" if pg else "DOUBLE"
    auto = "BIGSERIAL PRIMARY KEY" if pg else "BIGINT AUTO_INCREMENT PRIMARY KEY"
    ddl = f"""
CREATE TABLE IF NOT EXISTS users (
  id VARCHAR(64) PRIMARY KEY,
  username VARCHAR(190) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL DEFAULT '',
  display_name VARCHAR(255) NOT NULL DEFAULT '',
  email VARCHAR(255) NOT NULL DEFAULT '',
  email_verified INT NOT NULL DEFAULT 0,
  twofa_enabled INT NOT NULL DEFAULT 0,
  twofa_backup_codes VARCHAR(2048) NOT NULL DEFAULT '',
  role VARCHAR(20) NOT NULL DEFAULT 'user' CHECK (role IN ('superadmin','user')),
  is_active INT NOT NULL DEFAULT 1,
  must_change_password INT NOT NULL DEFAULT 0,
  failed_logins INT NOT NULL DEFAULT 0,
  locked_until {real} NOT NULL DEFAULT 0,
  created_at VARCHAR(40) NOT NULL,
  last_login VARCHAR(40)
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
  id VARCHAR(64) PRIMARY KEY,
  user_id VARCHAR(64) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash VARCHAR(64) NOT NULL UNIQUE,
  family VARCHAR(64) NOT NULL,
  expires_at {real} NOT NULL,
  revoked INT NOT NULL DEFAULT 0,
  replaced_by VARCHAR(64),
  ip VARCHAR(64) NOT NULL DEFAULT '',
  user_agent VARCHAR(255) NOT NULL DEFAULT '',
  created_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS twofa_codes (
  id VARCHAR(64) PRIMARY KEY,
  user_id VARCHAR(64) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash VARCHAR(64) NOT NULL,
  purpose VARCHAR(20) NOT NULL,
  email VARCHAR(255) NOT NULL DEFAULT '',
  expires_at {real} NOT NULL,
  attempts INT NOT NULL DEFAULT 0,
  used_at VARCHAR(40),
  created_at {real} NOT NULL
);
CREATE TABLE IF NOT EXISTS spaces (
  id VARCHAR(64) PRIMARY KEY,
  name VARCHAR(190) NOT NULL UNIQUE,
  description VARCHAR(1024) NOT NULL DEFAULT '',
  owner_id VARCHAR(64) NOT NULL REFERENCES users(id),
  created_at VARCHAR(40) NOT NULL
);
CREATE TABLE IF NOT EXISTS space_members (
  space_id VARCHAR(64) NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  user_id VARCHAR(64) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role VARCHAR(20) NOT NULL DEFAULT 'member' CHECK (role IN ('owner','member')),
  PRIMARY KEY (space_id, user_id)
);
CREATE TABLE IF NOT EXISTS api_tokens (
  id VARCHAR(64) PRIMARY KEY,
  name VARCHAR(255) NOT NULL,
  token_hash VARCHAR(64) NOT NULL UNIQUE,
  prefix VARCHAR(32) NOT NULL,
  owner_id VARCHAR(64) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at {real},
  last_used VARCHAR(40),
  revoked INT NOT NULL DEFAULT 0,
  created_at VARCHAR(40) NOT NULL,
  token_enc VARCHAR(2048) NOT NULL DEFAULT '',
  token_last4 VARCHAR(2048) NOT NULL DEFAULT '',
  regenerated_at VARCHAR(40)
);
CREATE TABLE IF NOT EXISTS token_spaces (
  token_id VARCHAR(64) NOT NULL REFERENCES api_tokens(id) ON DELETE CASCADE,
  space_id VARCHAR(64) NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  access VARCHAR(10) NOT NULL DEFAULT 'read' CHECK (access IN ('read','write')),
  PRIMARY KEY (token_id, space_id)
);
CREATE TABLE IF NOT EXISTS site_settings (skey VARCHAR(190) PRIMARY KEY, svalue VARCHAR(4096) NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id {auto},
  at VARCHAR(40) NOT NULL,
  actor VARCHAR(190) NOT NULL DEFAULT '',
  action VARCHAR(100) NOT NULL,
  target VARCHAR(255) NOT NULL DEFAULT '',
  ip VARCHAR(64) NOT NULL DEFAULT '',
  detail VARCHAR(2048) NOT NULL DEFAULT ''
);
"""
    if pg:
        ddl += (
            "CREATE UNIQUE INDEX IF NOT EXISTS one_superadmin ON users(role) WHERE role = 'superadmin';\n"
            "CREATE UNIQUE INDEX IF NOT EXISTS users_username_ci ON users(LOWER(username));\n"
            "CREATE UNIQUE INDEX IF NOT EXISTS spaces_name_ci ON spaces(LOWER(name));\n"
        )
    return ddl
