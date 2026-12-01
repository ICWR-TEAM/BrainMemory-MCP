"""Application database (users, spaces, tokens, settings) + system.db.

``system.db`` is a tiny always-on SQLite file that only holds *system*
settings (read live, so changes apply without a restart). ``app.db`` holds
users, refresh tokens, 2FA codes, spaces, API tokens, site settings and the
audit log. Both use an auto-migration runner (``schema_migrations``): an empty
database is fully installed on first connect.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .auth import decrypt_secret, encrypt_secret, hash_password
from .dbbackend import ENGINES, Backend, ServerBackend, SqliteBackend, server_ddl

DEFAULT_SPACE_ID = "default"

SYSTEM_DEFAULTS: dict[str, str] = {
    "db_engine": "sqlite",
    "db_path": "",
    "db_host": "",
    "db_port": "",
    "db_name": "",
    "db_user": "",
    "db_password": "",
    "db_ssl_mode": "",
    "db_timeout": "30",
    "log_level": "info",
    "token_default_days": "90",
    "cors_origins": "",
    "allow_token_reveal": "true",
    "export_max_mb": "100",
    "jwt_secret": "",
}
SYSTEM_SECRETS = {"db_password", "jwt_secret"}

SITE_DEFAULTS: dict[str, str] = {
    "site_name": "BrainMemory",
    "default_theme": "dark",
    "register_enabled": "false",
    "access_ttl": "900",
    "refresh_ttl": "604800",
    "max_login_failures": "5",
    "twofa_enabled": "false",
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_security": "starttls",
    "smtp_username": "",
    "smtp_password": "",
    "smtp_from_address": "",
    "smtp_from_name": "BrainMemory",
    "smtp_tested": "false",
}
SITE_SECRETS = {"smtp_password"}
SITE_BOOLS = {"register_enabled", "twofa_enabled", "smtp_tested"}


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


_MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "initial",
        """
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL DEFAULT '',
  display_name TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  email_verified INTEGER NOT NULL DEFAULT 0,
  twofa_enabled INTEGER NOT NULL DEFAULT 0,
  twofa_backup_codes TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('superadmin','user')),
  is_active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  failed_logins INTEGER NOT NULL DEFAULT 0,
  locked_until REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_login TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_superadmin ON users(role) WHERE role = 'superadmin';
