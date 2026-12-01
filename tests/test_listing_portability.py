"""Server-side pagination/filters on every list endpoint + engine-neutral JSON export/import."""

from __future__ import annotations

import os
import time

import pytest
from starlette.testclient import TestClient

from brainmemory_mcp.appdb import AppDB
from brainmemory_mcp.dashboard import build_app
from brainmemory_mcp.server import TokenAuthMiddleware
from brainmemory_mcp.spaces import SpaceManager

ADMIN_PW = "admin-pass-1"


def make(tmp, name="a"):
    db = AppDB(tmp / name)
    pw = db.ensure_admin_password()
    client = TestClient(build_app(db, SpaceManager(db)))
    d = client.post("/api/auth/login", json={"username": "admin", "password": pw}).json()
    r = client.post(
        "/api/auth/change-password",
        json={"current_password": pw, "new_password": ADMIN_PW},
        headers={"Authorization": "Bearer " + d["access_token"]},
    ).json()
    return db, client, {"Authorization": "Bearer " + r["access_token"]}


@pytest.fixture()
def env(tmp_path):
    return make(tmp_path)


def test_password_policy_only_needs_length(env):
    _, c, h = env
    ok = c.post("/api/admin/users", json={"username": "lower", "password": "alllowercase"}, headers=h)
    assert ok.status_code == 201
    short = c.post("/api/admin/users", json={"username": "short", "password": "abc1234"}, headers=h)
    assert short.status_code == 400 and "8 characters" in short.json()["error"]


def seed_memories(c, h, n=30):
    sid = c.post("/api/spaces", json={"name": "Lists"}, headers=h).json()["space"]["id"]
    for i in range(n):
        c.post(
            f"/api/spaces/{sid}/memories",
            json={"content": f"note {i:02d} about {'alpha' if i % 3 == 0 else 'beta'}",
                  "category": "even" if i % 2 == 0 else "odd",
                  "tags": ["t3"] if i % 3 == 0 else ["other"], "importance": 1 + i % 5},
            headers=h,
        )
    return sid


def test_memories_pagination_filters_sort_and_facets(env):
    _, c, h = env
    sid = seed_memories(c, h)
    get = lambda **q: c.get(f"/api/spaces/{sid}/memories", params=q, headers=h).json()  # noqa: E731
    p1, p2 = get(limit=10, offset=0, sort="content", order="asc"), get(limit=10, offset=10, sort="content", order="asc")
    assert p1["total"] == 30 and len(p1["memories"]) == 10 and len(p2["memories"]) == 10
    assert p1["memories"][0]["content"] < p2["memories"][0]["content"]
    assert not {m["id"] for m in p1["memories"]} & {m["id"] for m in p2["memories"]}
    assert get(offset=25, limit=10)["memories"].__len__() == 5
    assert get(category="even")["total"] == 15
    assert get(category="even,odd")["total"] == 30
    assert get(tags="t3")["total"] == 10
    assert get(min_importance=5)["total"] == 6
    assert get(category="even", tags="t3", min_importance=3)["total"] == len(
        [i for i in range(30) if i % 2 == 0 and i % 3 == 0 and 1 + i % 5 >= 3]
    )
    top = get(sort="importance", order="desc", limit=3)["memories"]
    assert all(m["importance"] == 5 for m in top)
    s = get(q="alpha", limit=4)
    assert s["total"] >= 10 and len(s["memories"]) == 4
    assert get(q="alpha", category="odd")["total"] == len([i for i in range(30) if i % 3 == 0 and i % 2])
    f = get(facets=1, limit=1)["facets"]
    assert f["categories"] == {"even": 15, "odd": 15} and f["tags"]["t3"] == 10
    assert c.get(f"/api/spaces/{sid}/memories", params={"limit": "x"}, headers=h).status_code == 400


