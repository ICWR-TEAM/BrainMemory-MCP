"""Acceptance tests for the v0.18.0 backend contract.

Every test below maps to a section of ``docs/dev/contract-v0.18.0.md``:

* migration 3 + the ``api_tokens`` reveal columns
* token create/reveal/regenerate/revoke/delete/cleanup and the config snippets
* per-(IP, username) login lockout and the common-password blocklist
* space content: field updates, link content previews, history rollback
* trash purge / empty
* ``limits.export_max_mb`` on the system-settings payload
"""

from __future__ import annotations

import secrets
import string
import time

import pytest
from starlette.testclient import TestClient

from brainmemory_mcp.appdb import AppDB
from brainmemory_mcp.auth import validate_password_strength
from brainmemory_mcp.dashboard import build_app
from brainmemory_mcp.server import TokenAuthMiddleware
from brainmemory_mcp.spaces import SpaceManager

NEW_PASSWORD = "NewPass123"


@pytest.fixture()
def env(tmp_path):
    """AppDB + one Starlette app, so several TestClients can share the limiter."""
    db = AppDB(tmp_path)
    admin_pw = db.ensure_admin_password()
    app = build_app(db, SpaceManager(db))
    client = TestClient(app, client=("10.0.0.1", 1000))
    return db, app, client, admin_pw


def client_from(app, ip: str) -> TestClient:
    """A TestClient that looks like it comes from ``ip`` (``request.client.host``)."""
    return TestClient(app, client=(ip, 1234))


