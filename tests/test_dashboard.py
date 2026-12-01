from __future__ import annotations

import asyncio

import pytest
from starlette.testclient import TestClient

from brainmemory_mcp.appdb import AppDB, migration_status
from brainmemory_mcp.auth import jwt_decode, jwt_encode
from brainmemory_mcp.dashboard import build_app
from brainmemory_mcp.server import TokenAuthMiddleware, create_server
from brainmemory_mcp.spaces import SpaceManager


@pytest.fixture()
def env(tmp_path):
    db = AppDB(tmp_path)
    admin_pw = db.ensure_admin_password()
    client = TestClient(build_app(db, SpaceManager(db)))
    return db, client, admin_pw


def login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def admin_session(client, pw):
    data = login(client, "admin", pw)
    assert data["must_change_password"] is True
    r = client.post(
        "/api/auth/change-password",
        json={"current_password": pw, "new_password": "NewPass123"},
        headers=auth(data["access_token"]),
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_migration_on_empty_db_and_seed(tmp_path):
    db = AppDB(tmp_path)
    assert db.migrated == [1, 2, 3]
    assert migration_status(tmp_path)["app.db"]["applied"] == [1, 2, 3]
    assert db.find_space("default") is not None
    assert db.superadmin()["username"] == "admin"


def test_root_redirects_and_healthz(env):
    _, client, _ = env
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/dashboard/"
    assert client.get("/healthz").json()["status"] == "ok"
    assert "<html" in client.get("/dashboard/").text.lower()


def test_login_jwt_forced_password_change_and_refresh(env):
    _, client, pw = env
    data = login(client, "admin", pw)
    h = auth(data["access_token"])
    assert client.get("/api/spaces", headers=h).status_code == 403  # must change first
    token = admin_session(client, pw)
    assert client.get("/api/spaces", headers=auth(token)).status_code == 200
    assert client.post("/api/auth/refresh").status_code == 200  # cookie rotation
    assert client.get("/api/auth/me").status_code == 401  # no bearer


def test_bad_login_and_jwt_tamper(env):
    db, client, _ = env
    r = client.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    forged = jwt_encode({"sub": "x"}, "other-secret", 60)
    assert jwt_decode(forged, db.system.jwt_secret()) is None
    assert client.get("/api/auth/me", headers=auth(forged)).status_code == 401


def test_register_disabled_by_default_then_enabled(env):
    _, client, pw = env
    body = {"username": "bob", "password": "Passw0rdX", "email": "b@x.io"}
    assert client.post("/api/auth/register", json=body).status_code == 403
    token = admin_session(client, pw)
    r = client.put(
        "/api/admin/site-settings", json={"register_enabled": True}, headers=auth(token)
    )
    assert r.status_code == 200
    assert client.post("/api/auth/register", json=body).status_code == 201
    assert client.post("/api/auth/register", json=body).status_code == 409


def test_2fa_disabled_by_default(env):
    _, client, pw = env
    token = admin_session(client, pw)
    assert client.get("/api/public/config").json()["twofa_enabled"] is False
    r = client.post("/api/2fa/enable", json={"email": "a@b.io"}, headers=auth(token))
    assert r.status_code == 403
    # cannot be switched on before a successful SMTP test
    r = client.put("/api/admin/site-settings", json={"twofa_enabled": True}, headers=auth(token))
    assert r.status_code == 400


def test_rbac_user_cannot_use_admin_endpoints_and_single_superadmin(env):
    _, client, pw = env
    admin = admin_session(client, pw)
    r = client.post(
        "/api/admin/users",
        json={"username": "alice", "password": "Passw0rdX"},
        headers=auth(admin),
    )
    assert r.status_code == 201
    uid = r.json()["user"]["id"]
    assert client.patch(f"/api/admin/users/{uid}", json={"role": "superadmin"}, headers=auth(admin)).status_code == 400
    alice = login(client, "alice", "Passw0rdX")
    assert alice["must_change_password"] is True
    client.post(
        "/api/auth/change-password",
        json={"current_password": "Passw0rdX", "new_password": "Passw0rdY"},
        headers=auth(alice["access_token"]),
    )
    ah = auth(login(client, "alice", "Passw0rdY")["access_token"])
    assert client.get("/api/admin/users", headers=ah).status_code == 403
    assert client.get("/api/admin/audit", headers=ah).status_code == 403


def test_space_isolation_membership_and_tokens(env, tmp_path):
    db, client, pw = env
    admin = auth(admin_session(client, pw))
    for name in ("alice", "bob"):
        client.post("/api/admin/users", json={"username": name, "password": "Passw0rdX"}, headers=admin)

    def user_headers(name):
        d = login(client, name, "Passw0rdX")
        r = client.post(
            "/api/auth/change-password",
            json={"current_password": "Passw0rdX", "new_password": "Passw0rdY"},
            headers=auth(d["access_token"]),
        )
        return auth(r.json()["access_token"])

    ah, bh = user_headers("alice"), user_headers("bob")
    sp = client.post("/api/spaces", json={"name": "Team"}, headers=ah).json()["space"]
    sid = sp["id"]
    assert client.post(f"/api/spaces/{sid}/memories", json={"content": "secret fact"}, headers=ah).status_code == 201
    # bob has no access (404, existence hidden)
    assert client.get(f"/api/spaces/{sid}/memories", headers=bh).status_code == 404
    # share with bob as member
    assert client.post(f"/api/spaces/{sid}/members", json={"username": "bob"}, headers=ah).status_code == 201
    assert len(client.get(f"/api/spaces/{sid}/memories", headers=bh).json()["memories"]) == 1
    # member can edit content but not the space settings
    assert client.post(f"/api/spaces/{sid}/memories", json={"content": "bob adds"}, headers=bh).status_code == 201
    assert client.patch(f"/api/spaces/{sid}", json={"name": "X"}, headers=bh).status_code == 403
    assert client.delete(f"/api/spaces/{sid}", headers=bh).status_code == 403
    assert client.post(f"/api/spaces/{sid}/members", json={"username": "admin"}, headers=bh).status_code == 403

    # API token: read-only on Team
    r = client.post(
        "/api/tokens",
        json={"name": "mcp", "spaces": [{"space_id": sid, "access": "read"}]},
        headers=ah,
    )
    plain = r.json()["token"]
    assert plain.startswith("bm_")
    assert plain not in str(db.query("SELECT * FROM api_tokens"))  # only the hash is stored

    mw = TokenAuthMiddleware(None, db)
    principal = mw._principal(plain)
    assert principal and principal.spaces == {sid: "read"}
    spaces = SpaceManager(db)
    assert len(spaces.resolve(principal, None, False).list_all()) == 2
    with pytest.raises(PermissionError):
        spaces.resolve(principal, None, True)  # write on read-only token
    with pytest.raises(PermissionError):
        spaces.resolve(principal, "default", False)  # other space
    # the default space is untouched by Team data
    assert spaces.store_for("default").list_all() == []

    # deleting a token no longer authenticates (DELETE is permanent since v0.18.0)
    tid = r.json()["info"]["id"]
    assert client.delete(f"/api/tokens/{tid}", headers=ah).status_code == 200
    assert mw._principal(plain) is None


def test_mcp_tools_have_space_argument_and_stdio_bypass(tmp_path):
    server = create_server(data_dir=str(tmp_path))
    tools = asyncio.run(server.list_tools())
    assert len(tools) == 15
    assert all("space" in t.inputSchema["properties"] for t in tools)
    # stdio (local superadmin): can write to a named space and default
    server.app_db.execute(
        "INSERT INTO spaces(id,name,owner_id,created_at) VALUES('s1','Work',?, 'now')",
        (server.app_db.superadmin()["id"],),
    )
    asyncio.run(server.call_tool("store_memories", {"items": [{"content": "in work"}], "space": "Work"}))
    asyncio.run(server.call_tool("store_memories", {"items": [{"content": "in default"}]}))
    assert [m.content for m in server.spaces.store_for("s1").list_all()] == ["in work"]
    assert [m.content for m in server.spaces.store_for("default").list_all()] == ["in default"]


def test_key_option_removed():
    from brainmemory_mcp.__main__ import main

    assert main(["--web", "--key", "x"]) == 2


def test_graph_filters_are_applied_by_the_backend(env):
    _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = client.post("/api/spaces", json={"name": "G"}, headers=h).json()["space"]["id"]

    def mem(text, cat, tags, imp):
        r = client.post(f"/api/spaces/{sid}/memories",
                        json={"content": text, "category": cat, "tags": tags, "importance": imp}, headers=h)
        return r.json()["memory"]["id"]

    a = mem("alpha jwt auth token", "arch", ["auth", "jwt"], 5)
    b = mem("beta docker compose deploy", "ops", ["docker"], 2)
    c = mem("gamma dashboard routes", "arch", ["ui"], 4)
    d = mem("delta lonely note", "misc", [], 1)
    for s, t, rel in [(a, c, "relates_to"), (c, b, "depends_on")]:
        client.post(f"/api/spaces/{sid}/links", json={"source_id": s, "target_id": t, "relation": rel}, headers=h)

    def g(**q):
        r = client.get(f"/api/spaces/{sid}/graph", params=q, headers=h)
        assert r.status_code == 200, r.text
        return r.json()

    full = g()
    assert full["stats"]["total_nodes"] == 4 and len(full["links"]) == 2
    assert full["facets"]["categories"] == {"arch": 2, "ops": 1, "misc": 1}
    assert {n["id"] for n in g(category="arch")["nodes"]} == {a, c}
    assert {n["id"] for n in g(tags="auth,jwt")["nodes"]} == {a}
    assert {n["id"] for n in g(min_importance=4)["nodes"]} == {a, c}
    assert {n["id"] for n in g(q="docker")["nodes"]} == {b}
    assert {n["id"] for n in g(q="docker", expand=1)["nodes"]} >= {b}
    only_dep = g(relation="depends_on")
    assert len(only_dep["links"]) == 1 and only_dep["links"][0]["relation"] == "depends_on"
    assert {n["id"] for n in g(hide_isolated=1)["nodes"]} == {a, b, c}
    foc = g(focus=a, depth=1)
    assert {n["id"] for n in foc["nodes"]} == {a, c}
    assert {n["id"] for n in g(focus=a, depth=2)["nodes"]} == {a, b, c}
    lim = g(limit=2)
    assert lim["stats"]["truncated"] is True and lim["stats"]["matched_nodes"] == 4
    assert {n["id"] for n in lim["nodes"]} == {a, c}  # top by importance
    assert all(l["source"] in {a, c} and l["target"] in {a, c} for l in lim["links"])
    assert client.get(f"/api/spaces/{sid}/graph", params={"focus": "nope"}, headers=h).status_code == 404
    assert client.get(f"/api/spaces/{sid}/graph", params={"limit": "x"}, headers=h).status_code == 400
    assert "graph3d.js" in client.get("/dashboard/").text
    assert client.get("/dashboard/graph3d.js").status_code == 200
