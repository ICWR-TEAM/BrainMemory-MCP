"""Authentication primitives (stdlib only): scrypt passwords, HS256 JWT,
API-token hashing, OTP codes, secret encryption and a tiny rate limiter."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

JWT_ISSUER = "brainmemory-mcp"
API_TOKEN_PREFIX = "bm_"


# ------------------------------------------------------------------ passwords #
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        scheme, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False

# Passwords so common that they are refused outright (case-insensitive).
COMMON_PASSWORDS = frozenset(
    {
        "password", "password1", "12345678", "123456789", "qwerty123", "iloveyou",
        "admin123", "letmein1", "welcome1", "abcdefgh", "11111111", "monkey123",
    }
)

def validate_password_strength(password: str) -> str | None:
    """Minimum 8 characters and not one of the most common passwords.

    No upper-case / digit requirement (deliberate: length beats composition).
    """
    if len(password) < 8:
        return "password must be at least 8 characters"
    if password.strip().lower() in COMMON_PASSWORDS:
        return "choose a less common password"
    return None


# ------------------------------------------------------------------------ JWT #
def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def jwt_encode(claims: dict[str, Any], secret: str, ttl: int, typ: str = "access") -> str:
    now = int(time.time())
    payload = {
        **claims,
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + int(ttl),
        "typ": typ,
        "jti": secrets.token_hex(8),
    }
    head = _b64u(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64u(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64u(sig)}"


def jwt_decode(token: str, secret: str, typ: str = "access") -> dict[str, Any] | None:
    """Return claims when valid (signature, alg, iss, exp, typ), else None."""
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        head = json.loads(_b64u_dec(head_b64))
        if head.get("alg") != "HS256":
            return None
        expected = hmac.new(
            secret.encode(), f"{head_b64}.{body_b64}".encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64u_dec(sig_b64)):
            return None
        claims = json.loads(_b64u_dec(body_b64))
        if claims.get("iss") != JWT_ISSUER or claims.get("typ") != typ:
            return None
        if int(claims.get("exp", 0)) < int(time.time()):
            return None
        return claims
    except Exception:
        return None


# ------------------------------------------------------------- tokens / codes #
def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def new_api_token() -> tuple[str, str, str]:
    """Return (plain, sha256-hash, display-prefix)."""
    plain = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
    return plain, sha256(plain), plain[:10]


def new_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def new_backup_codes(n: int = 8) -> list[str]:
    return [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(n)]


# ---------------------------------------------------------- secret encryption #
def _secret_key(data_dir: Path) -> bytes:
    env = os.environ.get("BRAINMEMORY_SECRET_KEY")
    if env:
        return hashlib.sha256(env.encode()).digest()
    path = data_dir / "secret.key"
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
        os.chmod(path, 0o600)
    return hashlib.sha256(path.read_text().strip().encode()).digest()


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < n:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:n]


def encrypt_secret(plain: str, data_dir: Path) -> str:
    key = _secret_key(data_dir)
    nonce = secrets.token_bytes(12)
    raw = plain.encode()
    ct = bytes(a ^ b for a, b in zip(raw, _keystream(key, nonce, len(raw))))
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
    return "enc1:" + base64.b64encode(nonce + tag + ct).decode()


def decrypt_secret(stored: str, data_dir: Path) -> str:
    if not stored.startswith("enc1:"):
        return stored
    key = _secret_key(data_dir)
    blob = base64.b64decode(stored[5:])
    nonce, tag, ct = blob[:12], blob[12:28], blob[28:]
    if not hmac.compare_digest(tag, hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]):
        raise ValueError("secret integrity check failed")
    return bytes(a ^ b for a, b in zip(ct, _keystream(key, nonce, len(ct)))).decode()


# ---------------------------------------------------------------- rate limit #
class RateLimiter:
    """In-memory sliding-window limiter keyed by string."""

    MAX_KEYS = 10_000

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    def _prune(self, now: float) -> None:
        """Drop expired keys so unauthenticated traffic cannot grow the dict."""
        if len(self._hits) <= self.MAX_KEYS:
            return
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] > 3600]:
            del self._hits[key]

    def hit(self, key: str, limit: int, window: int) -> bool:
        """Record a hit; return False when over ``limit`` within ``window`` s."""
        now = time.time()
        self._prune(now)
        hits = [t for t in self._hits.get(key, []) if now - t < window]
        if len(hits) >= limit:
            self._hits[key] = hits
            return False
        hits.append(now)
        self._hits[key] = hits
        return True

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)
