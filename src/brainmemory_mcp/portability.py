"""Engine-neutral JSON export / import of the whole instance.

The payload only contains plain strings and numbers, so a file exported from
SQLite can be imported into PostgreSQL or MySQL (and the other way round).
It carries the application data (users, spaces, members, API tokens, site
settings, audit log) and, optionally, the memory content of every space.
Secrets that cannot be moved (system DB password, JWT secret, encrypted SMTP
password, refresh tokens, 2FA codes) are never exported.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .appdb import DEFAULT_SPACE_ID, SITE_DEFAULTS, AppDB, new_id
from .spaces import SpaceManager

FORMAT = "brainmemory-export"
VERSION = 1
INCLUDES = ("users", "tokens", "settings", "audit", "memories")

COLS: dict[str, tuple[str, ...]] = {
    "users": (
        "id", "username", "password_hash", "display_name", "email", "email_verified",
        "twofa_enabled", "twofa_backup_codes", "role", "is_active", "must_change_password",
        "created_at", "last_login",
    ),
    "spaces": ("id", "name", "description", "owner_id", "created_at"),
    "space_members": ("space_id", "user_id", "role"),
    "api_tokens": (
        "id", "name", "token_hash", "prefix", "owner_id", "expires_at", "last_used",
        "revoked", "created_at", "token_enc", "token_last4", "regenerated_at",
    ),
    "token_spaces": ("token_id", "space_id", "access"),
    "site_settings": ("skey", "svalue"),
    "audit_log": ("at", "actor", "action", "target", "ip", "detail"),
}
NOT_EXPORTED_SETTINGS = {"smtp_password", "smtp_tested"}


def _pick(row: dict[str, Any], table: str) -> dict[str, Any]:
    return {c: row.get(c) for c in COLS[table] if c in row}


# --------------------------------------------------------------------------- #
def export_instance(
    db: AppDB, spaces: SpaceManager, include: list[str], app_version: str
) -> dict[str, Any]:
    inc = {i for i in include if i in INCLUDES}
    if "tokens" in inc:
        inc.add("users")  # tokens are owned by users
    tables: dict[str, list[dict[str, Any]]] = {}
    sel = lambda t, order="": db.query(  # noqa: E731
        f"SELECT {', '.join(COLS[t])} FROM {t}{order}"
    )
    tables["spaces"] = sel("spaces")
    tables["space_members"] = sel("space_members")
    if "users" in inc:
        tables["users"] = sel("users", " ORDER BY created_at")
    if "tokens" in inc:
        tables["api_tokens"] = sel("api_tokens")
        tables["token_spaces"] = sel("token_spaces")
    if "settings" in inc:
        tables["site_settings"] = [
            r for r in db.query("SELECT skey, svalue FROM site_settings")
            if r["skey"] not in NOT_EXPORTED_SETTINGS
        ]
    if "audit" in inc:
        tables["audit_log"] = db.query(
            "SELECT at, actor, action, target, ip, detail FROM audit_log ORDER BY id"
        )
    payload: dict[str, Any] = {
        "format": FORMAT,
        "version": VERSION,
        "app_version": app_version,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_engine": db.backend.engine,
        "include": sorted(inc),
        "tables": tables,
        "memories": {},
    }
    if "memories" in inc:
        for s in tables["spaces"]:
            payload["memories"][s["id"]] = spaces.store_for(s["id"]).export_data()
    return payload


# --------------------------------------------------------------------------- #
class PortError(ValueError):
    pass


def validate(payload: Any) -> None:
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise PortError("not a BrainMemory export file (format mismatch)")
    if int(payload.get("version", 0)) > VERSION:
        raise PortError("this export was made by a newer version; upgrade first")
    if not isinstance(payload.get("tables", {}), dict):
        raise PortError("malformed export: 'tables' must be an object")


def _stat() -> dict[str, Any]:
    return {"inserted": 0, "updated": 0, "skipped": 0, "conflicts": []}


def import_instance(
    db: AppDB,
    spaces: SpaceManager,
    payload: dict[str, Any],
    mode: str = "skip",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import ``payload``. ``mode``: ``skip`` keeps existing rows, ``overwrite`` updates them.

    ``dry_run`` only counts what would happen. The single superadmin is never
    duplicated: the exported superadmin maps onto the existing one (in
    ``overwrite`` mode its credentials are replaced).
    """
    validate(payload)
    if mode not in {"skip", "overwrite"}:
        raise PortError("mode must be 'skip' or 'overwrite'")
    over = mode == "overwrite"
    tables = payload.get("tables", {})
    report: dict[str, Any] = {t: _stat() for t in COLS}
    report["memories"] = {}
    admin = db.superadmin()
    idmap: dict[str, str] = {}     # exported user id -> id in this database
    skipped_users: set[str] = set()

    def exists(table: str, where: str, params: list[Any]) -> bool:
        return bool(db.query(f"SELECT 1 AS x FROM {table} WHERE {where}", params))

    def insert(table: str, row: dict[str, Any]) -> None:
        cols = [c for c in COLS[table] if c in row]
        db.execute(
            f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
            [row[c] for c in cols],
        )

    def update(table: str, row: dict[str, Any], keys: tuple[str, ...]) -> None:
        sets = [c for c in COLS[table] if c in row and c not in keys]
        if not sets:
            return
        db.execute(
            f"UPDATE {table} SET {', '.join(c + '=?' for c in sets)} "
            f"WHERE {' AND '.join(k + '=?' for k in keys)}",
            [*(row[c] for c in sets), *(row[k] for k in keys)],
        )

    def uid(old: Any) -> str | None:
        if old is None:
            return None
        if old in skipped_users:
            return None
        return idmap.get(old, old if exists("users", "id=?", [old]) else None)

    # ---- users ----
    users = tables.get("users", [])
    for u in users:
        st = report["users"]
        row = _pick(u, "users")
        if u.get("role") == "superadmin":
            idmap[u["id"]] = admin["id"]
            if over:
                clash = db.query(
                    "SELECT id FROM users WHERE username=? COLLATE NOCASE AND id<>?",
                    [row["username"], admin["id"]],
                )
                if not dry_run:
                    keep = {k: row[k] for k in ("password_hash", "display_name", "email") if k in row}
                    if not clash and row.get("username"):
                        keep["username"] = row["username"]
                    keep["id"] = admin["id"]
                    update("users", keep, ("id",))
                st["updated"] += 1
            else:
                st["skipped"] += 1
            continue
        row["role"] = "user"  # the exported file can never create another superadmin
        clash = db.query(
            "SELECT id FROM users WHERE username=? COLLATE NOCASE", [row.get("username", "")]
        )
        if clash and clash[0]["id"] != row["id"]:
            st["conflicts"].append(f"user '{row.get('username')}' exists with a different id")
            skipped_users.add(row["id"])
            continue
        idmap[row["id"]] = row["id"]
        if exists("users", "id=?", [row["id"]]):
            if over:
                if not dry_run:
                    update("users", row, ("id",))
                st["updated"] += 1
            else:
                st["skipped"] += 1
            continue
        if not dry_run:
            insert("users", {**row, "created_at": row.get("created_at") or datetime.now(timezone.utc).isoformat()})
        st["inserted"] += 1

    # ---- spaces ----
    present_spaces: set[str] = set()
    for sp in tables.get("spaces", []):
        st = report["spaces"]
        row = _pick(sp, "spaces")
        row["owner_id"] = uid(row.get("owner_id")) or admin["id"]
        clash = db.query("SELECT id FROM spaces WHERE name=? COLLATE NOCASE", [row["name"]])
        if clash and clash[0]["id"] != row["id"]:
            st["conflicts"].append(f"memory '{row['name']}' exists with a different id")
            continue
        present_spaces.add(row["id"])
        if exists("spaces", "id=?", [row["id"]]):
            if over and row["id"] != DEFAULT_SPACE_ID:
                if not dry_run:
                    update("spaces", {k: row[k] for k in ("id", "name", "description")}, ("id",))
                st["updated"] += 1
            else:
                st["skipped"] += 1
            continue
        if not dry_run:
            insert("spaces", row)
        st["inserted"] += 1

    def space_ok(sid: Any) -> bool:
        return sid in present_spaces or exists("spaces", "id=?", [sid])

    # ---- members ----
    for m in tables.get("space_members", []):
        st = report["space_members"]
        row = _pick(m, "space_members")
        row["user_id"] = uid(row.get("user_id"))
        if not row["user_id"] or not space_ok(row["space_id"]):
            st["skipped"] += 1
            continue
        if exists("space_members", "space_id=? AND user_id=?", [row["space_id"], row["user_id"]]):
            st["skipped"] += 1
            continue
        if not dry_run:
            insert("space_members", row)
        st["inserted"] += 1

    # ---- tokens ----
    token_ids: set[str] = set()
    for t in tables.get("api_tokens", []):
        st = report["api_tokens"]
        row = _pick(t, "api_tokens")
        row["owner_id"] = uid(row.get("owner_id"))
        if not row["owner_id"]:
            st["skipped"] += 1
            continue
        by_hash = db.query("SELECT id FROM api_tokens WHERE token_hash=?", [row["token_hash"]])
        if by_hash and by_hash[0]["id"] != row["id"]:
            st["conflicts"].append(f"token '{row['name']}' hash already used by another token")
            continue
        token_ids.add(row["id"])
        if exists("api_tokens", "id=?", [row["id"]]):
            if over:
                if not dry_run:
                    update("api_tokens", row, ("id",))
                st["updated"] += 1
            else:
                st["skipped"] += 1
            continue
        if not dry_run:
            insert("api_tokens", row)
        st["inserted"] += 1
    for ts in tables.get("token_spaces", []):
        st = report["token_spaces"]
        row = _pick(ts, "token_spaces")
        if not (row["token_id"] in token_ids or exists("api_tokens", "id=?", [row["token_id"]])) or not space_ok(row["space_id"]):
            st["skipped"] += 1
            continue
        if exists("token_spaces", "token_id=? AND space_id=?", [row["token_id"], row["space_id"]]):
            if over and not dry_run:
                update("token_spaces", row, ("token_id", "space_id"))
            st["updated" if over else "skipped"] += 1
            continue
        if not dry_run:
            insert("token_spaces", row)
        st["inserted"] += 1

    # ---- site settings / audit ----
    for s in tables.get("site_settings", []):
        st = report["site_settings"]
        key = s.get("skey")
        if key not in SITE_DEFAULTS or key in NOT_EXPORTED_SETTINGS:
            st["skipped"] += 1
            continue
        have = exists("site_settings", "skey=?", [key])
        if have and not over:
            st["skipped"] += 1
            continue
        if not dry_run:
            db.backend.upsert_kv("site_settings", "skey", "svalue", key, str(s.get("svalue", "")))
        st["updated" if have else "inserted"] += 1
    for a in tables.get("audit_log", []):
        st = report["audit_log"]
        row = _pick(a, "audit_log")
        if exists("audit_log", "at=? AND actor=? AND action=? AND target=?",
                  [row["at"], row["actor"], row["action"], row["target"]]):
            st["skipped"] += 1
            continue
        if not dry_run:
            insert("audit_log", row)
        st["inserted"] += 1

    # ---- memory content (per-space stores) ----
    for sid, data in (payload.get("memories") or {}).items():
        if not space_ok(sid):
            report["memories"][sid] = {"skipped": "space not imported"}
            continue
        if dry_run:
            n = len((data or {}).get("memories", []))
            report["memories"][sid] = {"would_import": n}
            continue
        try:
            report["memories"][sid] = spaces.store_for(sid).import_data(data, on_conflict=mode)
        except ValueError as exc:
            report["memories"][sid] = {"error": str(exc)}
    report["dry_run"] = dry_run
    report["mode"] = mode
    return report


def new_export_name(engine: str) -> str:
    return f"brainmemory-{engine}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{new_id()[:6]}.json"