def login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def admin_session(client, pw):
    """Log in as admin, clear the forced password change, return the bearer token."""
    data = login(client, "admin", pw).json()
    assert data["must_change_password"] is True
    r = client.post(
        "/api/auth/change-password",
        json={"current_password": pw, "new_password": NEW_PASSWORD},
        headers=auth(data["access_token"]),
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def make_space(client, h, name: str) -> str:
    r = client.post("/api/spaces", json={"name": name}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["space"]["id"]


def make_token(client, h, sid, name="mcp", access="read", **extra):
    r = client.post(
        "/api/tokens",
        json={"name": name, "spaces": [{"space_id": sid, "access": access}], **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ migration #


def test_migration_three_creates_the_reveal_columns(tmp_path):
    db = AppDB(tmp_path)
    assert db.migrated == [1, 2, 3]
    columns = {row["name"] for row in db.query("PRAGMA table_info(api_tokens)")}
    assert {"token_enc", "token_last4", "regenerated_at"} <= columns
    # fresh rows default to an empty ciphertext / last4 and a NULL timestamp
    assert db.query("SELECT * FROM api_tokens") == []


# --------------------------------------------------------------------- tokens #


def test_token_create_stores_ciphertext_and_reveal_returns_plaintext(env):
    db, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "Reveal")
    created = make_token(client, h, sid)
    plain = created["token"]
    tid = created["info"]["id"]

    assert plain.startswith("bm_")
    assert created["revealable"] is True

    row = db.one("SELECT * FROM api_tokens WHERE id=?", (tid,))
    assert row["token_enc"], "the encrypted copy must be stored"
    assert plain not in row["token_enc"], "the ciphertext must not contain the plaintext"
    assert row["token_last4"] == plain[-4:]
    assert row["regenerated_at"] is None
    assert plain not in str(row), "the plaintext must not leak into the row"

    # the list/detail views expose the new fields
    view = client.get(f"/api/tokens/{tid}", headers=h).json()["token"]
    assert view["revealable"] is True
    assert view["last4"] == plain[-4:]
    assert view["regenerated_at"] is None

    wrong = client.post(
        f"/api/tokens/{tid}/reveal", json={"password": "not-my-password"}, headers=h
    )
    assert wrong.status_code == 403, wrong.text

    good = client.post(f"/api/tokens/{tid}/reveal", json={"password": NEW_PASSWORD}, headers=h)
    assert good.status_code == 200, good.text
    assert good.json()["token"] == plain

    snippets = good.json()["snippets"]
    assert set(snippets) >= {"sse_url", "claude_desktop", "cursor"}
    blob = "\n".join(str(v) for v in snippets.values())
    assert plain in blob
    assert "/sse" in blob


def test_reveal_is_refused_when_the_setting_is_off(env):
    db, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "NoReveal")
    tid = make_token(client, h, sid)["info"]["id"]

    r = client.put(
        "/api/admin/system-settings",
        json={"settings": {"allow_token_reveal": "false"}},
        headers=h,
    )
    assert r.status_code == 200, r.text

    r = client.post(f"/api/tokens/{tid}/reveal", json={"password": NEW_PASSWORD}, headers=h)
    assert r.status_code == 400, r.text
    assert "disabled" in r.json()["error"].lower()

    # the view no longer advertises it as revealable
    assert client.get(f"/api/tokens/{tid}", headers=h).json()["token"]["revealable"] is False


def test_regenerate_rotates_the_secret_and_keeps_name_and_grants(env):
    db, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "Rotate")
    created = make_token(client, h, sid, name="rotate-me", access="write")
    old, tid = created["token"], created["info"]["id"]

    mw = TokenAuthMiddleware(None, db)
    assert mw._principal(old) is not None

    r = client.post(
        f"/api/tokens/{tid}/regenerate", json={"password": NEW_PASSWORD}, headers=h
    )
    assert r.status_code == 200, r.text
    body = r.json()
    new = body["token"]
    assert new.startswith("bm_") and new != old

    info = body["info"]
    assert info["name"] == "rotate-me"
    assert {(g["space_id"], g["access"]) for g in info["spaces"]} == {(sid, "write")}
    assert info["regenerated_at"]

    assert mw._principal(old) is None, "the old token must stop authenticating"
    principal = mw._principal(new)
    assert principal is not None
    assert principal.spaces == {sid: "write"}

    row = db.one("SELECT * FROM api_tokens WHERE id=?", (tid,))
    assert row["token_last4"] == new[-4:]
    assert row["revoked"] == 0


def test_revoke_delete_and_cleanup(env):
    db, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "Lifecycle")

    # revoke keeps the row but kills the token
    revoked = make_token(client, h, sid, name="to-revoke")
    r = client.post(f"/api/tokens/{revoked['info']['id']}/revoke", headers=h)
    assert r.status_code == 200, r.text
    row = db.one("SELECT * FROM api_tokens WHERE id=?", (revoked["info"]["id"],))
    assert row is not None and row["revoked"] == 1
    assert TokenAuthMiddleware(None, db)._principal(revoked["token"]) is None

    # DELETE is now a permanent delete
    doomed = make_token(client, h, sid, name="to-delete")
    r = client.delete(f"/api/tokens/{doomed['info']['id']}", headers=h)
    assert r.status_code == 200, r.text
    assert db.one("SELECT * FROM api_tokens WHERE id=?", (doomed["info"]["id"],)) is None
    assert db.query(
        "SELECT * FROM token_spaces WHERE token_id=?", (doomed["info"]["id"],)
    ) == []

    # cleanup removes revoked + expired and reports the count
    stale = make_token(client, h, sid, name="stale")
    db.execute(
        "UPDATE api_tokens SET expires_at=? WHERE id=?", (time.time() - 60, stale["info"]["id"])
    )
    alive = make_token(client, h, sid, name="alive")
    r = client.post("/api/tokens/cleanup", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 2
    assert db.one("SELECT * FROM api_tokens WHERE id=?", (revoked["info"]["id"],)) is None
    assert db.one("SELECT * FROM api_tokens WHERE id=?", (stale["info"]["id"],)) is None
    assert db.one("SELECT * FROM api_tokens WHERE id=?", (alive["info"]["id"],)) is not None


# ---------------------------------------------------------------- auth / login #


def test_login_lockout_is_per_ip_and_username(env):
    db, app, client, pw = env
    h = auth(admin_session(client, pw))
    for name in ("alice", "bob"):
        assert client.post(
            "/api/admin/users", json={"username": name, "password": "Passw0rdX"}, headers=h
        ).status_code == 201

    attacker = client_from(app, "1.2.3.4")
    for _ in range(5):
        assert login(attacker, "alice", "wrong-password").status_code == 401
    assert login(attacker, "alice", "wrong-password").status_code == 429

    # a different username from the same address is unaffected
    assert login(attacker, "bob", "wrong-password").status_code == 401

    # and the account is not globally locked: the right password from another
    # address still works, and a *correct* alice password works from elsewhere
    other = client_from(app, "5.6.7.8")
    assert login(other, "admin", NEW_PASSWORD).status_code == 200
    assert login(other, "alice", "Passw0rdX").status_code == 200


def test_lockout_never_locks_the_account_row(env):
    """The superadmin is never locked out globally, only that (IP, username)."""
    db, app, client, pw = env
    attacker = client_from(app, "9.9.9.9")
    for _ in range(5):
        assert login(attacker, "admin", "wrong-password").status_code == 401
    assert login(attacker, "admin", "wrong-password").status_code == 429
    # failed_logins is kept for display, but the account itself still works
    assert db.one("SELECT failed_logins FROM users WHERE username='admin'")["failed_logins"] >= 0
    assert login(client_from(app, "7.7.7.7"), "admin", pw).status_code == 200


def test_validate_password_strength_blocks_common_passwords():
    for bad in ("password1", "12345678"):
        assert validate_password_strength(bad) == "choose a less common password"
    assert validate_password_strength("short") == "password must be at least 8 characters"
    alphabet = string.ascii_letters + string.digits
    random_pw = "".join(secrets.choice(alphabet) for _ in range(8))
    assert validate_password_strength(random_pw) is None


# --------------------------------------------------------------- space content #


def test_memory_fields_links_preview_and_rollback(env):
    _, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "Content")

    r = client.post(
        f"/api/spaces/{sid}/memories",
        json={"content": "first draft", "category": "general", "tags": [], "importance": 3},
        headers=h,
    )
    assert r.status_code == 201, r.text
    mid = r.json()["memory"]["id"]

    r = client.patch(
        f"/api/spaces/{sid}/memories/{mid}",
        json={
            "content": "second draft",
            "category": "arch",
            "tags": ["auth", "jwt"],
            "importance": 5,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    got = client.get(f"/api/spaces/{sid}/memories/{mid}", headers=h).json()["memory"]
    assert got["content"] == "second draft"
    assert got["category"] == "arch"
    assert set(got["tags"]) == {"auth", "jwt"}
    assert got["importance"] == 5

    other = client.post(
        f"/api/spaces/{sid}/memories", json={"content": "linked note"}, headers=h
    ).json()["memory"]["id"]
    r = client.post(
        f"/api/spaces/{sid}/links",
        json={"source_id": mid, "target_id": other, "relation": "relates_to"},
        headers=h,
    )
    assert r.status_code == 201, r.text

    outgoing = client.get(f"/api/spaces/{sid}/memories/{mid}", headers=h).json()["links"]["outgoing"]
    assert len(outgoing) == 1
    assert outgoing[0]["content"] == "linked note"

    incoming = client.get(f"/api/spaces/{sid}/memories/{other}", headers=h).json()["links"]["incoming"]
    assert len(incoming) == 1
    assert incoming[0]["content"].startswith("second draft")

    history = client.get(f"/api/spaces/{sid}/memories/{mid}", headers=h).json()["history"]
    first = next(v for v in history if v["memory"]["content"] == "first draft")
    r = client.post(
        f"/api/spaces/{sid}/memories/{mid}/rollback",
        json={"version_id": first["version_id"]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["memory"]["content"] == "first draft"
    assert client.get(f"/api/spaces/{sid}/memories/{mid}", headers=h).json()["memory"][
        "content"
    ] == "first draft"

    r = client.post(
        f"/api/spaces/{sid}/memories/{mid}/rollback",
        json={"version_id": "does-not-exist"},
        headers=h,
    )
    assert r.status_code == 404


# ----------------------------------------------------------------------- trash #


def test_trash_purge_by_id_and_empty_everything(env):
    _, _, client, pw = env
    h = auth(admin_session(client, pw))
    sid = make_space(client, h, "Trash")

    ids = []
    for text in ("purge me", "keep me trashed"):
        r = client.post(f"/api/spaces/{sid}/memories", json={"content": text}, headers=h)
        ids.append(r.json()["memory"]["id"])
    purge_id, keep_id = ids

    for mid in ids:
        assert client.delete(f"/api/spaces/{sid}/memories/{mid}", headers=h).status_code == 200

    trash = client.get(f"/api/spaces/{sid}/trash", headers=h).json()
    assert {t["id"] for t in trash["trash"]} == set(ids)
    assert trash["total"] == 2

    r = client.post(f"/api/spaces/{sid}/trash/purge", json={"ids": [purge_id]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 1
    remaining = client.get(f"/api/spaces/{sid}/trash", headers=h).json()
    assert {t["id"] for t in remaining["trash"]} == {keep_id}

    r = client.delete(f"/api/spaces/{sid}/trash", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 1
    emptied = client.get(f"/api/spaces/{sid}/trash", headers=h).json()
    assert emptied["total"] == 0 and emptied["trash"] == []


# ------------------------------------------------------------- system settings #


def test_system_settings_expose_the_export_limit(env):
    _, _, client, pw = env
    h = auth(admin_session(client, pw))
    data = client.get("/api/admin/system-settings", headers=h).json()
    assert data["limits"]["export_max_mb"] == 100
    assert data["settings"]["export_max_mb"]["value"] == "100"
    assert data["settings"]["allow_token_reveal"]["value"] == "true"


# --------------------------------------------------------------------------- #
# Regression tests for the review findings on the v0.18.0 token feature.
# --------------------------------------------------------------------------- #
def test_reveal_and_regenerate_refuse_another_users_token(env, tmp_path):
    """A superadmin must not be able to read or replace someone else's secret."""
    db, app, client, pw = env
    ah = auth(admin_session(client, pw))
    sid = db.one("SELECT id FROM spaces WHERE id='default'")["id"]
    # A second account owns a token.
    client.post(
        "/api/admin/users",
        json={"username": "bob", "password": "bobpass12", "role": "user"},
        headers=ah,
    )
    bob = db.one("SELECT * FROM users WHERE username='bob'")
    bob_login = login(client, "bob", "bobpass12").json()
    # A freshly created account must change its password before it may use the
    # API, so do that first; otherwise token creation is refused with 403.
    r = client.post(
        "/api/auth/change-password",
        json={"current_password": "bobpass12", "new_password": "bobpass34"},
        headers=auth(bob_login["access_token"]),
    )
    assert r.status_code == 200, r.text
    bob_access = auth(r.json()["access_token"])
    # bob is not a member of "default", so he works in a space of his own.
    bob_sid = make_space(client, bob_access, "bob-space")
    r = client.post(
        "/api/tokens",
        json={"name": "bob-key", "spaces": [{"space_id": bob_sid, "access": "read"}]},
        headers=bob_access,
    )
    assert r.status_code == 201, r.text
    tid = r.json()["info"]["id"]

    assert client.post(f"/api/tokens/{tid}/reveal", json={"password": pw}, headers=ah).status_code == 404
    assert client.post(f"/api/tokens/{tid}/regenerate", json={"password": pw}, headers=ah).status_code == 404
    # The owner still can.
    assert client.post(f"/api/tokens/{tid}/reveal", json={"password": "bobpass34"}, headers=bob_access).status_code == 200


def test_regenerate_refuses_revoked_and_revives_expired(env):
    db, app, client, pw = env
    ah = auth(admin_session(client, pw))
    sid = db.one("SELECT id FROM spaces WHERE id='default'")["id"]
    tid = client.post(
        "/api/tokens",
        json={"name": "k", "expires_days": 0, "spaces": [{"space_id": sid, "access": "read"}]},
        headers=ah,
    ).json()["info"]["id"]

    # Expired: regenerating must hand back a key that actually works.
    db.execute("UPDATE api_tokens SET expires_at=? WHERE id=?", (time.time() - 60, tid))
    r = client.post(f"/api/tokens/{tid}/regenerate", json={"password": "NewPass123"}, headers=ah)
    assert r.status_code == 200, r.text
    fresh = r.json()["token"]
    assert TokenAuthMiddleware(None, db)._principal(fresh) is not None

    # Revoked: refuse instead of silently un-revoking.
    client.post(f"/api/tokens/{tid}/revoke", json={}, headers=ah)
    r = client.post(f"/api/tokens/{tid}/regenerate", json={"password": "NewPass123"}, headers=ah)
    assert r.status_code == 400


def test_disabling_reveal_purges_stored_ciphertext(env):
    db, app, client, pw = env
    ah = auth(admin_session(client, pw))
    sid = db.one("SELECT id FROM spaces WHERE id='default'")["id"]
    client.post(
        "/api/tokens",
        json={"name": "k", "spaces": [{"space_id": sid, "access": "read"}]},
        headers=ah,
    )
    assert db.one("SELECT token_enc FROM api_tokens")["token_enc"]

    r = client.put("/api/admin/system-settings", json={"settings": {"allow_token_reveal": "false"}}, headers=ah)
    assert r.status_code == 200, r.text
    # "Only the hash is kept" is now literally true.
    assert db.one("SELECT token_enc FROM api_tokens")["token_enc"] == ""


def test_json_responses_are_not_cacheable(env):
    _, _, client, pw = env
    ah = auth(admin_session(client, pw))
    assert client.get("/api/tokens", headers=ah).headers["cache-control"] == "no-store"


def test_login_threshold_follows_the_site_setting(env):
    """max_login_failures must drive the lockout, not a hardcoded constant."""
    db, app, client, pw = env
    ah = auth(admin_session(client, pw))
    client.put("/api/admin/site-settings", json={"settings": {"max_login_failures": "2"}}, headers=ah)
    for _ in range(2):
        assert client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code == 401
    r = client.post("/api/auth/login", json={"username": "ghost", "password": "x"})
    assert r.status_code == 429