def test_trash_spaces_members_pagination(env):
    _, c, h = env
    sid = seed_memories(c, h, 12)
    ids = [m["id"] for m in c.get(f"/api/spaces/{sid}/memories", params={"limit": 12}, headers=h).json()["memories"]]
    for i in ids:
        c.delete(f"/api/spaces/{sid}/memories/{i}", headers=h)
    t = c.get(f"/api/spaces/{sid}/trash", params={"limit": 5, "offset": 10}, headers=h).json()
    assert t["total"] == 12 and len(t["trash"]) == 2 and t["trash"][0]["memory"]["content"]
    assert c.get(f"/api/spaces/{sid}/trash", params={"q": "alpha"}, headers=h).json()["total"] == 4

    for n in range(6):
        c.post("/api/spaces", json={"name": f"Room {n}", "description": "x" if n % 2 else "y"}, headers=h)
    sp = c.get("/api/spaces", params={"limit": 3, "offset": 3, "sort": "name"}, headers=h).json()
    assert sp["total"] == 8 and len(sp["spaces"]) == 3  # default + Lists + 6 rooms
    assert c.get("/api/spaces", params={"q": "room"}, headers=h).json()["total"] == 6
    assert c.get("/api/spaces", params={"q": "room 1"}, headers=h).json()["total"] == 1

    for n in range(7):
        c.post("/api/admin/users", json={"username": f"user{n}", "password": "password-ok"}, headers=h)
        c.post(f"/api/spaces/{sid}/members", json={"username": f"user{n}"}, headers=h)
    m = c.get(f"/api/spaces/{sid}/members", params={"limit": 3, "offset": 6}, headers=h).json()
    assert m["total"] == 8 and len(m["members"]) == 2 and m["members"][0]["role"] in {"owner", "member"}
    assert c.get(f"/api/spaces/{sid}/members", params={"q": "user3"}, headers=h).json()["total"] == 1
    assert c.get(f"/api/spaces/{sid}/members", params={"role": "owner"}, headers=h).json()["total"] == 1


def test_users_tokens_audit_sessions_pagination(env):
    db, c, h = env
    sid = c.post("/api/spaces", json={"name": "T"}, headers=h).json()["space"]["id"]
    for n in range(9):
        c.post("/api/admin/users", json={"username": f"person{n}", "password": "password-ok",
                                         "email": f"p{n}@x.io"}, headers=h)
    c.patch(f"/api/admin/users/{c.get('/api/admin/users', params={'q': 'person4'}, headers=h).json()['users'][0]['id']}",
            json={"is_active": False}, headers=h)
    u = c.get("/api/admin/users", params={"limit": 4, "offset": 8, "sort": "username"}, headers=h).json()
    assert u["total"] == 10 and len(u["users"]) == 2
    assert c.get("/api/admin/users", params={"q": "p3@x.io"}, headers=h).json()["total"] == 1
    assert c.get("/api/admin/users", params={"active": "no"}, headers=h).json()["total"] == 1
    assert c.get("/api/admin/users", params={"active": "yes"}, headers=h).json()["total"] == 9

    ids = []
    for n in range(7):
        r = c.post("/api/tokens", json={"name": f"tok-{n}", "expires_days": 0,
                                        "spaces": [{"space_id": sid, "access": "read"}]}, headers=h)
        ids.append(r.json()["info"]["id"])
    c.post(f"/api/tokens/{ids[0]}/revoke", headers=h)
    c.post("/api/tokens", json={"name": "short", "expires_days": 1, "spaces": [{"space_id": sid, "access": "read"}]},
           headers=h)
    db.execute("UPDATE api_tokens SET expires_at=? WHERE name='short'", (time.time() - 5,))
    g = lambda **q: c.get("/api/tokens", params=q, headers=h).json()  # noqa: E731
    assert g()["total"] == 8 and len(g(limit=3, offset=6)["tokens"]) == 2
    assert g(status="revoked")["total"] == 1 and g(status="expired")["total"] == 1
    assert g(status="active")["total"] == 6
    assert g(q="tok-3")["total"] == 1
    assert [t["name"] for t in g(sort="name", order="asc", limit=2)["tokens"]] == ["short", "tok-0"]

    a = lambda **q: c.get("/api/admin/audit", params=q, headers=h).json()  # noqa: E731
    all_rows = a(limit=500)
    assert all_rows["total"] > 10
    assert len(a(limit=5, offset=5)["audit"]) == 5
    assert a(action="user_create")["total"] == 9
    assert a(q="tok-3")["total"] == 1
    assert a(actor="admin", action="token_revoke")["total"] == 1
    assert a(since="2999-01-01")["total"] == 0
    assert a(until="2000-01-01")["total"] == 0
    fac = a(facets=1, limit=1)["facets"]
    assert "user_create" in fac["actions"] and "admin" in fac["actors"]

    s = c.get("/api/auth/sessions", params={"limit": 1}, headers=h).json()
    assert s["total"] >= 1 and len(s["sessions"]) == 1


