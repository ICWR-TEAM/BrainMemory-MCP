# v0.18.0 contract

Shared interface contract for release v0.18.0 of BrainMemory-MCP: the database
migrations, the HTTP API surface, the auth/admin behaviour changes and the
frontend file layout. Every implementer works against this document; endpoint
paths, field names and default values below are binding.

## DB migration 3 (appdb.py `_MIGRATIONS`, and `server_ddl()` + `server_migrations()` in dbbackend.py/appdb.py)
SQLite migration 3 "api_token_reveal":
  ALTER TABLE api_tokens ADD COLUMN token_enc TEXT NOT NULL DEFAULT '';
  ALTER TABLE api_tokens ADD COLUMN token_last4 TEXT NOT NULL DEFAULT '';
  ALTER TABLE api_tokens ADD COLUMN regenerated_at TEXT;
PostgreSQL/MySQL migration 3 uses the same ALTER statements with `VARCHAR(2048)` instead of TEXT (MySQL forbids DEFAULT on TEXT). `server_ddl()` (fresh install) must also contain the three columns so a brand-new PostgreSQL/MySQL database has them at migration 1. `AppDB.migrated` therefore becomes [1, 2, 3] on SQLite.
New system setting: `allow_token_reveal` default `"true"` (added to SYSTEM_DEFAULTS).
New site/system setting: `log_level` (already exists in SYSTEM_DEFAULTS, default "info") is now actually applied.
New system setting: `cors_origins` (already exists, default "") is now actually applied.
New system setting: `export_max_mb` default `"100"`.

## Token lifecycle endpoints (dashboard.py ApiRoutes)
- `POST /api/tokens` (unchanged request) -> now also stores the encrypted plaintext: `token_enc = encrypt_secret(plain, db.data_dir)`, `token_last4 = plain[-4:]`. Response unchanged plus `"snippets": {...}` (see below) and `"revealable": true`.
- `GET /api/tokens` and `GET /api/tokens/{tid}` -> each token view gains `"revealable": bool` (true when `token_enc` is non-empty and the `allow_token_reveal` system setting is on), `"last4": str`, `"regenerated_at": str|null`.
- `POST /api/tokens/{tid}/reveal` body `{"password": str}` -> 200 `{"token": plain, "snippets": {...}}`. Errors: 400 "revealing API tokens is disabled" when the setting is off, 400 "this token was created before reveal support; regenerate it first" when `token_enc` is empty, 403 when the password is wrong, 429 when rate-limited (10 per 10 minutes per token). Audit action `token_reveal`.
- `POST /api/tokens/{tid}/regenerate` body `{"password": str}` -> 200 `{"token": plain, "info": token_view, "snippets": {...}}`. Keeps name, grants and expiry; replaces hash, prefix, token_enc, token_last4 and sets `regenerated_at`; clears `revoked`. Audit action `token_regenerate`.
- `POST /api/tokens/{tid}/revoke` -> revoke (sets revoked=1). Audit `token_revoke`.
- `DELETE /api/tokens/{tid}` -> PERMANENT delete (row + token_spaces). Audit `token_delete`. This is a breaking change: DELETE used to revoke.
- `POST /api/tokens/cleanup` -> permanently delete every revoked or expired token owned by the caller; 200 `{"deleted": int}`. Audit `token_cleanup`.
- Every response that contains `snippets` uses this shape: `{"sse_url": str, "claude_desktop": str, "cursor": str}` where each config is a pretty-printed JSON string built from the plaintext token, the public base URL (scheme+host from the request) and `/sse`.

## Space content endpoints
- `GET /api/spaces/{sid}/memories/{mid}` -> each item in `links.outgoing` / `links.incoming` additionally carries `"content": str` (a 120-char preview of the other memory, or "(deleted)").
- `POST /api/spaces/{sid}/memories/{mid}/rollback` body `{"version_id": str}` -> 200 `{"memory": {...}}`; 404 when the memory or version does not exist. Uses `MemoryStore.rollback`.
- `DELETE /api/spaces/{sid}/trash` -> empty the whole trash, 200 `{"deleted": int}`.
- `POST /api/spaces/{sid}/trash/purge` body `{"ids": [str]}` or `{"older_than_days": float}` -> 200 `{"deleted": int}`.

## Auth / admin endpoints
- Login lockout becomes per (IP, username) instead of locking the whole account: remove the `users.locked_until` based rejection, keep `failed_logins` for display only, and use `Dashboard.limiter` with key `lock:{ip}:{username}` and an escalating window (5 failures -> 300 s). A wrong password always returns 401 "invalid username or password"; only the limiter returns 429 "too many failed attempts from this address; try again later".
- `validate_password_strength` (auth.py): still only a minimum of 8 characters, plus a built-in blocklist of very common passwords (password, password1, 12345678, 123456789, qwerty123, iloveyou, admin123, letmein1, welcome1, abcdefgh, 11111111, monkey123) returning "choose a less common password".
- `PUT /api/admin/system-settings` must live-apply `log_level` (call `logging.getLogger().setLevel(...)` with the uvicorn name) and `cors_origins` (store only; the middleware reads it live).
- CORS: `build_app()` adds a Starlette middleware that reads `cors_origins` (comma separated) from system settings on every request and, when the request `Origin` matches, adds the CORS response headers and answers `OPTIONS` preflight with 204.
- Export/import size cap: `export_all` returns 413 when the JSON exceeds `export_max_mb`; `import_all` returns 413 when the posted payload exceeds `export_max_mb`.
- `GET /api/admin/system-settings` response gains `"limits": {"export_max_mb": int}`.

## Frontend file layout
All UI work happens in `src/brainmemory_mcp/dashboard_static/app.js` (+ style.css). New shared helpers: `copyText(text)` with a Clipboard-API -> hidden-textarea fallback, `ask({title, label, type, value})` returning a Promise<string|null> and `askConfirm({title, message, danger})` returning a Promise<bool> rendered as an in-app modal (never `prompt()`/`confirm()`), `snippetBlock(snippets)`, `showKeyButton(token)`, `deleteTokenButton(token)`. Every input keeps a visible label.

Rules: this is the only contract document; do not invent other endpoints or field names. Keep the dashboard strictly black (#000) and white.

## Implementation notes (backend, v0.18.0)

- **Server migration 3 is idempotent.** `server_ddl()` already contains the three
  reveal columns, so a brand-new PostgreSQL/MySQL database would hit a
  duplicate-column error when migration 3 re-added them. PostgreSQL therefore
  uses `ADD COLUMN IF NOT EXISTS`; MySQL (no such syntax) guards each column
  through `information_schema` and runs the `ALTER` via a prepared statement.
  The resulting schema is exactly the ALTERs specified above (`VARCHAR(2048)`).
- `POST /api/tokens` also returns the top-level `"revealable": bool` (mirrors
  `info.revealable`), as required by the create-token contract line.
- `POST /api/tokens/{tid}/revoke` returns `{"token": token_view}` (the refreshed
  view) instead of the old `{"status": "ok"}`; `DELETE` returns `{"deleted": 1}`.
- `regenerate` shares the reveal rate-limit bucket (`reveal:{tid}`) because both
  hand out the plaintext.
- The CORS middleware (`LiveCORSMiddleware` in dashboard.py) wraps the Starlette
  app returned by `build_app()`; `build_app()` is therefore typed `-> Any`.
- `GET /api/admin/system-settings` and `PUT` both return `limits.export_max_mb`;
  a non-positive or unparseable `export_max_mb` falls back to 100.

