"""Dashboard backend: JWT login, optional email 2FA, users, spaces, tokens,
site/system settings and the static single-page UI (hash routing)."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import smtplib
import ssl
import time
from collections.abc import Awaitable, Callable
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from . import __version__
from .appdb import (
    DEFAULT_SPACE_ID,
    SITE_DEFAULTS,
    SITE_SECRETS,
    SYSTEM_DEFAULTS,
    AppDB,
    new_id,
    utcnow,
)
from .auth import (
    RateLimiter,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    jwt_decode,
    jwt_encode,
    new_api_token,
    new_backup_codes,
    new_otp,
    sha256,
    validate_password_strength,
    verify_password,
)
from . import portability
from .spaces import SpaceManager

STATIC_DIR = Path(__file__).parent / "dashboard_static"
COOKIE = "bm_refresh"
OTP_TTL = 600
SUPPORTED_ENGINES = {"sqlite", "postgresql", "mysql"}
# Login lockout is per (IP, username): N failures close the door for W seconds.
LOCK_FAILURES = 5
LOCK_WINDOW = 300
# Revealing / regenerating a token is a sensitive action: rate-limit it per token.
REVEAL_LIMIT = 10
REVEAL_WINDOW = 600
LOG_LEVELS = {"critical", "error", "warning", "info", "debug", "notset"}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _public_user(u: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": u["id"],
        "username": u["username"],
        "display_name": u["display_name"],
        "email": u["email"],
        "email_verified": bool(u["email_verified"]),
        "twofa_enabled": bool(u["twofa_enabled"]),
        "role": u["role"],
        "is_active": bool(u["is_active"]),
        "must_change_password": bool(u["must_change_password"]),
        "created_at": u["created_at"],
        "last_login": u["last_login"],
    }


class Dashboard:
    def __init__(self, db: AppDB, spaces: SpaceManager) -> None:
        self.db = db
        self.spaces = spaces
        self.limiter = RateLimiter()

    # ------------------------------------------------------------- helpers #
    @property
    def secret(self) -> str:
        return self.db.system.jwt_secret()

    def _check_origin(self, request: Request) -> None:
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
            raise ApiError("cross-origin request rejected", 403)

    def _user_from(self, request: Request) -> dict[str, Any]:
        auth = request.headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        claims = jwt_decode(token, self.secret, "access") if scheme.lower() == "bearer" else None
        if not claims:
            raise ApiError("not authenticated", 401)
        user = self.db.one("SELECT * FROM users WHERE id=?", (claims["sub"],))
        if not user or not user["is_active"]:
            raise ApiError("not authenticated", 401)
        return user

    def _send_mail(self, to: str, subject: str, body: str) -> None:
        host = self.db.site_get("smtp_host")
        if not host:
            raise ApiError("SMTP is not configured", 400)
        msg = EmailMessage()
        msg["From"] = f"{self.db.site_get('smtp_from_name')} <{self.db.site_get('smtp_from_address')}>"
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        port = self.db.site_int("smtp_port")
        security = self.db.site_get("smtp_security")
        try:
            if security == "ssl":
                client: smtplib.SMTP = smtplib.SMTP_SSL(
                    host, port, timeout=15, context=ssl.create_default_context()
                )
            else:
                client = smtplib.SMTP(host, port, timeout=15)
                if security == "starttls":
                    client.starttls(context=ssl.create_default_context())
            with client:
                if self.db.site_get("smtp_username"):
                    client.login(self.db.site_get("smtp_username"), self.db.site_get("smtp_password"))
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            raise ApiError(f"could not send email: {exc}", 502) from exc

    # ------------------------------------------------------- token issuing #
    def _issue(self, user: dict[str, Any], request: Request, family: str | None = None) -> Response:
        refresh = secrets.token_urlsafe(32)
        ttl = self.db.site_int("refresh_ttl")
        rid = new_id()
        self.db.execute(
            "INSERT INTO refresh_tokens(id,user_id,token_hash,family,expires_at,ip,user_agent,"
            "created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                rid, user["id"], sha256(refresh), family or new_id(), time.time() + ttl,
                _ip(request), request.headers.get("user-agent", "")[:200], utcnow(),
            ),
        )
        access_ttl = self.db.site_int("access_ttl")
        access = jwt_encode({"sub": user["id"], "role": user["role"]}, self.secret, access_ttl)
        self.db.execute("UPDATE users SET last_login=? WHERE id=?", (utcnow(), user["id"]))
        resp = JSONResponse(
            {
                "access_token": access,
                "expires_in": access_ttl,
                "user": _public_user(user),
                "must_change_password": bool(user["must_change_password"]),
            }
        )
        resp.set_cookie(
            COOKIE, refresh, max_age=ttl, httponly=True, samesite="strict",
            secure=request.url.scheme == "https", path="/api/auth",
        )
        return resp

    # ------------------------------------------------------------------ 2FA #
    def _create_code(self, user: dict[str, Any], purpose: str, email: str) -> None:
        now = time.time()
        recent = self.db.query(
            "SELECT created_at FROM twofa_codes WHERE user_id=? ORDER BY created_at DESC LIMIT 10",
            (user["id"],),
        )
        if recent and now - recent[0]["created_at"] < 60:
            raise ApiError("please wait 60 seconds before requesting another code", 429)
        if len([r for r in recent if now - r["created_at"] < 3600]) >= 8:
            raise ApiError("too many codes requested; try again later", 429)
        code = new_otp()
        self.db.execute(
            "UPDATE twofa_codes SET used_at=? WHERE user_id=? AND purpose=? AND used_at IS NULL",
            (utcnow(), user["id"], purpose),
        )
        self.db.execute(
            "INSERT INTO twofa_codes(id,user_id,code_hash,purpose,email,expires_at,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (new_id(), user["id"], sha256(f"{user['id']}:{code}"), purpose, email, now + OTP_TTL, now),
        )
        self._send_mail(
            email,
            f"{self.db.site_get('site_name')} verification code",
            f"Your verification code is {code}. It expires in {OTP_TTL // 60} minutes.\n"
            "If you did not request it, ignore this email.",
        )

    def _check_code(self, user: dict[str, Any], purpose: str, code: str) -> dict[str, Any]:
        """Validate an OTP; returns the code row. Raises ApiError otherwise."""
        row = self.db.one(
            "SELECT * FROM twofa_codes WHERE user_id=? AND purpose=? AND used_at IS NULL "
            "ORDER BY created_at DESC LIMIT 1",
            (user["id"], purpose),
        )
        if not row or row["expires_at"] < time.time():
            raise ApiError("invalid or expired code", 400)
        if row["attempts"] >= 5:
            self.db.execute("UPDATE twofa_codes SET used_at=? WHERE id=?", (utcnow(), row["id"]))
            raise ApiError("too many attempts; request a new code", 429)
        self.db.execute("UPDATE twofa_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
        import hmac

        if not hmac.compare_digest(row["code_hash"], sha256(f"{user['id']}:{code.strip()}")):
            raise ApiError("invalid or expired code", 400)
        self.db.execute("UPDATE twofa_codes SET used_at=? WHERE id=?", (utcnow(), row["id"]))
        return row

    def _use_backup_code(self, user: dict[str, Any], code: str) -> bool:
        hashes = [h for h in user["twofa_backup_codes"].split(",") if h]
        digest = sha256(code.strip().lower())
        if digest in hashes:
            hashes.remove(digest)
            self.db.execute(
                "UPDATE users SET twofa_backup_codes=? WHERE id=?", (",".join(hashes), user["id"])
            )
            return True
        return False

    # ---------------------------------------------------------- permissions #
    def _space_or_404(self, ref: str) -> dict[str, Any]:
        space = self.db.find_space(ref)
        if not space:
            raise ApiError("space not found", 404)
        return space

    def _role(self, space: dict[str, Any], user: dict[str, Any]) -> str:
        role = self.db.space_role(space["id"], user)
        if role is None:
            raise ApiError("space not found", 404)  # do not reveal existence
        return role

    def _owner(self, space: dict[str, Any], user: dict[str, Any]) -> None:
        if self._role(space, user) != "owner":
            raise ApiError("only the owner can do this", 403)


def _json(data: Any, status: int = 200) -> JSONResponse:
    resp = JSONResponse(data, status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


Handler = Callable[[Dashboard, Request, dict[str, Any] | None, dict[str, Any]], Awaitable[Response]]


def route(
    path: str, methods: list[str], *, auth: bool = True, admin: bool = False, allow_pending: bool = False
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Mark a Dashboard coroutine method as an API route."""

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn._route = (path, methods, auth, admin, allow_pending)  # type: ignore[attr-defined]
        return fn

    return deco