def test_migrate_endpoint_reports_pending(env):
    _, c, h = env
    info = c.get("/api/admin/system-settings", headers=h).json()["migrations"]
    assert info["app database"]["pending"] == [] and info["system.db"]["pending"] == []
    r = c.post("/api/admin/system-settings/migrate", headers=h)
    assert r.status_code == 200 and r.json()["ran"] == {"app database": [], "system.db": []}


# ----------------------------------------------------------------- export / import #
def populate(c, h):
    c.post("/api/admin/users", json={"username": "alice", "password": "alice-pass-1", "display_name": "Alice",
                                      "email": "a@x.io"}, headers=h)
    sid = c.post("/api/spaces", json={"name": "Shared", "description": "d"}, headers=h).json()["space"]["id"]
    c.post(f"/api/spaces/{sid}/members", json={"username": "alice"}, headers=h)
    a = c.post(f"/api/spaces/{sid}/memories", json={"content": "first memory", "category": "x", "tags": ["k"]},
               headers=h).json()["memory"]["id"]
    b = c.post(f"/api/spaces/{sid}/memories", json={"content": "second memory"}, headers=h).json()["memory"]["id"]
    c.post(f"/api/spaces/{sid}/links", json={"source_id": a, "target_id": b, "relation": "supports"}, headers=h)
    c.post(f"/api/spaces/{sid}/memories/{a}/details", json={"content": "a detail"}, headers=h)
    tok = c.post("/api/tokens", json={"name": "portable", "spaces": [{"space_id": sid, "access": "write"}]}, headers=h)
    c.put("/api/admin/site-settings", json={"register_enabled": True, "site_name": "Exported Site"}, headers=h)
    return sid, tok.json()["token"]


def targets(tmp_path):
    out = [("sqlite", None)]
    for engine, var in (("postgresql", "BM_TEST_POSTGRES"), ("mysql", "BM_TEST_MYSQL")):
        spec = os.environ.get(var)
        if spec:
            host, port, user, pw, name = spec.split(":")
            out.append((engine, {"db_engine": engine, "db_host": host, "db_port": port, "db_user": user,
                                 "db_password": pw, "db_name": name}))
    return out