CREATE TABLE IF NOT EXISTS refresh_tokens (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE,
  family TEXT NOT NULL,
  expires_at REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0,
  replaced_by TEXT,
  ip TEXT NOT NULL DEFAULT '',
  user_agent TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS twofa_codes (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL,
  purpose TEXT NOT NULL,
  email TEXT NOT NULL DEFAULT '',
  expires_at REAL NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  used_at TEXT,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS spaces (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  description TEXT NOT NULL DEFAULT '',
  owner_id TEXT NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS space_members (
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner','member')),
  PRIMARY KEY (space_id, user_id)
);
CREATE TABLE IF NOT EXISTS api_tokens (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  prefix TEXT NOT NULL,
  owner_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at REAL,
  last_used TEXT,
  revoked INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS token_spaces (
  token_id TEXT NOT NULL REFERENCES api_tokens(id) ON DELETE CASCADE,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  access TEXT NOT NULL DEFAULT 'read' CHECK (access IN ('read','write')),
  PRIMARY KEY (token_id, space_id)
);
CREATE TABLE IF NOT EXISTS site_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  ip TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT ''
);
""",
    ),
    (
        2,
        "site_settings_skey_svalue",
        """
ALTER TABLE site_settings RENAME COLUMN "key" TO skey;
ALTER TABLE site_settings RENAME COLUMN "value" TO svalue;
""",
    ),
    (
        3,
        "api_token_reveal",
        """
ALTER TABLE api_tokens ADD COLUMN token_enc TEXT NOT NULL DEFAULT '';
ALTER TABLE api_tokens ADD COLUMN token_last4 TEXT NOT NULL DEFAULT '';
ALTER TABLE api_tokens ADD COLUMN regenerated_at TEXT;
""",
    ),
]

# Same three columns for PostgreSQL/MySQL. MySQL forbids a DEFAULT on TEXT, so
# the server engines use VARCHAR(2048) (an encrypted API token is ~90 chars).
_TOKEN_REVEAL_COLS = (
    ("token_enc", "VARCHAR(2048) NOT NULL DEFAULT ''"),
    ("token_last4", "VARCHAR(2048) NOT NULL DEFAULT ''"),
    ("regenerated_at", "VARCHAR(40)"),
)

def _token_reveal_sql(engine: str) -> str:
    """Migration 3 for PostgreSQL/MySQL: add the reveal columns when missing.

    ``server_ddl()`` already creates them on a brand-new database, so this has
    to be idempotent: PostgreSQL supports ``ADD COLUMN IF NOT EXISTS``; MySQL
    has no such syntax, so each column is guarded through ``information_schema``
    and applied with a prepared statement.
    """
    if engine == "postgresql":
        return "".join(
            f"ALTER TABLE api_tokens ADD COLUMN IF NOT EXISTS {name} {decl};\n"
            for name, decl in _TOKEN_REVEAL_COLS
        )
    out: list[str] = []
    for name, decl in _TOKEN_REVEAL_COLS:
        alter = f"ALTER TABLE api_tokens ADD COLUMN {name} {decl}".replace("'", "''")
        out.append(
            f"SET @bm_ddl = (SELECT IF(COUNT(*)=0, '{alter}', 'SELECT 1') "
            "FROM information_schema.columns WHERE table_schema=DATABASE() "
            f"AND table_name='api_tokens' AND column_name='{name}');\n"
            "PREPARE bm_stmt FROM @bm_ddl;\n"
            "EXECUTE bm_stmt;\n"
            "DEALLOCATE PREPARE bm_stmt;\n"
        )
    return "".join(out)


def server_migrations(engine: str) -> list[tuple[int, str, str]]:
    """PostgreSQL/MySQL: one full-schema migration (+ no-ops to align with SQLite v2/v3)."""
    return [
        (1, "initial", server_ddl(engine)),
        (2, "site_settings_skey_svalue", "SELECT 1;\n"),
        (3, "api_token_reveal", _token_reveal_sql(engine)),
    ]


_SYSTEM_MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "initial",
        """
CREATE TABLE IF NOT EXISTS system_settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, is_secret INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL DEFAULT ''
);
""",
    ),
]


def _migrate(path: Path, migrations: list[tuple[int, str, str]]) -> list[int]:
    """Apply pending migrations to a SQLite file; return the versions applied."""
    return SqliteBackend(path).migrate(migrations)


def migration_status(data_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for fname, migs in (("system.db", _SYSTEM_MIGRATIONS), ("app.db", _MIGRATIONS)):
        p = data_dir / fname
        done: list[int] = []
        if p.exists():
            conn = sqlite3.connect(p)
            try:
                done = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
            except sqlite3.OperationalError:
                pass
            finally:
                conn.close()
        out[fname] = {"applied": done, "latest": migs[-1][0]}
    return out


class SystemSettings:
    """Live, restart-free system settings backed by ``system.db``."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.path = data_dir / "system.db"
        _migrate(self.path, _SYSTEM_MIGRATIONS)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def env_name(key: str) -> str:
        return "BRAINMEMORY_" + key.upper()

    def is_locked(self, key: str) -> bool:
        return bool(os.environ.get(self.env_name(key)))

    def get(self, key: str) -> str:
        env = os.environ.get(self.env_name(key))
        if env:
            return env
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return SYSTEM_DEFAULTS.get(key, "")
        value = row["value"]
        return decrypt_secret(value, self.data_dir) if key in SYSTEM_SECRETS else value

    def set(self, key: str, value: str, actor: str = "") -> None:
        if key not in SYSTEM_DEFAULTS:
            raise ValueError(f"unknown system setting: {key}")
        stored = encrypt_secret(value, self.data_dir) if key in SYSTEM_SECRETS and value else value
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO system_settings(key,value,is_secret,updated_at,updated_by) "
                "VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "is_secret=excluded.is_secret, updated_at=excluded.updated_at, "
                "updated_by=excluded.updated_by",
                (key, stored, int(key in SYSTEM_SECRETS), utcnow(), actor),
            )

    def public_view(self) -> dict[str, Any]:
        """All settings; secrets are never returned (only whether they are set)."""
        out: dict[str, Any] = {}
        for key in SYSTEM_DEFAULTS:
            if key == "jwt_secret":
                continue
            val = self.get(key)
            if key in SYSTEM_SECRETS:
                out[key] = {"set": bool(val), "locked": self.is_locked(key)}
            else:
                out[key] = {"value": val, "locked": self.is_locked(key)}
        return out

    def jwt_secret(self) -> str:
        secret = self.get("jwt_secret")
        if not secret:
            secret = secrets.token_hex(32)
            self.set("jwt_secret", secret, "system")
        return secret


class AppDB:
    """Application database facade over a pluggable backend (SQLite/PostgreSQL/MySQL)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.system = SystemSettings(self.data_dir)
        self.fallback_reason: str | None = None
        self.backend: Backend = self._open_backend()
        self.migrated = self.backend.migrate(self._migrations_for(self.backend))
        self.seed()

    # -- backend selection / hot swap -------------------------------------- #
    @property
    def path(self) -> Path | None:
        return getattr(self.backend, "path", None)

    def _cfg(self, overrides: dict[str, str] | None = None) -> dict[str, str]:
        cfg = {k: self.system.get(k) for k in SYSTEM_DEFAULTS if k.startswith("db_")}
        cfg.update({k: str(v) for k, v in (overrides or {}).items() if k in cfg})
        return cfg

    def make_backend(self, overrides: dict[str, str] | None = None) -> Backend:
        cfg = self._cfg(overrides)
        engine = cfg.get("db_engine") or "sqlite"
        if engine not in ENGINES:
            raise ValueError(f"unknown database engine: {engine}")
        if engine == "sqlite":
            return SqliteBackend(Path(cfg.get("db_path") or self.data_dir / "app.db"))
        return ServerBackend(engine, cfg)

    @staticmethod
    def _migrations_for(backend: Backend) -> list[tuple[int, str, str]]:
        return _MIGRATIONS if backend.engine == "sqlite" else server_migrations(backend.engine)

    def _open_backend(self) -> Backend:
        try:
            backend = self.make_backend()
            backend.query("SELECT 1")
            return backend
        except Exception as exc:  # noqa: BLE001 - a bad DB must not lock the admin out
            import sys

            self.fallback_reason = f"{type(exc).__name__}: {exc}"
            print(
                f"WARNING: configured database unavailable ({self.fallback_reason}); "
                "falling back to the local SQLite app.db",
                file=sys.stderr,
                flush=True,
            )
            return SqliteBackend(self.data_dir / "app.db")

    def test_connection(self, overrides: dict[str, str]) -> dict[str, Any]:
        backend = self.make_backend(overrides)
        if isinstance(backend, ServerBackend):
            info = backend.probe()
        else:
            backend.query("SELECT 1")
            info = {"version": "sqlite " + __import__("sqlite3").sqlite_version, "can_create_tables": True}
        info["target"] = backend.describe()
        return info

    _COPY_ORDER = (
        "users", "spaces", "space_members", "api_tokens", "token_spaces",
        "refresh_tokens", "twofa_codes", "site_settings", "audit_log",
    )

    def _counts(self, backend: Backend) -> dict[str, int]:
        return {t: backend.query(f"SELECT COUNT(*) AS c FROM {t}")[0]["c"] for t in self._COPY_ORDER}

    def switch_backend(self, overrides: dict[str, str], copy_data: bool = False) -> dict[str, Any]:
        """Migrate a new database and atomically start using it.

        The old backend keeps serving until the new one is fully ready; on any
        error nothing changes. With ``copy_data`` the (empty) target receives all
        rows; otherwise an empty target is seeded with the current superadmin
        (same id/username/password) so nobody is locked out.
        """
        new = self.make_backend(overrides)
        old = self.backend
        migs = self._migrations_for(new)
        new.migrate(migs)
        target_has_users = new.query("SELECT COUNT(*) AS c FROM users")[0]["c"] > 0
        summary: dict[str, Any] = {"target": new.describe(), "copied": False, "seeded": False}
        if copy_data:
            if target_has_users:
                raise ValueError("target database is not empty; refusing to copy over existing data")
            for table in self._COPY_ORDER:
                for row in old.query(f"SELECT * FROM {table}"):
                    if table == "audit_log":
                        row.pop("id", None)
                    if table == "site_settings":
                        row = {"skey": row["skey"], "svalue": row["svalue"]}
                    cols = list(row)
                    new.execute(
                        f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                        [row[c] for c in cols],
                    )
            src, dst = self._counts(old), self._counts(new)
            if src != dst:
                raise RuntimeError(f"row-count mismatch after copy: {src} vs {dst}")
            summary.update(copied=True, counts=dst)
        elif not target_has_users:
            self._seed_into(new, template=self.superadmin())
            summary["seeded"] = True
        self.backend = new  # atomic swap; in-flight requests finish on the old object
        self.fallback_reason = None
        return summary

    # -- low level ---------------------------------------------------------- #
    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        return self.backend.execute(sql, params)

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return self.backend.query(sql, params)

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def migration_info(self) -> dict[str, Any]:
        migs = self._migrations_for(self.backend)
        all_v = [m[0] for m in migs]
        applied = self.backend.applied()
        sys_applied = SqliteBackend(self.system.path).applied()
        sys_all = [m[0] for m in _SYSTEM_MIGRATIONS]
        return {
            "system.db": {
                "applied": sys_applied,
                "latest": sys_all[-1],
                "pending": [v for v in sys_all if v not in sys_applied],
                "engine": "sqlite",
                "target": f"sqlite:{self.system.path}",
            },
            "app database": {
                "engine": self.backend.engine,
                "target": self.backend.describe(),
                "applied": applied,
                "latest": all_v[-1],
                "pending": [v for v in all_v if v not in applied],
                "fallback_reason": self.fallback_reason,
            },
        }

    def run_migrations(self) -> dict[str, Any]:
        """Apply any pending migrations to both databases; returns what ran."""
        ran_app = self.backend.migrate(self._migrations_for(self.backend))
        ran_sys = SqliteBackend(self.system.path).migrate(_SYSTEM_MIGRATIONS)
        return {"app database": ran_app, "system.db": ran_sys}

    # -- seed --------------------------------------------------------------- #
    def seed(self) -> None:
        self._seed_into(self.backend)

    def _seed_into(self, backend: Backend, template: dict[str, Any] | None = None) -> None:
        t = template or {}
        if not backend.query("SELECT id FROM users WHERE role='superadmin'"):
            backend.execute(
                "INSERT INTO users(id,username,password_hash,display_name,email,role,"
                "must_change_password,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    t.get("id") or new_id(), t.get("username", "admin"), t.get("password_hash", ""),
                    t.get("display_name", "Administrator"), t.get("email", ""), "superadmin",
                    t.get("must_change_password", 1), t.get("created_at") or utcnow(),
                ),
            )
        admin = backend.query("SELECT * FROM users WHERE role='superadmin'")[0]
        if not backend.query("SELECT id FROM spaces WHERE id=?", (DEFAULT_SPACE_ID,)):
            backend.execute(
                "INSERT INTO spaces(id,name,description,owner_id,created_at) VALUES(?,?,?,?,?)",
                (DEFAULT_SPACE_ID, "default", "Default memory space", admin["id"], utcnow()),
            )
            backend.execute(
                "INSERT OR IGNORE INTO space_members VALUES(?,?,?)",
                (DEFAULT_SPACE_ID, admin["id"], "owner"),
            )

    def superadmin(self) -> dict[str, Any]:
        row = self.one("SELECT * FROM users WHERE role='superadmin'")
        assert row is not None
        return row

    def ensure_admin_password(self) -> str | None:
        """Give the superadmin a password if unset. Returns the plain password
        only when one was generated (so it can be printed once)."""
        admin = self.superadmin()
        if admin["password_hash"]:
            return None
        plain = os.environ.get("BRAINMEMORY_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        self.execute(
            "UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",
            (hash_password(plain), admin["id"]),
        )
        return plain

    def reset_admin(self, password: str | None = None, disable_2fa: bool = False) -> str:
        plain = password or secrets.token_urlsafe(12)
        admin = self.superadmin()
        self.execute(
            "UPDATE users SET password_hash=?, must_change_password=1, failed_logins=0, "
            "locked_until=0, is_active=1 WHERE id=?",
            (hash_password(plain), admin["id"]),
        )
        if disable_2fa:
            self.execute("UPDATE users SET twofa_enabled=0 WHERE id=?", (admin["id"],))
        self.execute("DELETE FROM refresh_tokens WHERE user_id=?", (admin["id"],))
        return plain

    # -- site settings ------------------------------------------------------ #
    def site_get(self, key: str) -> str:
        row = self.one("SELECT svalue AS value FROM site_settings WHERE skey=?", (key,))
        if row is None:
            return SITE_DEFAULTS.get(key, "")
        return decrypt_secret(row["value"], self.data_dir) if key in SITE_SECRETS else row["value"]

    def site_bool(self, key: str) -> bool:
        return self.site_get(key).strip().lower() in {"1", "true", "yes", "on"}

    def site_int(self, key: str) -> int:
        try:
            return int(self.site_get(key))
        except ValueError:
            return int(SITE_DEFAULTS.get(key, "0"))

    def site_set(self, key: str, value: str) -> None:
        if key not in SITE_DEFAULTS:
            raise ValueError(f"unknown site setting: {key}")
        stored = encrypt_secret(value, self.data_dir) if key in SITE_SECRETS and value else value
        self.backend.upsert_kv("site_settings", "skey", "svalue", key, stored)

    def site_view(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in SITE_DEFAULTS:
            val = self.site_get(key)
            if key in SITE_SECRETS:
                out[key] = {"set": bool(val)}
            elif key in SITE_BOOLS:
                out[key] = val.strip().lower() in {"1", "true", "yes", "on"}
            else:
                out[key] = val
        return out

    # -- audit -------------------------------------------------------------- #
    def audit(self, actor: str, action: str, target: str = "", ip: str = "", detail: str = "") -> None:
        self.execute(
            "INSERT INTO audit_log(at,actor,action,target,ip,detail) VALUES(?,?,?,?,?,?)",
            (utcnow(), actor, action, target, ip, detail),
        )

    # -- spaces ------------------------------------------------------------- #
    def space_dir(self, space_id: str) -> Path:
        if space_id == DEFAULT_SPACE_ID:
            return self.data_dir
        return self.data_dir / "spaces" / space_id

    def find_space(self, ref: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM spaces WHERE id=? OR name=? COLLATE NOCASE", (ref, ref))

    def space_role(self, space_id: str, user: dict[str, Any]) -> str | None:
        """'owner' | 'member' | None. Superadmin counts as owner everywhere."""
        if user["role"] == "superadmin":
            return "owner"
        row = self.one(
            "SELECT role FROM space_members WHERE space_id=? AND user_id=?", (space_id, user["id"])
        )
        return row["role"] if row else None