class LiveCORSMiddleware:
    """CORS driven by the ``cors_origins`` system setting, read on every request.

    Because the allowed list is looked up live, an admin can add or remove an
    origin in the dashboard and it applies to the very next request (no restart).
    A configured ``*`` allows any origin.
    """

    def __init__(self, app: Any, db: AppDB) -> None:
        self.app = app
        self.db = db

    def _allowed(self) -> set[str]:
        raw = self.db.system.get("cors_origins") or ""
        return {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        origin = (headers.get("origin") or "").rstrip("/")
        allowed = self._allowed()
        if not origin or not ("*" in allowed or origin in allowed):
            await self.app(scope, receive, send)
            return
        allow_origin = "*" if "*" in allowed else origin
        if scope.get("method") == "OPTIONS":  # preflight: answer without hitting the router
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [
                        (b"access-control-allow-origin", allow_origin.encode()),
                        (b"access-control-allow-methods", b"GET,POST,PUT,PATCH,DELETE,OPTIONS"),
                        (
                            b"access-control-allow-headers",
                            headers.get("access-control-request-headers", "authorization,content-type").encode(),
                        ),
                        (b"access-control-max-age", b"600"),
                        (b"vary", b"Origin"),
                        (b"content-length", b"0"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_cors(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (b"access-control-allow-origin", allow_origin.encode()),
                    (b"access-control-allow-credentials", b"true"),
                    (b"vary", b"Origin"),
                ]
            await send(message)

        await self.app(scope, receive, send_cors)


def build_app(db: AppDB, spaces: SpaceManager) -> Any:
    """The dashboard ASGI app (routes wrapped in the live CORS middleware)."""
    d = Dashboard(db, spaces)
    api = ApiRoutes(d)
    routes: list[Route] = []

    def wrap(fn: Callable[..., Any], auth: bool, admin: bool, pending: bool) -> Callable[..., Any]:
        @wraps(fn)
        async def endpoint(request: Request) -> Response:
            try:
                user = None
                if auth:
                    user = d._user_from(request)
                    if admin and user["role"] != "superadmin":
                        raise ApiError("forbidden", 403)
                    if user["must_change_password"] and not pending:
                        raise ApiError("password change required", 403)
                body: dict[str, Any] = {}
                if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                    raw = await request.body()
                    if raw:
                        try:
                            parsed = json.loads(raw)
                        except ValueError as exc:
                            raise ApiError("invalid JSON body") from exc
                        if not isinstance(parsed, dict):
                            raise ApiError("JSON body must be an object")
                        body = parsed
                return await fn(request, user, body)
            except ApiError as exc:
                return _json({"error": exc.message}, exc.status)
            except (ValueError, PermissionError) as exc:
                return _json({"error": str(exc)}, 400)

        return endpoint

    for name in dir(api):
        fn = getattr(api, name)
        meta = getattr(fn, "_route", None)
        if meta:
            path, methods, auth, admin, pending = meta
            routes.append(Route("/api" + path, wrap(fn, auth, admin, pending), methods=methods))

    async def root(request: Request) -> Response:
        return RedirectResponse("/dashboard/", status_code=302)

    async def healthz(request: Request) -> Response:
        return _json({"status": "ok", "version": __version__})

    async def static(request: Request) -> Response:
        rel = request.path_params.get("path") or "index.html"
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() not in target.parents or not target.is_file():
            target = STATIC_DIR / "index.html"
        resp = FileResponse(target)
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-src 'self'; frame-ancestors 'none'"
        )
        return resp

    routes += [
        Route("/", root),
        Route("/healthz", healthz),
        Route("/dashboard", lambda r: RedirectResponse("/dashboard/", status_code=302)),
        Route("/dashboard/", static),
        Route("/dashboard/{path:path}", static),
    ]
    return LiveCORSMiddleware(Starlette(routes=routes), db)


# =========================================================================== #
class ApiRoutes:
    """All JSON endpoints. Each ``@route`` method is ``(request, user, body)``."""

    def __init__(self, d: Dashboard) -> None:
        self.d = d
        self.db = d.db

    # ------------------------------------------------------------- helpers #
    @staticmethod
    def _paging(request: Request, default: int = 25, maximum: int = 200) -> tuple[int, int]:
        qp = request.query_params
        try:
            return (
                max(1, min(maximum, int(qp.get("limit", default)))),
                max(0, int(qp.get("offset", 0))),
            )
        except ValueError as exc:
            raise ApiError("limit and offset must be integers") from exc

    @staticmethod
    def _like(text: str) -> str:
        return "%" + text.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

    @staticmethod
    def _csv(request: Request, name: str) -> list[str]:
        return [x.strip() for x in request.query_params.get(name, "").split(",") if x.strip()]

    @staticmethod
    def _flag(request: Request, name: str) -> bool:
        return request.query_params.get(name, "").lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _int(request: Request, name: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(request.query_params.get(name, default))))
        except ValueError as exc:
            raise ApiError(f"{name} must be an integer") from exc

    def _confirm(self, user: dict[str, Any], body: dict[str, Any]) -> None:
        if not verify_password(str(body.get("password", "")), user["password_hash"]):
            raise ApiError("your password is incorrect", 403)

    # -------------------------------------------------------------- public #
    @route("/public/config", ["GET"], auth=False)
    async def public_config(self, request, user, body):
        return _json(
            {
                "site_name": self.db.site_get("site_name"),
                "default_theme": self.db.site_get("default_theme"),
                "register_enabled": self.db.site_bool("register_enabled"),
                "twofa_enabled": self.db.site_bool("twofa_enabled"),
                "version": __version__,
            }
        )

    # ---------------------------------------------------------------- auth #
    @route("/auth/login", ["POST"], auth=False)
    async def login(self, request, user, body):
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        ip = _ip(request)
        if not self.d.limiter.hit(f"login:{ip}", 30, 300):
            raise ApiError("too many login attempts", 429)
        # Lockout is scoped to this (IP, username) pair, never to the account
        # itself: a stranger cannot lock the superadmin out of the instance.
        lock_key = f"lock:{ip}:{username.lower()}"
        if not self.d.limiter.hit(lock_key, self.db.site_int("max_login_failures") or LOCK_FAILURES, LOCK_WINDOW):
            raise ApiError("too many failed attempts from this address; try again later", 429)
        u = self.db.one("SELECT * FROM users WHERE username=? COLLATE NOCASE", (username,))
        if not u or not u["is_active"] or not verify_password(password, u["password_hash"]):
            if u:
                # failed_logins is kept for display only (no account-wide lock).
                self.db.execute(
                    "UPDATE users SET failed_logins=failed_logins+1 WHERE id=?", (u["id"],)
                )
            self.db.audit(username, "login_failed", ip=ip)
            raise ApiError("invalid username or password", 401)
        self.d.limiter.reset(lock_key)
        self.db.execute("UPDATE users SET failed_logins=0, locked_until=0 WHERE id=?", (u["id"],))
        if u["twofa_enabled"] and self.db.site_bool("twofa_enabled"):
            await asyncio.to_thread(self.d._create_code, u, "login", u["email"])
            tmp = jwt_encode({"sub": u["id"]}, self.d.secret, 300, typ="2fa")
            return _json({"twofa_required": True, "twofa_token": tmp})
        self.db.audit(u["username"], "login", ip=ip)
        return self.d._issue(u, request)

    @route("/auth/2fa/verify", ["POST"], auth=False)
    async def twofa_verify(self, request, user, body):
        claims = jwt_decode(str(body.get("twofa_token", "")), self.d.secret, "2fa")
        if not claims:
            raise ApiError("2FA session expired; log in again", 401)
        if not self.d.limiter.hit(f"2fa:{claims['sub']}", 10, 600):
            raise ApiError("too many attempts", 429)
        u = self.db.one("SELECT * FROM users WHERE id=?", (claims["sub"],))
        if not u or not u["is_active"]:
            raise ApiError("not authenticated", 401)
        code = str(body.get("code", ""))
        if not self.d._use_backup_code(u, code):
            self.d._check_code(u, "login", code)
        self.db.audit(u["username"], "login_2fa", ip=_ip(request))
        return self.d._issue(u, request)

    @route("/auth/register", ["POST"], auth=False)
    async def register(self, request, user, body):
        if not self.db.site_bool("register_enabled"):
            raise ApiError("registration is disabled", 403)
        if not self.d.limiter.hit(f"reg:{_ip(request)}", 5, 3600):
            raise ApiError("too many registrations", 429)
        username = str(body.get("username", "")).strip()
        self._validate_username(username)
        password = str(body.get("password", ""))
        problem = validate_password_strength(password)
        if problem:
            raise ApiError(problem)
        self._ensure_username_free(username)
        uid = new_id()
        self.db.execute(
            "INSERT INTO users(id,username,password_hash,display_name,email,role,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, username, hash_password(password), str(body.get("display_name", "")),
             str(body.get("email", "")), "user", utcnow()),
        )
        self.db.audit(username, "register", ip=_ip(request))
        return _json({"status": "ok"}, 201)

    @route("/auth/refresh", ["POST"], auth=False)
    async def refresh(self, request, user, body):
        self.d._check_origin(request)
        token = request.cookies.get(COOKIE, "")
        row = self.db.one("SELECT * FROM refresh_tokens WHERE token_hash=?", (sha256(token),)) if token else None
        if not row:
            raise ApiError("not authenticated", 401)
        if row["revoked"]:  # reuse of a rotated token => revoke the whole family
            self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE family=?", (row["family"],))
            self.db.audit(row["user_id"], "refresh_reuse_detected", ip=_ip(request))
            raise ApiError("not authenticated", 401)
        u = self.db.one("SELECT * FROM users WHERE id=?", (row["user_id"],))
        if row["expires_at"] < time.time() or not u or not u["is_active"]:
            raise ApiError("not authenticated", 401)
        self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE id=?", (row["id"],))
        return self.d._issue(u, request, family=row["family"])

    @route("/auth/logout", ["POST"], auth=False)
    async def logout(self, request, user, body):
        self.d._check_origin(request)
        token = request.cookies.get(COOKIE, "")
        if token:
            self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE token_hash=?", (sha256(token),))
        resp = _json({"status": "ok"})
        resp.delete_cookie(COOKIE, path="/api/auth")
        return resp

    @route("/auth/logout-all", ["POST"], allow_pending=True)
    async def logout_all(self, request, user, body):
        self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE user_id=?", (user["id"],))
        return _json({"status": "ok"})

    @route("/auth/me", ["GET"], allow_pending=True)
    async def me(self, request, user, body):
        return _json({"user": _public_user(user)})

    @route("/auth/change-password", ["POST"], allow_pending=True)
    async def change_password(self, request, user, body):
        if not verify_password(str(body.get("current_password", "")), user["password_hash"]):
            raise ApiError("current password is incorrect", 400)
        new = str(body.get("new_password", ""))
        problem = validate_password_strength(new)
        if problem:
            raise ApiError(problem)
        self.db.execute(
            "UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
            (hash_password(new), user["id"]),
        )
        self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE user_id=?", (user["id"],))
        self.db.audit(user["username"], "change_password", ip=_ip(request))
        fresh = self.db.one("SELECT * FROM users WHERE id=?", (user["id"],))
        return self.d._issue(fresh, request)

    @route("/auth/sessions", ["GET"])
    async def sessions(self, request, user, body):
        limit, offset = self._paging(request, 10, 100)
        base = "FROM refresh_tokens WHERE user_id=? AND revoked=0 AND expires_at>?"
        args = [user["id"], time.time()]
        total = self.db.one(f"SELECT COUNT(*) AS c {base}", args)["c"]
        rows = self.db.query(
            f"SELECT id, ip, user_agent, created_at, expires_at {base} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return _json({"sessions": rows, "total": total, "limit": limit, "offset": offset})

    @route("/auth/sessions/{sid}", ["DELETE"])
    async def revoke_session(self, request, user, body):
        self.db.execute(
            "UPDATE refresh_tokens SET revoked=1 WHERE id=? AND user_id=?",
            (request.path_params["sid"], user["id"]),
        )
        return _json({"status": "ok"})

    # ------------------------------------------------------------- profile #
    def _validate_username(self, username: str) -> None:
        import re

        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            raise ApiError("username must be 3-32 chars: letters, digits, _ . -")

    def _ensure_username_free(self, username: str, own_id: str = "") -> None:
        row = self.db.one("SELECT id FROM users WHERE username=? COLLATE NOCASE", (username,))
        if row and row["id"] != own_id:
            raise ApiError("username already taken", 409)

    @route("/profile", ["PATCH"])
    async def update_profile(self, request, user, body):
        username = str(body.get("username", user["username"])).strip()
        if username != user["username"]:
            self._validate_username(username)
            self._ensure_username_free(username, user["id"])
        email = str(body.get("email", user["email"])).strip()
        if email != user["email"] and user["twofa_enabled"]:
            raise ApiError("disable 2FA before changing the email address")
        verified = user["email_verified"] if email == user["email"] else 0
        self.db.execute(
            "UPDATE users SET username=?, display_name=?, email=?, email_verified=? WHERE id=?",
            (username, str(body.get("display_name", user["display_name"])), email, verified, user["id"]),
        )
        self.db.audit(username, "update_profile", ip=_ip(request))
        return _json({"user": _public_user(self.db.one("SELECT * FROM users WHERE id=?", (user["id"],)))})

    @route("/2fa/enable", ["POST"])
    async def twofa_enable(self, request, user, body):
        if not self.db.site_bool("twofa_enabled"):
            raise ApiError("2FA is disabled on this site", 403)
        code = str(body.get("code", "")).strip()
        if not code:
            email = str(body.get("email", user["email"])).strip()
            if "@" not in email:
                raise ApiError("a valid email address is required")
            self.db.execute("UPDATE users SET email=? WHERE id=?", (email, user["id"]))
            await asyncio.to_thread(self.d._create_code, user, "enable", email)
            return _json({"code_sent": True})
        row = self.d._check_code(user, "enable", code)
        backups = new_backup_codes()
        self.db.execute(
            "UPDATE users SET twofa_enabled=1, email_verified=1, email=?, twofa_backup_codes=? WHERE id=?",
            (row["email"], ",".join(sha256(c) for c in backups), user["id"]),
        )
        self.db.audit(user["username"], "2fa_enabled", ip=_ip(request))
        return _json({"status": "enabled", "backup_codes": backups})

    @route("/2fa/disable", ["POST"])
    async def twofa_disable(self, request, user, body):
        if not user["twofa_enabled"]:
            raise ApiError("2FA is not enabled")
        if not verify_password(str(body.get("password", "")), user["password_hash"]):
            raise ApiError("password is incorrect")
        code = str(body.get("code", "")).strip()
        if not code:
            await asyncio.to_thread(self.d._create_code, user, "disable", user["email"])
            return _json({"code_sent": True})
        if not self.d._use_backup_code(user, code):
            self.d._check_code(user, "disable", code)
        self.db.execute(
            "UPDATE users SET twofa_enabled=0, twofa_backup_codes='' WHERE id=?", (user["id"],)
        )
        self.db.audit(user["username"], "2fa_disabled", ip=_ip(request))
        return _json({"status": "disabled"})

    # ------------------------------------------------------------ overview #
    @route("/overview", ["GET"])
    async def overview(self, request, user, body):
        spaces = self._visible_spaces(user)
        memories = 0
        for s in spaces:
            memories += s["memories"]
        tokens = self.db.one(
            "SELECT COUNT(*) c FROM api_tokens WHERE owner_id=? AND revoked=0", (user["id"],)
        )["c"]
        data: dict[str, Any] = {"spaces": len(spaces), "memories": memories, "tokens": tokens}
        if user["role"] == "superadmin":
            data["users"] = self.db.one("SELECT COUNT(*) c FROM users")["c"]
            data["recent_activity"] = self.db.query(
                "SELECT at, actor, action, target FROM audit_log ORDER BY id DESC LIMIT 8"
            )
        return _json(data)

    # -------------------------------------------------------------- spaces #
    def _count(self, space_id: str) -> int:
        stats = self.d.spaces.store_for(space_id).stats()
        return int(stats.get("total_memories", stats.get("total", 0)) or 0)

    def _visible_spaces(self, user: dict[str, Any]) -> list[dict[str, Any]]:
        if user["role"] == "superadmin":
            rows = self.db.query("SELECT * FROM spaces ORDER BY created_at")
        else:
            rows = self.db.query(
                "SELECT s.* FROM spaces s JOIN space_members m ON m.space_id=s.id "
                "WHERE m.user_id=? ORDER BY s.created_at",
                (user["id"],),
            )
        out = []
        for s in rows:
            owner = self.db.one("SELECT username FROM users WHERE id=?", (s["owner_id"],))
            out.append(
                {
                    **s,
                    "owner": owner["username"] if owner else "",
                    "role": self.db.space_role(s["id"], user),
                    "members": self.db.one(
                        "SELECT COUNT(*) c FROM space_members WHERE space_id=?", (s["id"],)
                    )["c"],
                    "memories": self._count(s["id"]),
                }
            )
        return out

    @route("/spaces", ["GET"])
    async def list_spaces(self, request, user, body):
        """Paginated + filtered list. ``q``, ``scope`` (all|owned|shared), ``sort`` (name|created), ``order``."""
        qp = request.query_params
        limit, offset = self._paging(request, 25)
        params: list[Any] = []
        if user["role"] == "superadmin":
            frm = "spaces s"
        else:
            frm = "spaces s JOIN space_members m ON m.space_id=s.id AND m.user_id=?"
            params.append(user["id"])
        where: list[str] = []
        q = qp.get("q", "").strip()
        if q:
            where.append("(LOWER(s.name) LIKE ? ESCAPE '!' OR LOWER(s.description) LIKE ? ESCAPE '!')")
            params += [self._like(q), self._like(q)]
        scope = qp.get("scope", "all")
        if scope == "owned":
            where.append("s.owner_id=?")
            params.append(user["id"])
        elif scope == "shared":
            where.append("s.owner_id<>?")
            params.append(user["id"])
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        sort = {"name": "LOWER(s.name)", "created": "s.created_at"}.get(qp.get("sort", "name"), "LOWER(s.name)")
        order = "DESC" if qp.get("order") == "desc" else "ASC"
        total = self.db.one(f"SELECT COUNT(*) AS c FROM {frm}{clause}", params)["c"]
        rows = self.db.query(
            f"SELECT s.* FROM {frm}{clause} ORDER BY {sort} {order}, s.id LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        items = [self._space_item(s, user) for s in rows]
        return _json({"spaces": items, "total": total, "limit": limit, "offset": offset})

    def _space_item(self, s: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        owner = self.db.one("SELECT username FROM users WHERE id=?", (s["owner_id"],))
        return {
            **s,
            "owner": owner["username"] if owner else "",
            "role": self.db.space_role(s["id"], user),
            "members": self.db.one("SELECT COUNT(*) AS c FROM space_members WHERE space_id=?", (s["id"],))["c"],
            "memories": self._count(s["id"]),
        }

    @route("/spaces", ["POST"])
    async def create_space(self, request, user, body):
        name = str(body.get("name", "")).strip()
        if not name or len(name) > 64:
            raise ApiError("name is required (max 64 chars)")
        if self.db.one("SELECT id FROM spaces WHERE name=? COLLATE NOCASE", (name,)):
            raise ApiError("a memory with that name already exists", 409)
        sid = new_id()
        self.db.execute(
            "INSERT INTO spaces(id,name,description,owner_id,created_at) VALUES(?,?,?,?,?)",
            (sid, name, str(body.get("description", "")), user["id"], utcnow()),
        )
        self.db.execute("INSERT INTO space_members VALUES(?,?,?)", (sid, user["id"], "owner"))
        self.d.spaces.store_for(sid)
        self.db.audit(user["username"], "space_create", name, _ip(request))
        return _json({"space": self.db.one("SELECT * FROM spaces WHERE id=?", (sid,))}, 201)

    @route("/spaces/{sid}", ["GET"])
    async def get_space(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        role = self.d._role(space, user)
        return _json({"space": {**space, "role": role, "memories": self._count(space["id"])}})

    @route("/spaces/{sid}/members", ["GET"])
    async def list_members(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._role(space, user)
        limit, offset = self._paging(request, 25)
        params: list[Any] = [space["id"]]
        clause = ""
        q = request.query_params.get("q", "").strip()
        if q:
            clause = " AND (LOWER(u.username) LIKE ? ESCAPE '!' OR LOWER(u.display_name) LIKE ? ESCAPE '!')"
            params += [self._like(q), self._like(q)]
        role = request.query_params.get("role", "")
        if role in {"owner", "member"}:
            clause += " AND m.role=?"
            params.append(role)
        frm = "space_members m JOIN users u ON u.id=m.user_id WHERE m.space_id=?" + clause
        total = self.db.one(f"SELECT COUNT(*) AS c FROM {frm}", params)["c"]
        rows = self.db.query(
            f"SELECT u.id, u.username, u.display_name, m.role FROM {frm} "
            "ORDER BY CASE WHEN m.role='owner' THEN 0 ELSE 1 END, LOWER(u.username) LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return _json({"members": rows, "total": total, "limit": limit, "offset": offset})

    @route("/spaces/{sid}/import", ["POST"])
    async def import_space(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._owner(space, user)
        mode = body.get("mode", "skip")
        if mode not in {"skip", "overwrite"}:
            raise ApiError("mode must be skip or overwrite")
        data = body.get("data")
        if not isinstance(data, dict):
            raise ApiError("data must be an export object")
        result = self.d.spaces.store_for(space["id"]).import_data(data, on_conflict=mode)
        self.db.audit(user["username"], "space_import", space["name"], _ip(request))
        return _json({"result": result})

    @route("/spaces/{sid}", ["PATCH"])
    async def update_space(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._owner(space, user)
        name = str(body.get("name", space["name"])).strip()
        if not name:
            raise ApiError("name is required")
        clash = self.db.one("SELECT id FROM spaces WHERE name=? COLLATE NOCASE", (name,))
        if clash and clash["id"] != space["id"]:
            raise ApiError("a memory with that name already exists", 409)
        if space["id"] == DEFAULT_SPACE_ID and name.lower() != "default":
            raise ApiError("the default memory cannot be renamed")
        self.db.execute(
            "UPDATE spaces SET name=?, description=? WHERE id=?",
            (name, str(body.get("description", space["description"])), space["id"]),
        )
        self.db.audit(user["username"], "space_update", name, _ip(request))
        return _json({"status": "ok"})

    @route("/spaces/{sid}", ["DELETE"])
    async def delete_space(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._owner(space, user)
        if space["id"] == DEFAULT_SPACE_ID:
            raise ApiError("the default memory cannot be deleted")
        self.db.execute("DELETE FROM spaces WHERE id=?", (space["id"],))
        self.d.spaces.drop(space["id"])
        self.db.audit(user["username"], "space_delete", space["name"], _ip(request))
        return _json({"status": "ok"})

    @route("/spaces/{sid}/members", ["POST"])
    async def add_member(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._owner(space, user)
        target = self.db.one("SELECT * FROM users WHERE username=? COLLATE NOCASE", (str(body.get("username", "")).strip(),))
        if not target or not target["is_active"]:
            raise ApiError("user not found", 404)
        self.db.execute(
            "INSERT OR IGNORE INTO space_members VALUES(?,?,?)", (space["id"], target["id"], "member")
        )
        self.db.audit(user["username"], "member_add", f"{space['name']}:{target['username']}", _ip(request))
        return _json({"status": "ok"}, 201)

    @route("/spaces/{sid}/members/{uid}", ["DELETE"])
    async def remove_member(self, request, user, body):
        space = self.d._space_or_404(request.path_params["sid"])
        uid = request.path_params["uid"]
        if uid != user["id"]:
            self.d._owner(space, user)
        else:
            self.d._role(space, user)
        member = self.db.one("SELECT role FROM space_members WHERE space_id=? AND user_id=?", (space["id"], uid))
        if member and member["role"] == "owner":
            raise ApiError("the owner cannot be removed")
        self.db.execute("DELETE FROM space_members WHERE space_id=? AND user_id=?", (space["id"], uid))
        return _json({"status": "ok"})

    # ----------------------------------------------- memory content (spaces) #
    def _store(self, request: Request, user: dict[str, Any]):
        space = self.d._space_or_404(request.path_params["sid"])
        self.d._role(space, user)  # any member (or superadmin) may edit content
        return self.d.spaces.store_for(space["id"])

    @route("/spaces/{sid}/memories", ["GET"])
    async def list_memories(self, request, user, body):
        """Paginated + filtered browse. Query: ``q`` (+``expand``), ``category`` (csv, any), ``tags`` (csv, all),
        ``min_importance``, ``sort`` (relevance|updated|created|importance|content|category), ``order``,
        ``limit``, ``offset``, ``facets=1`` (adds category/tag counts)."""
        store = self._store(request, user)
        qp = request.query_params
        limit, offset = self._paging(request, 25)
        cats, tags = self._csv(request, "category"), self._csv(request, "tags")
        min_imp = self._int(request, "min_importance", 1, 1, 5)
        q = qp.get("q", "").strip()
        order = "asc" if qp.get("order") == "asc" else "desc"
        sort = qp.get("sort") or ("relevance" if q else "updated")
        capped = False
        if q:
            hits = store.search(q, tags=tags or None, min_importance=min_imp if min_imp > 1 else None,
                                limit=500, expand=self._flag(request, "expand"))
            capped = len(hits) >= 500
            items = [m for m in hits if not cats or m.category in cats]
            keys = {"updated": lambda m: m.updated_at, "created": lambda m: m.created_at,
                    "importance": lambda m: m.importance, "content": lambda m: m.content.lower(),
                    "category": lambda m: m.category.lower()}
            if sort in keys:
                items.sort(key=keys[sort], reverse=(order == "desc"))
            total = len(items)
            page = items[offset: offset + limit]
        else:
            page, total = store.query_memories(
                categories=cats, tags=tags, min_importance=min_imp if min_imp > 1 else None,
                sort=sort if sort != "relevance" else "updated", order=order, limit=limit, offset=offset,
            )
        out: dict[str, Any] = {"memories": [m.to_dict() for m in page], "total": total,
                               "limit": limit, "offset": offset, "capped": capped}
        if self._flag(request, "facets"):
            out["facets"] = store.facets()
        return _json(out)

    @route("/spaces/{sid}/memories", ["POST"])
    async def create_memory(self, request, user, body):
        store = self._store(request, user)
        mem = store.store(
            str(body.get("content", "")),
            category=body.get("category", "general"),
            tags=body.get("tags") or [],
            importance=body.get("importance", 3),
        )
        return _json({"memory": mem.to_dict()}, 201)

    @route("/spaces/{sid}/memories/{mid}", ["GET"])
    async def get_memory(self, request, user, body):
        store = self._store(request, user)
        mid = request.path_params["mid"]
        mem = store.get(mid)
        if not mem:
            raise ApiError("memory not found", 404)
        links = store.links_of(mid)

        def with_content(link: Any, other_id: str) -> dict[str, Any]:
            item = link.to_dict()
            other = store.get(other_id)
            item["content"] = (other.content[:120] if other else "(deleted)")
            return item

        return _json(
            {
                "memory": mem.to_dict(),
                "details": [x.to_dict() for x in store.list_details(mid)],
                "links": {
                    "outgoing": [with_content(x, x.target_id) for x in links["outgoing"]],
                    "incoming": [with_content(x, x.source_id) for x in links["incoming"]],
                },
                "history": store.history_of(mid, limit=10),
            }
        )

    @route("/spaces/{sid}/memories/{mid}/rollback", ["POST"])
    async def rollback_memory(self, request, user, body):
        mem = self._store(request, user).rollback(
            request.path_params["mid"], str(body.get("version_id", ""))
        )
        if not mem:
            raise ApiError("memory or version not found", 404)
        return _json({"memory": mem.to_dict()})

    @route("/spaces/{sid}/memories/{mid}", ["PATCH"])
    async def update_memory(self, request, user, body):
        store = self._store(request, user)
        mem = store.update(
            request.path_params["mid"],
            content=body.get("content"),
            category=body.get("category"),
            tags=body.get("tags"),
            importance=body.get("importance"),
        )
        if not mem:
            raise ApiError("memory not found", 404)
        return _json({"memory": mem.to_dict()})

    @route("/spaces/{sid}/memories/{mid}", ["DELETE"])
    async def forget_memory(self, request, user, body):
        if not self._store(request, user).forget(request.path_params["mid"]):
            raise ApiError("memory not found", 404)
        return _json({"status": "ok"})

    @route("/spaces/{sid}/memories/{mid}/details", ["POST"])
    async def add_detail(self, request, user, body):
        det = self._store(request, user).add_detail(request.path_params["mid"], str(body.get("content", "")))
        if not det:
            raise ApiError("memory not found", 404)
        return _json({"detail": det.to_dict()}, 201)

    @route("/spaces/{sid}/details/{did}", ["PATCH"])
    async def update_detail(self, request, user, body):
        det = self._store(request, user).update_detail(request.path_params["did"], str(body.get("content", "")))
        if not det:
            raise ApiError("detail not found", 404)
        return _json({"detail": det.to_dict()})

    @route("/spaces/{sid}/details/{did}", ["DELETE"])
    async def delete_detail(self, request, user, body):
        if not self._store(request, user).delete_detail(request.path_params["did"]):
            raise ApiError("detail not found", 404)
        return _json({"status": "ok"})

    @route("/spaces/{sid}/links", ["POST"])
    async def add_link(self, request, user, body):
        link = self._store(request, user).link(
            str(body.get("source_id", "")), str(body.get("target_id", "")),
            relation=str(body.get("relation") or "related_to"), weight=float(body.get("weight", 1.0)),
        )
        if not link:
            raise ApiError("memory not found", 404)
        return _json({"link": link.to_dict()}, 201)

    @route("/spaces/{sid}/links", ["DELETE"])
    async def remove_link(self, request, user, body):
        n = self._store(request, user).unlink(
            str(body.get("source_id", "")), str(body.get("target_id", "")), relation=body.get("relation")
        )
        return _json({"removed": n})

    @route("/spaces/{sid}/trash", ["GET"])
    async def trash(self, request, user, body):
        limit, offset = self._paging(request, 25)
        rows, total = self._store(request, user).trash_page(
            text=request.query_params.get("q", "").strip() or None, limit=limit, offset=offset
        )
        return _json({"trash": rows, "total": total, "limit": limit, "offset": offset})

    @route("/spaces/{sid}/trash/{mid}/restore", ["POST"])
    async def restore(self, request, user, body):
        if not self._store(request, user).restore(request.path_params["mid"]):
            raise ApiError("not in trash", 404)
        return _json({"status": "ok"})

    @route("/spaces/{sid}/trash", ["DELETE"])
    async def empty_trash(self, request, user, body):
        """Permanently delete every trashed memory in this space."""
        deleted = self._store(request, user).purge_trash()
        return _json({"deleted": deleted})

    @route("/spaces/{sid}/trash/purge", ["POST"])
    async def purge_trash(self, request, user, body):
        """Purge selected trash ids, or everything older than ``older_than_days``."""
        ids = body.get("ids")
        if ids is not None and not isinstance(ids, list):
            raise ApiError("ids must be a list of memory ids")
        older = body.get("older_than_days")
        if older is not None:
            try:
                older = float(older)
            except (TypeError, ValueError) as exc:
                raise ApiError("older_than_days must be a number") from exc
            if older < 0:
                raise ApiError("older_than_days must not be negative")
        if not ids and older is None:
            raise ApiError("provide ids or older_than_days")
        deleted = self._store(request, user).purge_trash(
            memory_ids=[str(i) for i in (ids or [])], older_than_days=older
        )
        return _json({"deleted": deleted})

    @route("/spaces/{sid}/graph", ["GET"])
    async def graph(self, request, user, body):
        """Graph for the 3D viewer. All filtering happens here, server-side.

        Query: ``q`` (full-text; ``expand=1`` adds graph neighbours of hits),
        ``category`` (comma list, any), ``tags`` (comma list, all), ``min_importance``,
        ``relation`` (comma list), ``focus`` (memory id) + ``depth`` (1-4 hops),
        ``hide_isolated``, ``limit`` (top nodes by importance/degree, max 2000),
        ``label_length``. The response also carries unfiltered ``facets`` for building the UI.
        """
        store = self._store(request, user)
        qp = request.query_params

        def num(name: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(qp.get(name, default))))
            except ValueError as exc:
                raise ApiError(f"{name} must be an integer") from exc

        def csv(name: str) -> list[str]:
            return [x.strip() for x in qp.get(name, "").split(",") if x.strip()]

        def flag(name: str) -> bool:
            return qp.get(name, "").lower() in {"1", "true", "yes", "on"}

        cats, tags, rels = csv("category"), csv("tags"), set(csv("relation"))
        min_imp = num("min_importance", 1, 1, 5)
        limit = num("limit", 500, 1, 2000)
        depth = num("depth", 1, 1, 4)
        full = store.export_graph(label_length=num("label_length", 60, 10, 400))
        all_nodes, all_links = full["nodes"], full["links"]

        facets: dict[str, Any] = {"categories": {}, "tags": {}, "relations": {}}
        for n in all_nodes:
            facets["categories"][n["category"]] = facets["categories"].get(n["category"], 0) + 1
            for t in n["tags"]:
                facets["tags"][t] = facets["tags"].get(t, 0) + 1
        for l in all_links:
            facets["relations"][l["relation"]] = facets["relations"].get(l["relation"], 0) + 1
        facets["tags"] = dict(sorted(facets["tags"].items(), key=lambda kv: -kv[1])[:60])

        keep = {
            n["id"]
            for n in all_nodes
            if (not cats or n["category"] in cats)
            and all(t in n["tags"] for t in tags)
            and n["importance"] >= min_imp
        }
        q = qp.get("q", "").strip()
        if q:
            hits = store.search(q, limit=300, expand=flag("expand"))
            keep &= {m.id for m in hits}
        links = [
            l for l in all_links if (not rels or l["relation"] in rels)
        ]
        focus = qp.get("focus", "").strip()
        if focus:
            known = {n["id"] for n in all_nodes}
            if focus not in known:
                raise ApiError("focus memory not found", 404)
            adj: dict[str, set[str]] = {}
            for l in links:
                adj.setdefault(l["source"], set()).add(l["target"])
                adj.setdefault(l["target"], set()).add(l["source"])
            region, frontier = {focus}, {focus}
            for _ in range(depth):
                frontier = {m for f in frontier for m in adj.get(f, ())} - region
                region |= frontier
            keep &= region
            keep.add(focus)
        links = [l for l in links if l["source"] in keep and l["target"] in keep]
        degree: dict[str, int] = {}
        for l in links:
            degree[l["source"]] = degree.get(l["source"], 0) + 1
            degree[l["target"]] = degree.get(l["target"], 0) + 1
        nodes = [dict(n, degree=degree.get(n["id"], 0)) for n in all_nodes if n["id"] in keep]
        if flag("hide_isolated"):
            nodes = [n for n in nodes if n["degree"] > 0 or n["id"] == focus]
        matched = len(nodes)
        if len(nodes) > limit:
            nodes.sort(key=lambda n: (n["id"] != focus, -n["importance"], -n["degree"]))
            nodes = nodes[:limit]
        shown = {n["id"] for n in nodes}
        links = [l for l in links if l["source"] in shown and l["target"] in shown]
        return _json(
            {
                "nodes": nodes,
                "links": links,
                "facets": facets,
                "stats": {
                    "total_nodes": len(all_nodes),
                    "total_links": len(all_links),
                    "matched_nodes": matched,
                    "shown_nodes": len(nodes),
                    "shown_links": len(links),
                    "truncated": matched > len(nodes),
                },
            }
        )

    @route("/spaces/{sid}/graph-html", ["GET"])
    async def graph_html(self, request, user, body):
        template = (Path(__file__).parent / "templates" / "memory_graph.html").read_text(encoding="utf-8")
        data = json.dumps(self._store(request, user).export_graph(), ensure_ascii=False)
        return Response(template.replace("/*__GRAPH_DATA__*/", data), media_type="text/html")

    @route("/spaces/{sid}/stats", ["GET"])
    async def stats(self, request, user, body):
        return _json(self._store(request, user).stats())

    @route("/spaces/{sid}/export", ["GET"])
    async def export(self, request, user, body):
        return _json(self._store(request, user).export_data())

    # -------------------------------------------------------------- tokens #
    @staticmethod
    def _base_url(request: Request) -> str:
        """Public base URL (scheme + host) of this request, for client snippets."""
        return f"{request.url.scheme}://{request.headers.get('host') or request.url.netloc}"

    def _snippets(self, request: Request, plain: str) -> dict[str, str]:
        """Copy-paste client configs that already carry the plaintext token."""
        sse_url = self._base_url(request) + "/sse"
        server = {"url": sse_url, "headers": {"Authorization": f"Bearer {plain}"}}
        claude = {"mcpServers": {"brainmemory": server}}
        cursor = {"mcpServers": {"brainmemory": server}}
        return {
            "sse_url": sse_url,
            "claude_desktop": json.dumps(claude, indent=2),
            "cursor": json.dumps(cursor, indent=2),
        }

    def _reveal_enabled(self) -> bool:
        return self.db.system.get("allow_token_reveal").strip().lower() in {"1", "true", "yes", "on"}

    def _token_view(self, t: dict[str, Any]) -> dict[str, Any]:
        grants = self.db.query(
            "SELECT s.id space_id, s.name, ts.access FROM token_spaces ts "
            "JOIN spaces s ON s.id=ts.space_id WHERE ts.token_id=?",
            (t["id"],),
        )
        enc = t["token_enc"] or ""  # old rows (pre v0.18.0) have no ciphertext
        return {
            "id": t["id"], "name": t["name"], "prefix": t["prefix"], "created_at": t["created_at"],
            "expires_at": t["expires_at"], "last_used": t["last_used"], "revoked": bool(t["revoked"]),
            "spaces": grants,
            "revealable": bool(enc) and self._reveal_enabled(),
            "last4": t["token_last4"] or "",
            "regenerated_at": t["regenerated_at"],
        }

    def _grants(self, user: dict[str, Any], raw: Any) -> list[tuple[str, str]]:
        if not isinstance(raw, list) or not raw:
            raise ApiError("select at least one memory")
        out = []
        for g in raw:
            space = self.d._space_or_404(str((g or {}).get("space_id", "")))
            self.d._role(space, user)
            access = (g or {}).get("access", "read")
            if access not in {"read", "write"}:
                raise ApiError("access must be read or write")
            out.append((space["id"], access))
        return out

    @route("/tokens", ["GET"])
    async def list_tokens(self, request, user, body):
        """Query: ``q`` (name/prefix), ``status`` (all|active|revoked|expired), ``sort``
        (created|name|last_used|expires), ``order``, ``limit``, ``offset``."""
        qp = request.query_params
        limit, offset = self._paging(request, 25)
        now = time.time()
        where, params = ["owner_id=?"], [user["id"]]
        q = qp.get("q", "").strip()
        if q:
            where.append("(LOWER(name) LIKE ? ESCAPE '!' OR LOWER(prefix) LIKE ? ESCAPE '!')")
            params += [self._like(q), self._like(q)]
        status = qp.get("status", "all")
        if status == "active":
            where.append("revoked=0 AND (expires_at IS NULL OR expires_at>?)")
            params.append(now)
        elif status == "revoked":
            where.append("revoked=1")
        elif status == "expired":
            where.append("revoked=0 AND expires_at IS NOT NULL AND expires_at<=?")
            params.append(now)
        col = {"created": "created_at", "name": "LOWER(name)", "last_used": "last_used", "expires": "expires_at"}.get(
            qp.get("sort", "created"), "created_at")
        order = "ASC" if qp.get("order") == "asc" else "DESC"
        clause = " WHERE " + " AND ".join(where)
        total = self.db.one(f"SELECT COUNT(*) AS c FROM api_tokens{clause}", params)["c"]
        rows = self.db.query(
            f"SELECT * FROM api_tokens{clause} ORDER BY CASE WHEN {col} IS NULL THEN 1 ELSE 0 END, {col} {order}, id "
            "LIMIT ? OFFSET ?", [*params, limit, offset])
        return _json({"tokens": [self._token_view(t) for t in rows], "total": total, "limit": limit, "offset": offset})

    @route("/tokens", ["POST"])
    async def create_token(self, request, user, body):
        name = str(body.get("name", "")).strip()
        if not name:
            raise ApiError("name is required")
        grants = self._grants(user, body.get("spaces"))
        days = body.get("expires_days", self.db.system.get("token_default_days"))
        days = int(days or 0)
        plain, digest, prefix = new_api_token()
        tid = new_id()
        self.db.execute(
            "INSERT INTO api_tokens(id,name,token_hash,prefix,owner_id,expires_at,created_at,"
            "token_enc,token_last4) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                tid, name, digest, prefix, user["id"],
                time.time() + days * 86400 if days > 0 else None, utcnow(),
                encrypt_secret(plain, self.db.data_dir), plain[-4:],
            ),
        )
        for sid, access in grants:
            self.db.execute("INSERT INTO token_spaces VALUES(?,?,?)", (tid, sid, access))
        self.db.audit(user["username"], "token_create", name, _ip(request))
        t = self.db.one("SELECT * FROM api_tokens WHERE id=?", (tid,))
        view = self._token_view(t)
        return _json(
            {
                "token": plain,
                "info": view,
                "revealable": view["revealable"],
                "snippets": self._snippets(request, plain),
            },
            201,
        )

    def _own_token(
        self, request: Request, user: dict[str, Any], *, owner_only: bool = False
    ) -> dict[str, Any]:
        """Look up one of the caller's tokens.

        ``owner_only`` disables the superadmin override. Reading or replacing a
        *secret* must never let one account touch another account's credential,
        so reveal/regenerate pass it; renaming, revoking and deleting keep the
        override so an admin can clean up after a user who lost access.
        """
        t = self.db.one(
            "SELECT * FROM api_tokens WHERE id=? AND (owner_id=? OR ?)",
            (
                request.path_params["tid"],
                user["id"],
                user["role"] == "superadmin" and not owner_only,
            ),
        )
        if not t:
            raise ApiError("token not found", 404)
        return t

    def _token_password_ok(self, request: Request, user: dict[str, Any], body: dict[str, Any]) -> None:
        """Confirm the account password, rate-limited per user + IP.

        Keyed per user rather than per token so minting extra tokens cannot buy
        extra password guesses, and failures are audited.
        """
        key = f"reveal:{user['id']}:{_ip(request)}"
        if not self.d.limiter.hit(key, REVEAL_LIMIT, REVEAL_WINDOW):
            raise ApiError("too many password attempts; try again later", 429)
        if not verify_password(str(body.get("password", "")), user["password_hash"]):
            self.db.audit(user["username"], "token_password_failed", ip=_ip(request))
            raise ApiError("your password is incorrect", 403)
        self.d.limiter.reset(key)

    @route("/tokens/{tid}", ["GET"])
    async def get_token(self, request, user, body):
        return _json({"token": self._token_view(self._own_token(request, user))})

    @route("/tokens/{tid}", ["PATCH"])
    async def update_token(self, request, user, body):
        t = self._own_token(request, user)
        if "name" in body and str(body["name"]).strip():
            self.db.execute("UPDATE api_tokens SET name=? WHERE id=?", (str(body["name"]).strip(), t["id"]))
        if "spaces" in body:
            grants = self._grants(user, body["spaces"])
            self.db.execute("DELETE FROM token_spaces WHERE token_id=?", (t["id"],))
            for sid, access in grants:
                self.db.execute("INSERT INTO token_spaces VALUES(?,?,?)", (t["id"], sid, access))
        return _json({"token": self._token_view(self._own_token(request, user))})

    @route("/tokens/{tid}/reveal", ["POST"])
    async def reveal_token(self, request, user, body):
        """Return the plaintext token once the account password is confirmed."""
        t = self._own_token(request, user, owner_only=True)
        if not self._reveal_enabled():
            raise ApiError("revealing API tokens is disabled", 400)
        if not (t["token_enc"] or ""):
            raise ApiError("this token was created before reveal support; regenerate it first", 400)
        self._token_password_ok(request, user, body)
        plain = decrypt_secret(t["token_enc"], self.db.data_dir)
        self.db.audit(user["username"], "token_reveal", t["name"], _ip(request))
        return _json({"token": plain, "snippets": self._snippets(request, plain)})

    @route("/tokens/{tid}/regenerate", ["POST"])
    async def regenerate_token(self, request, user, body):
        """Issue a new secret for an existing token (same name, grants, expiry)."""
        t = self._own_token(request, user, owner_only=True)
        self._token_password_ok(request, user, body)
        if t["revoked"]:
            raise ApiError("this token is revoked; create a new one instead", 400)
        # A regenerated key must actually work, so an expired token gets a fresh
        # window instead of being reborn already dead.
        expires = t["expires_at"]
        if expires is not None and expires <= time.time():
            days = int(self.db.system.get("token_default_days") or 0)
            expires = time.time() + days * 86400 if days > 0 else None
        plain, digest, prefix = new_api_token()
        self.db.execute(
            "UPDATE api_tokens SET token_hash=?, prefix=?, token_enc=?, token_last4=?, "
            "regenerated_at=?, revoked=0, expires_at=? WHERE id=?",
            (
                digest, prefix, encrypt_secret(plain, self.db.data_dir), plain[-4:],
                utcnow(), expires, t["id"],
            ),
        )
        self.db.audit(user["username"], "token_regenerate", t["name"], _ip(request))
        fresh = self.db.one("SELECT * FROM api_tokens WHERE id=?", (t["id"],))
        return _json(
            {
                "token": plain,
                "info": self._token_view(fresh),
                "snippets": self._snippets(request, plain),
            }
        )

    @route("/tokens/{tid}/revoke", ["POST"])
    async def revoke_token(self, request, user, body):
        t = self._own_token(request, user)
        self.db.execute("UPDATE api_tokens SET revoked=1 WHERE id=?", (t["id"],))
        self.db.audit(user["username"], "token_revoke", t["name"], _ip(request))
        return _json({"token": self._token_view(self._own_token(request, user))})

    @route("/tokens/{tid}", ["DELETE"])
    async def delete_token(self, request, user, body):
        """Permanently delete a token (v0.18.0: DELETE used to revoke)."""
        t = self._own_token(request, user)
        self.db.execute("DELETE FROM token_spaces WHERE token_id=?", (t["id"],))
        self.db.execute("DELETE FROM api_tokens WHERE id=?", (t["id"],))
        self.db.audit(user["username"], "token_delete", t["name"], _ip(request))
        return _json({"deleted": 1})

    @route("/tokens/cleanup", ["POST"])
    async def cleanup_tokens(self, request, user, body):
        """Delete every revoked or expired token owned by the caller."""
        rows = self.db.query(
            "SELECT id, name FROM api_tokens WHERE owner_id=? AND "
            "(revoked=1 OR (expires_at IS NOT NULL AND expires_at<=?))",
            (user["id"], time.time()),
        )
        for row in rows:
            self.db.execute("DELETE FROM token_spaces WHERE token_id=?", (row["id"],))
            self.db.execute("DELETE FROM api_tokens WHERE id=?", (row["id"],))
        self.db.audit(user["username"], "token_cleanup", str(len(rows)), _ip(request))
        return _json({"deleted": len(rows)})

    # ---------------------------------------------------------- superadmin #
    @route("/admin/users", ["GET"], admin=True)
    async def admin_users(self, request, user, body):
        """Query: ``q`` (username/name/email), ``active`` (all|yes|no), ``twofa`` (all|on|off),
        ``sort`` (created|username|last_login), ``order``, ``limit``, ``offset``."""
        qp = request.query_params
        limit, offset = self._paging(request, 25)
        where, params = [], []
        q = qp.get("q", "").strip()
        if q:
            where.append("(LOWER(username) LIKE ? ESCAPE '!' OR LOWER(display_name) LIKE ? ESCAPE '!' OR LOWER(email) LIKE ? ESCAPE '!')")
            params += [self._like(q)] * 3
        if qp.get("active") in {"yes", "no"}:
            where.append("is_active=?")
            params.append(1 if qp.get("active") == "yes" else 0)
        if qp.get("twofa") in {"on", "off"}:
            where.append("twofa_enabled=?")
            params.append(1 if qp.get("twofa") == "on" else 0)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        col = {"created": "created_at", "username": "LOWER(username)", "last_login": "last_login"}.get(
            qp.get("sort", "created"), "created_at")
        order = "DESC" if qp.get("order") == "desc" else "ASC"
        total = self.db.one(f"SELECT COUNT(*) AS c FROM users{clause}", params)["c"]
        rows = self.db.query(
            f"SELECT * FROM users{clause} ORDER BY CASE WHEN {col} IS NULL THEN 1 ELSE 0 END, {col} {order}, id LIMIT ? OFFSET ?",
            [*params, limit, offset])
        return _json({"users": [_public_user(u) for u in rows], "total": total, "limit": limit, "offset": offset})

    @route("/admin/users", ["POST"], admin=True)
    async def admin_create_user(self, request, user, body):
        username = str(body.get("username", "")).strip()
        self._validate_username(username)
        self._ensure_username_free(username)
        password = str(body.get("password", ""))
        problem = validate_password_strength(password)
        if problem:
            raise ApiError(problem)
        uid = new_id()
        self.db.execute(
            "INSERT INTO users(id,username,password_hash,display_name,email,role,must_change_password,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (uid, username, hash_password(password), str(body.get("display_name", "")),
             str(body.get("email", "")), "user", 1, utcnow()),
        )
        self.db.audit(user["username"], "user_create", username, _ip(request))
        return _json({"user": _public_user(self.db.one("SELECT * FROM users WHERE id=?", (uid,)))}, 201)

    @route("/admin/users/{uid}", ["PATCH"], admin=True)
    async def admin_update_user(self, request, user, body):
        target = self.db.one("SELECT * FROM users WHERE id=?", (request.path_params["uid"],))
        if not target:
            raise ApiError("user not found", 404)
        if "role" in body and body["role"] != target["role"]:
            raise ApiError("there is exactly one superadmin; roles cannot be changed")
        username = str(body.get("username", target["username"])).strip()
        if username != target["username"]:
            self._validate_username(username)
            self._ensure_username_free(username, target["id"])
        active = int(bool(body.get("is_active", target["is_active"])))
        if target["role"] == "superadmin" and not active:
            raise ApiError("the superadmin cannot be deactivated")
        self.db.execute(
            "UPDATE users SET username=?, display_name=?, email=?, is_active=? WHERE id=?",
            (username, str(body.get("display_name", target["display_name"])),
             str(body.get("email", target["email"])), active, target["id"]),
        )
        if body.get("password"):
            problem = validate_password_strength(str(body["password"]))
            if problem:
                raise ApiError(problem)
            self.db.execute(
                "UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",
                (hash_password(str(body["password"])), target["id"]),
            )
        if body.get("reset_2fa"):
            self.db.execute("UPDATE users SET twofa_enabled=0, twofa_backup_codes='' WHERE id=?", (target["id"],))
        if not active or body.get("password"):
            self.db.execute("UPDATE refresh_tokens SET revoked=1 WHERE user_id=?", (target["id"],))
        self.db.audit(user["username"], "user_update", username, _ip(request))
        return _json({"user": _public_user(self.db.one("SELECT * FROM users WHERE id=?", (target["id"],)))})

    @route("/admin/users/{uid}", ["DELETE"], admin=True)
    async def admin_delete_user(self, request, user, body):
        target = self.db.one("SELECT * FROM users WHERE id=?", (request.path_params["uid"],))
        if not target:
            raise ApiError("user not found", 404)
        if target["role"] == "superadmin":
            raise ApiError("the superadmin cannot be deleted")
        for s in self.db.query("SELECT id FROM spaces WHERE owner_id=?", (target["id"],)):
            self.db.execute("UPDATE spaces SET owner_id=? WHERE id=?", (user["id"], s["id"]))
            self.db.execute("DELETE FROM space_members WHERE space_id=? AND user_id=?", (s["id"], user["id"]))
            self.db.execute("INSERT INTO space_members VALUES(?,?,?)", (s["id"], user["id"], "owner"))
        self.db.execute("DELETE FROM users WHERE id=?", (target["id"],))
        self.db.audit(user["username"], "user_delete", target["username"], _ip(request))
        return _json({"status": "ok"})

    @route("/admin/site-settings", ["GET"], admin=True)
    async def site_get(self, request, user, body):
        return _json({"settings": self.db.site_view()})

    @route("/admin/site-settings", ["PUT"], admin=True)
    async def site_put(self, request, user, body):
        incoming = body.get("settings", body)
        for key, value in incoming.items():
            if key not in SITE_DEFAULTS or key == "smtp_tested":
                continue
            if key in SITE_SECRETS and not value:
                continue  # blank = keep the stored secret
            if isinstance(value, bool):
                value = "true" if value else "false"
            self.db.site_set(key, str(value))
        if any(k.startswith("smtp_") for k in incoming):
            self.db.site_set("smtp_tested", "false")
        if self.db.site_bool("twofa_enabled") and not self.db.site_bool("smtp_tested"):
            self.db.site_set("twofa_enabled", "false")
            raise ApiError("send a successful test email before enabling 2FA")
        self.db.audit(user["username"], "site_settings", ip=_ip(request))
        return _json({"settings": self.db.site_view()})

    @route("/admin/site-settings/test-email", ["POST"], admin=True)
    async def site_test_email(self, request, user, body):
        to = str(body.get("to") or user["email"]).strip()
        if "@" not in to:
            raise ApiError("a recipient email address is required")
        await asyncio.to_thread(self.d._send_mail, to, "Test email", "SMTP is working.")
        self.db.site_set("smtp_tested", "true")
        return _json({"status": "sent"})

    @route("/admin/system-settings", ["GET"], admin=True)
    async def system_get(self, request, user, body):
        return _json(
            {
                "settings": self.db.system.public_view(),
                "limits": {"export_max_mb": self._export_max_mb()},
                "supported_engines": sorted(SUPPORTED_ENGINES),
                "migrations": self.db.migration_info(),
                "data_dir": str(self.db.data_dir),
            }
        )

    def _export_max_mb(self) -> int:
        try:
            value = int(self.db.system.get("export_max_mb"))
        except (TypeError, ValueError):
            return 100
        return value if value > 0 else 100

    @route("/admin/system-settings", ["PUT"], admin=True)
    async def system_put(self, request, user, body):
        """Non-database system settings. Database settings go through /apply."""
        incoming = body.get("settings", body)
        for key, value in incoming.items():
            if key not in SYSTEM_DEFAULTS or key == "jwt_secret" or key.startswith("db_"):
                continue
            if self.db.system.is_locked(key):
                continue
            self.db.system.set(key, str(value), user["username"])
        self.apply_log_level()
        if self.db.system.get("allow_token_reveal").strip().lower() not in {"1", "true", "yes", "on"}:
            # The toggle promises that only the hash is kept, so drop the
            # ciphertext instead of leaving readable secrets on disk.
            self.db.execute("UPDATE api_tokens SET token_enc='' WHERE token_enc<>''")
        self.db.audit(user["username"], "system_settings", ip=_ip(request))
        return _json(
            {"settings": self.db.system.public_view(), "limits": {"export_max_mb": self._export_max_mb()}}
        )

    def apply_log_level(self) -> None:
        """Apply the stored ``log_level`` now (no restart needed)."""
        level = self.db.system.get("log_level").strip().lower()
        if level not in LOG_LEVELS:
            level = "info"
        numeric = getattr(logging, level.upper(), logging.INFO)
        logging.getLogger().setLevel(numeric)
        logging.getLogger("uvicorn").setLevel(numeric)
        logging.getLogger("uvicorn.error").setLevel(numeric)
        logging.getLogger("uvicorn.access").setLevel(numeric)

    def _db_overrides(self, body: dict[str, Any]) -> dict[str, str]:
        incoming = body.get("settings", {})
        over = {k: str(v) for k, v in incoming.items() if k.startswith("db_")}
        if not over.get("db_password"):
            over.pop("db_password", None)  # blank = keep the stored password
        engine = over.get("db_engine") or self.db.system.get("db_engine")
        if engine not in SUPPORTED_ENGINES:
            raise ApiError(f"unknown engine {engine!r}; use one of: {', '.join(sorted(SUPPORTED_ENGINES))}")
        return over

    @route("/admin/system-settings/test", ["POST"], admin=True)
    async def system_test(self, request, user, body):
        over = self._db_overrides(body)
        try:
            info = await asyncio.to_thread(self.db.test_connection, over)
        except Exception as exc:  # driver / network / auth errors are shown to the admin
            raise ApiError(f"connection failed: {exc}", 400) from exc
        return _json({"status": "ok", **info})

    @route("/admin/system-settings/apply", ["POST"], admin=True)
    async def system_apply(self, request, user, body):
        if not verify_password(str(body.get("password", "")), user["password_hash"]):
            raise ApiError("your password is incorrect", 403)
        over = self._db_overrides(body)
        try:
            summary = await asyncio.to_thread(self.db.switch_backend, over, bool(body.get("copy_data")))
        except Exception as exc:  # old database keeps serving; nothing was swapped
            raise ApiError(f"switch failed, still using the previous database: {exc}", 400) from exc
        for key, value in over.items():
            if not self.db.system.is_locked(key):
                self.db.system.set(key, value, user["username"])
        self.db.audit(user["username"], "database_switch", summary["target"], _ip(request),
                      "copied" if summary["copied"] else "seeded" if summary["seeded"] else "existing")
        return _json({"status": "ok", **summary})

    @route("/admin/system-settings/rotate-jwt", ["POST"], admin=True)
    async def rotate_jwt(self, request, user, body):
        self.db.system.set("jwt_secret", secrets.token_hex(32), user["username"])
        self.db.execute("UPDATE refresh_tokens SET revoked=1")
        self.db.audit(user["username"], "jwt_rotate", ip=_ip(request))
        return _json({"status": "ok"})

    @route("/admin/audit", ["GET"], admin=True)
    async def audit(self, request, user, body):
        """Query: ``q`` (actor/action/target), ``actor``, ``action`` (exact), ``since`` / ``until`` (ISO date),
        ``limit``, ``offset``, ``facets=1`` (adds distinct actions + actors)."""
        qp = request.query_params
        limit, offset = self._paging(request, 50, 500)
        where, params = [], []
        q = qp.get("q", "").strip()
        if q:
            where.append("(LOWER(actor) LIKE ? ESCAPE '!' OR LOWER(action) LIKE ? ESCAPE '!' OR LOWER(target) LIKE ? ESCAPE '!')")
            params += [self._like(q)] * 3
        if qp.get("actor"):
            where.append("actor=?")
            params.append(qp["actor"])
        if qp.get("action"):
            where.append("action=?")
            params.append(qp["action"])
        if qp.get("since"):
            where.append("at>=?")
            params.append(qp["since"])
        if qp.get("until"):
            where.append("at<=?")
            params.append(qp["until"] + ("T23:59:59.999999" if len(qp["until"]) == 10 else ""))
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.db.one(f"SELECT COUNT(*) AS c FROM audit_log{clause}", params)["c"]
        rows = self.db.query(f"SELECT * FROM audit_log{clause} ORDER BY id DESC LIMIT ? OFFSET ?", [*params, limit, offset])
        out: dict[str, Any] = {"audit": rows, "total": total, "limit": limit, "offset": offset}
        if self._flag(request, "facets"):
            out["facets"] = {
                "actions": [r["action"] for r in self.db.query("SELECT DISTINCT action FROM audit_log ORDER BY action")][:200],
                "actors": [r["actor"] for r in self.db.query("SELECT DISTINCT actor FROM audit_log ORDER BY actor")][:200],
            }
        return _json(out)

    @route("/admin/system-settings/migrate", ["POST"], admin=True)
    async def system_migrate(self, request, user, body):
        ran = await asyncio.to_thread(self.db.run_migrations)
        self.db.audit(user["username"], "migrations_run", json.dumps(ran), _ip(request))
        return _json({"ran": ran, "migrations": self.db.migration_info()})

    @route("/admin/export", ["POST"], admin=True)
    async def export_all(self, request, user, body):
        """Engine-neutral JSON export (works for SQLite, PostgreSQL and MySQL). Needs your password."""
        self._confirm(user, body)
        include = body.get("include") or ["users", "tokens", "settings", "memories"]
        payload = await asyncio.to_thread(
            portability.export_instance, self.db, self.d.spaces, [str(i) for i in include], __version__
        )
        blob = json.dumps(payload, ensure_ascii=False)
        limit = self._export_max_mb()
        if len(blob.encode()) > limit * 1024 * 1024:
            raise ApiError(
                f"export is larger than the {limit} MB limit; narrow the included data", 413
            )
        self.db.audit(user["username"], "export", ",".join(payload["include"]), _ip(request))
        name = portability.new_export_name(self.db.backend.engine)
        return Response(
            blob,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Export-Name": name},
        )

    @route("/admin/import", ["POST"], admin=True)
    async def import_all(self, request, user, body):
        """Import an export file into the CURRENT database. ``mode`` skip|overwrite; ``dry_run`` previews."""
        limit = self._export_max_mb()
        if len(json.dumps(body.get("data") or {}, ensure_ascii=False).encode()) > limit * 1024 * 1024:
            raise ApiError(f"import payload is larger than the {limit} MB limit", 413)
        dry = bool(body.get("dry_run"))
        if not dry:
            self._confirm(user, body)
        try:
            report = await asyncio.to_thread(
                portability.import_instance, self.db, self.d.spaces, body.get("data"),
                str(body.get("mode", "skip")), dry,
            )
        except portability.PortError as exc:
            raise ApiError(str(exc)) from exc
        if not dry:
            self.db.audit(user["username"], "import", report["mode"], _ip(request))
        return _json({"report": report})