@pytest.mark.parametrize("engine", ["sqlite", "postgresql", "mysql"])
def test_export_import_roundtrip_across_engines(tmp_path, engine):
    cfg = None
    if engine != "sqlite":
        var = "BM_TEST_POSTGRES" if engine == "postgresql" else "BM_TEST_MYSQL"
        if not os.environ.get(var):
            pytest.skip(f"set {var} to run")
        host, port, user, pw, name = os.environ[var].split(":")
        cfg = {"db_engine": engine, "db_host": host, "db_port": port, "db_user": user, "db_password": pw, "db_name": name}

    adb, ac, ah = make(tmp_path, "src")
    sid, token = populate(ac, ah)
    bad = ac.post("/api/admin/export", json={"password": "nope"}, headers=ah)
    assert bad.status_code == 403
    r = ac.post("/api/admin/export", json={"password": ADMIN_PW}, headers=ah)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    payload = r.json()
    assert payload["format"] == "brainmemory-export" and payload["source_engine"] == "sqlite"
    assert {u["username"] for u in payload["tables"]["users"]} == {"admin", "alice"}
    assert "smtp_password" not in {s["skey"] for s in payload["tables"]["site_settings"]}
    assert len(payload["memories"][sid]["memories"]) == 2

    bdb, bc, bh = make(tmp_path, "dst")
    if cfg:  # target lives on another database engine
        from tests.test_dbbackends import _reset  # noqa: PLC0415

        _reset(engine, cfg, tmp_path)
        bdb.switch_backend(cfg, copy_data=False)
        d = bc.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).json()
        bh = {"Authorization": "Bearer " + d["access_token"]}
    assert bdb.backend.engine == engine

    dry = bc.post("/api/admin/import", json={"data": payload, "mode": "skip", "dry_run": True}, headers=bh).json()["report"]
    assert dry["dry_run"] is True and dry["users"]["inserted"] == 1 and dry["spaces"]["inserted"] == 1
    assert bc.get("/api/admin/users", headers=bh).json()["total"] == 1  # dry run wrote nothing
    assert bc.post("/api/admin/import", json={"data": payload, "password": "wrong"}, headers=bh).status_code == 403
    assert bc.post("/api/admin/import", json={"data": {"format": "other"}, "password": ADMIN_PW},
                   headers=bh).status_code == 400

    rep = bc.post("/api/admin/import", json={"data": payload, "mode": "skip", "password": ADMIN_PW}, headers=bh)
    assert rep.status_code == 200, rep.text
    rep = rep.json()["report"]
    assert rep["users"]["inserted"] == 1 and rep["spaces"]["inserted"] == 1 and rep["api_tokens"]["inserted"] == 1
    assert rep["memories"][sid]["imported"] == 2 and rep["memories"][sid]["links_imported"] == 1

    users = bc.get("/api/admin/users", headers=bh).json()["users"]
    assert {u["username"] for u in users} == {"admin", "alice"}
    assert bc.get(f"/api/spaces/{sid}/memories", headers=bh).json()["total"] == 2
    g = bc.get(f"/api/spaces/{sid}/graph", headers=bh).json()
    assert len(g["nodes"]) == 2 and g["links"][0]["relation"] == "supports"
    assert bc.get("/api/public/config").json()["register_enabled"] is True
    # the token created in the source database keeps working in the target
    principal = TokenAuthMiddleware(None, bdb)._principal(token)
    assert principal is not None and principal.spaces == {sid: "write"}
    # alice can log in with her exported password hash
    assert bc.post("/api/auth/login", json={"username": "alice", "password": "alice-pass-1"}).status_code == 200

    again = bc.post("/api/admin/import", json={"data": payload, "mode": "skip", "password": ADMIN_PW}, headers=bh).json()["report"]
    assert again["users"]["inserted"] == 0 and again["users"]["skipped"] >= 1 and again["spaces"]["inserted"] == 0
    over = bc.post("/api/admin/import", json={"data": payload, "mode": "overwrite", "password": ADMIN_PW}, headers=bh).json()["report"]
    assert over["spaces"]["updated"] >= 1 and over["users"]["updated"] >= 1
    # still exactly one superadmin
    assert len([u for u in bc.get("/api/admin/users", headers=bh).json()["users"] if u["role"] == "superadmin"]) == 1


def test_export_selection_and_space_import(env, tmp_path):
    _, c, h = env
    sid, _ = populate(c, h)
    slim = c.post("/api/admin/export", json={"password": ADMIN_PW, "include": ["memories"]}, headers=h).json()
    assert "users" not in slim["tables"] and "api_tokens" not in slim["tables"] and slim["include"] == ["memories"]
    # per-space export/import (owner only)
    data = c.get(f"/api/spaces/{sid}/export", headers=h).json()
    other = c.post("/api/spaces", json={"name": "Copy"}, headers=h).json()["space"]["id"]
    r = c.post(f"/api/spaces/{other}/import", json={"data": data, "mode": "skip"}, headers=h)
    assert r.status_code == 200
    assert c.get(f"/api/spaces/{other}/memories", headers=h).json()["total"] == 2
    assert c.post(f"/api/spaces/{other}/import", json={"data": data, "mode": "bad"}, headers=h).status_code == 400
