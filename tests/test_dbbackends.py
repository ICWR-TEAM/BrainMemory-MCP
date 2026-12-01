"""Database switching / migration tests.

SQLite always runs. PostgreSQL and MySQL run only when these env vars are set
(``host:port:user:password:database``), e.g.::

    BM_TEST_POSTGRES=127.0.0.1:58432:postgres:pgpass:bm
    BM_TEST_MYSQL=127.0.0.1:58306:root:mypass:bm
"""

from __future__ import annotations

import os

import pytest
from starlette.testclient import TestClient

from brainmemory_mcp.appdb import AppDB
from brainmemory_mcp.dashboard import build_app
from brainmemory_mcp.spaces import SpaceManager


def _cfg(engine: str, spec: str) -> dict[str, str]:
    host, port, user, password, name = spec.split(":")
    return {
        "db_engine": engine, "db_host": host, "db_port": port, "db_user": user,
        "db_password": password, "db_name": name,
    }


def _reset(engine: str, cfg: dict[str, str], tmp_path) -> None:
    """Empty the target database so every run starts from nothing."""
    db = AppDB(tmp_path / "reset")
    backend = db.make_backend(cfg)
    conn = backend._connect()
    try:
        cur = conn.cursor()
        if engine == "postgresql":
            cur.execute("DROP SCHEMA public CASCADE")
            cur.execute("CREATE SCHEMA public")
        else:
            cur.execute("SET FOREIGN_KEY_CHECKS=0")
            cur.execute("SHOW TABLES")
            for row in cur.fetchall():
                cur.execute(f"DROP TABLE `{list(row.values())[0]}`")
            cur.execute("SET FOREIGN_KEY_CHECKS=1")
    finally:
        conn.close()


@pytest.fixture(params=["sqlite", "postgresql", "mysql"])
def target(request, tmp_path):
    engine = request.param
    if engine == "sqlite":
        return engine, {"db_engine": "sqlite", "db_path": str(tmp_path / "other" / "app2.db")}
    spec = os.environ.get("BM_TEST_POSTGRES" if engine == "postgresql" else "BM_TEST_MYSQL")
    if not spec:
        pytest.skip(f"set BM_TEST_{'POSTGRES' if engine == 'postgresql' else 'MYSQL'} to run")
    cfg = _cfg(engine, spec)
    _reset(engine, cfg, tmp_path)
    return engine, cfg


def _login(client, user, pw):
    r = client.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_test_connection_and_copy_switch(tmp_path, target):
    engine, cfg = target
    db = AppDB(tmp_path / "data")
    pw = db.ensure_admin_password()
    client = TestClient(build_app(db, SpaceManager(db)))
    h = _login(client, "admin", pw)
    client.post(
        "/api/auth/change-password", json={"current_password": pw, "new_password": "NewPass123"}, headers=h
    )
    h = _login(client, "admin", "NewPass123")
    client.post("/api/admin/users", json={"username": "Alice", "password": "Passw0rdX"}, headers=h)
    sp = client.post("/api/spaces", json={"name": "Team"}, headers=h).json()["space"]
    client.put("/api/admin/site-settings", json={"register_enabled": True, "site_name": "Moved"}, headers=h)
    client.post(
        "/api/tokens", json={"name": "t", "spaces": [{"space_id": sp["id"], "access": "read"}]}, headers=h
    )

    # Test connection reports version + DDL permission
    r = client.post("/api/admin/system-settings/test", json={"settings": cfg}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["can_create_tables"] is True

    # wrong confirmation password is refused and nothing changes
    r = client.post(
        "/api/admin/system-settings/apply", json={"settings": cfg, "password": "bad", "copy_data": True}, headers=h
    )
    assert r.status_code == 403
    assert db.backend.engine == "sqlite" and db.path.name == "app.db"

    # apply with data copy (atomic swap, same process, no restart)
    r = client.post(
        "/api/admin/system-settings/apply",
        json={"settings": cfg, "password": "NewPass123", "copy_data": True},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["copied"] is True
    assert db.backend.engine == engine

    # the running app now serves from the new database
    h2 = _login(client, "admin", "NewPass123")
    users = client.get("/api/admin/users", headers=h2).json()["users"]
    assert {u["username"] for u in users} == {"admin", "Alice"}
    assert client.get("/api/public/config").json()["register_enabled"] is True
    assert db.site_get("site_name") == "Moved"
    assert db.find_space("team")["id"] == sp["id"]  # case-insensitive lookup works everywhere
    # unique usernames are case-insensitive on every engine
    dup = client.post("/api/admin/users", json={"username": "alice", "password": "Passw0rdX"}, headers=h2)
    assert dup.status_code == 409
    # writes work (insert-ignore, upsert, autoincrement audit)
    for _ in range(2):
        r = client.post(f"/api/spaces/{sp['id']}/members", json={"username": "Alice"}, headers=h2)
        assert r.status_code == 201
    db.site_set("site_name", "Again")
    assert db.site_get("site_name") == "Again"
    assert client.get("/api/admin/audit", headers=h2).json()["audit"]
    info = db.migration_info()["app database"]
    assert info["applied"] == [1, 2, 3] and info["latest"] == 3

    # a copy into a non-empty target is refused
    if engine != "sqlite":
        with pytest.raises(ValueError):
            db.switch_backend(cfg, copy_data=True)

    # a second instance restarts straight into the configured database
    again = AppDB(tmp_path / "data")
    assert again.backend.engine == engine and again.fallback_reason is None


def test_switch_without_copy_seeds_superadmin(tmp_path, target):
    engine, cfg = target
    db = AppDB(tmp_path / "data")
    pw = db.ensure_admin_password()
    admin_id = db.superadmin()["id"]
    summary = db.switch_backend(cfg, copy_data=False)
    assert summary["seeded"] is True
    # same superadmin (id + credentials) survives, nobody is locked out
    assert db.superadmin()["id"] == admin_id
    client = TestClient(build_app(db, SpaceManager(db)))
    assert client.post("/api/auth/login", json={"username": "admin", "password": pw}).status_code == 200
    assert db.find_space("default") is not None


def test_unreachable_database_falls_back_to_sqlite(tmp_path):
    seed = AppDB(tmp_path)
    seed.system.set("db_engine", "postgresql")
    seed.system.set("db_host", "127.0.0.1")
    seed.system.set("db_port", "1")
    seed.system.set("db_name", "x")
    seed.system.set("db_user", "x")
    db = AppDB(tmp_path)
    assert db.backend.engine == "sqlite"
    assert db.fallback_reason


def test_failed_switch_keeps_old_database(tmp_path):
    db = AppDB(tmp_path)
    with pytest.raises(Exception):
        db.switch_backend({"db_engine": "postgresql", "db_host": "127.0.0.1", "db_port": "1",
                           "db_name": "x", "db_user": "x"})
    assert db.backend.engine == "sqlite"
    assert db.superadmin()["username"] == "admin"
