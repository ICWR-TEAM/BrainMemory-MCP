# BrainMemory-MCP

---

Project Start Date: 2026-07-21
Last Update Project: 2026-12-01
Project Phase: MVP + published — graph-backed dual-transport server with dashboard on PyPI (v0.18.1)
Project Status: Active — installable Python MCP server (stdio default + SSE --web); web mode = dashboard + JWT login + 2 roles (superadmin/user) + isolated memory spaces + dashboard-issued API tokens for `/sse` (`--key`/`BRAINMEMORY_KEY` REMOVED in v0.14.0); stdio = local superadmin bypass; auto-migrating `app.db`/`system.db`; Docker Compose; memory is a SQLite knowledge graph with FTS5/BM25 + graph-augmented search; 15-tool surface with full CRUD over memories/details/links, soft-delete safety net (trash/history/rollback), standalone 3D graph visualization HTML export with one absolute output file path, and transport-safe inline migration download/upload with keyset `limit`/`cursor`/`scope` pagination for large active graphs and exact trash snapshots, plus optional server-local files over stdio and HTTP/SSE.

---

## Project Summary

BrainMemory-MCP is a Model Context Protocol (MCP) server that exposes a set of
**Cognitive tools** — persistent memory, recall, and reasoning helpers — to
AI/LLM clients. The concept is to give an AI agent a durable "brain memory":
the ability to store, organize, retrieve, and reason over information across
sessions through standardized MCP tool calls.

The server is built in **Python** and communicates over **HTTP with
Server-Sent Events (SSE)** as the MCP transport, so remote MCP-capable clients
(e.g. Claude, IDE agents) can connect over the network rather than only via
stdio.

Scope (initial intent):
- Provide MCP tools for cognitive/memory operations (store, recall, search,
  summarize, forget, etc.).
- Serve those tools over an HTTP + SSE endpoint.
- Persist memory in a backing store under `~/.brainmemory-mcp`.

> Status update (2026-07-21): The MVP is implemented. The repository now
> contains an installable Python package (`pip install .`) that runs the MCP
> server over SSE and persists memory in a local SQLite database.
>
> Status update (2026-08-17): Memory is now modelled as a small **knowledge
> graph** (memories = nodes, connections = directed links, details = attached
> facts) for precise multi-hop recall. Still SQLite/stdlib only. Tool vocabulary
> intentionally stays "memory"-oriented (no "entity" wording). Released v0.4.0.
>
> Status update (2026-08-17): Search upgraded to a search-engine model — a
> SQLite **FTS5** index ranked with **BM25** (multi-word / long queries, prefix
> + Porter stemming) plus **graph spreading activation** so connected memories
> surface too. Falls back to a tokenised LIKE scorer without FTS5. Released
> v0.5.0.
>
> Status update (2026-08-18): Added **bulk tool variants** for every tool that
> writes or fetches a single memory/detail/link, to cut agent round-trips and
> token overhead. Released v0.8.0.
>
> Status update (2026-08-18, later): **Consolidated the tool surface 20 -> 12**
> (breaking change, v0.9.0) and completed missing detail CRUD. Detail and link
> writes unified into mixed-operation batch tools (`edit_details`, `edit_links`).
> Released v0.9.0.
>
> Status update (2026-08-19): **Expanded tool surface 12 -> 15** (v0.10.0).
> Status update (2026-08-19): `export_graph_html` now requires a `directory` parameter so agents can choose the workspace/output folder explicitly instead of defaulting to the daemon cwd. Released v0.10.2. Follow-up v0.10.3 enforces `directory` as an absolute path (no `.` / `./` relative workspace ambiguity).
> Added `export_graph_html` (renders full graph into interactive standalone 3D
> HTML file with HUD styling and custom branding `BrainMemory MCP — 3D Knowledge
> Graph` + `By HarshXor - R&D incrustwerush.org`), `restore_memories` (mixed-op
> soft-delete safety net with `memory_trash` retention, `memory_history` version
> snapshots, history inspection, version rollback, and trash purging), and
> `transfer_memories` (full graph JSON export/import & instant online DB backup).
> Released v0.10.0.
>
> Status update (2026-08-19): Release v0.11.0 refreshed the README, kept the 15-tool surface, and bumped the package version.
>
> Status update (2026-08-20): Release v0.11.1 adds optional Bearer-key authorization for HTTP/SSE mode through `--key` or `BRAINMEMORY_KEY`. When configured, both `/sse` and `/messages/` require `Authorization: Bearer <key>`; omitted keys preserve backward-compatible unauthenticated web mode.
> Status update (2026-08-28): Release v0.11.2 makes graph HTML export use a single absolute `output_path`, and makes migration export/import file-based via absolute `output_path` / `input_path`. Relative paths and explicit `.` / `..` segments are rejected consistently; tools remain available through both stdio and HTTP/SSE.
>
> Status update (2026-08-28): Release v0.11.3 fixes cross-machine migration: export returns a downloadable inline `data` object and import accepts that object as an upload. Optional absolute paths remain supported for server-local workflows, so HTTP clients no longer need a shared filesystem with the server.
> Status update (2026-08-28): Release v0.11.7 adds keyset pagination to `transfer_memories(op="export")` — `scope` (`all`/`memories`/`links`), `limit`, `cursor` — plus `has_more`/`next_cursor`, so a very large memory graph can be migrated between two independent servers (e.g. local stdio <-> remote HTTP/SSE, no shared filesystem) in bounded-size pages instead of one giant inline payload. New `(created_at, id)` indexes keep each page O(limit). `import_data` needed no changes — it already tolerates partial payloads and skips links with missing endpoints, which is exactly what makes the "page all memories, then page all links" migration flow safe. `scope="all"` without `limit` is unchanged (full one-shot export/import, same as pre-0.11.7).
> Status update (2026-08-28): Release v0.11.8 fixes a real bug found while live-testing a local(stdio)->online(HTTP) migration with real production data: the v0.11.7 `next_cursor` embedded a raw `\x1f` control byte, which round-tripped unreliably through hand/tool-call relaying. Cursor is now base64url-encoded plain ASCII text. Also confirmed empirically during that test: a 100-row page can still exceed a calling agent's tool-result size limit when memories contain large content (e.g. full book-text sections) — callers migrating such graphs should pick a smaller `limit` (start around 15-25) rather than assuming row-count alone bounds payload size.
> Status update (2026-08-28): Release v0.11.9 extends `transfer_memories` pagination to soft-deleted memories: new `scope="trash"` on `op="export"` (paired with `store.export_trash`/`store.import_trash`) exports/imports exact `memory_trash` snapshots (id, `deleted_at`, embedded memory/details/links) with the same keyset `limit`/`cursor` mechanics as `scope="memories"`/`scope="links"`, keyed on `(deleted_at, id)` with a new `idx_trash_deleted_id` index. `op="import"` auto-routes to trash import when the payload carries a `"trash"` key. Closes the gap where a full local<->online migration previously could not carry over what was currently in the trash.
> Status update (2026-12-01, token lifecycle/security): Release v0.18.0. (1) **Revealable API tokens**: `api_tokens` keeps the SHA-256 hash that authenticates `/sse` *and* an encrypted copy (`token_enc`, `token_last4`, `regenerated_at`; migration 3, idempotent on PostgreSQL/MySQL because `server_ddl()` already creates the columns). `POST /api/tokens/{id}/reveal` needs the account password, is rate limited per user+IP and audited, auto-hides after 30 s in the UI, and returns ready-to-paste `snippets` (`sse_url`, `claude_desktop`, `cursor`). `POST /api/tokens/{id}/regenerate` keeps name + space grants, refuses revoked tokens and gives an expired token a fresh window. (2) **DELETE is now permanent** (`DELETE /api/tokens/{id}`); revoke moved to `POST /api/tokens/{id}/revoke`; `POST /api/tokens/cleanup` drops every revoked/expired token. Secrets are owner-only: a superadmin can rename/revoke/delete another user's token but cannot reveal or regenerate it. (3) **Kill-switch**: `allow_token_reveal` (default true) *purges* stored ciphertext when turned off, so the documented 'only the hash is kept' is real; `export_max_mb` (default 100) makes export/import answer 413. (4) **Login lockout per (IP, username)** via a limiter key instead of a global `users.locked_until` column, plus `proxy_headers`/`BRAINMEMORY_TRUSTED_PROXIES` so per-IP limits stay correct behind a reverse proxy; `max_login_failures` is honoured. (5) **Settings that do something**: `cors_origins` enforced by a per-request `LiveCORSMiddleware`, `log_level` applied to the running logger, both without restart. (6) Dashboard: editable memory category/tags/importance, memory-picker for links (no raw ids), link content previews, trash purge/empty, history rollback, common-password blocklist on top of the 8-char minimum. Fixed a stored XSS in the downloadable 3D graph template (`innerHTML`). 86 tests pass against SQLite, PostgreSQL 16 and MySQL 8.4.

> Status update (2026-12-01, tokens/security): Release v0.18.0 (see ADL 017). Tokens are stored twice: the SHA-256 hash that authenticates `/sse`, plus an encrypted copy (`token_enc`, migration 3) used only by `POST /api/tokens/{id}/reveal` (account password, rate limited per user+IP, audited, auto-hides after 30 s, returns ready-to-paste `sse_url`/`claude_desktop`/`cursor` snippets). `regenerate` keeps name + grants, refuses revoked tokens and re-arms an expired one; `DELETE /api/tokens/{id}` is now **permanent** (revoke moved to `POST .../revoke`); `POST /api/tokens/cleanup` drops revoked/expired. Secrets are owner-only (superadmin can revoke/delete another user's token but not reveal/regenerate it). `allow_token_reveal` (default true) **purges** ciphertext when off; `export_max_mb` (100) returns 413. Login lockout is per `(IP, username)` limiter key instead of a global `users.locked_until` column, with `proxy_headers`/`BRAINMEMORY_TRUSTED_PROXIES` for reverse proxies. `cors_origins` is enforced by `LiveCORSMiddleware` and `log_level` is applied live. Dashboard: editable memory category/tags/importance, memory picker for links, link content previews, trash purge/empty, history rollback, common-password blocklist. Fixed stored XSS in the 3D graph template. v0.18.1 is docs-only: the 0.18.0 upload predated the README edit, so its PyPI page still described hash-only tokens.

> Status update (2026-12-01, lists/forms/portability): Release v0.17.0. (1) **Labels everywhere**: every input has a visible label (+hint) via `lf()`; an automated audit (every route) finds no unlabeled control. (2) **Server-side pagination + filters on every list**: `GET /spaces/{id}/memories` (q, category, tags, min_importance, sort, facets), `/spaces/{id}/trash`, `/spaces/{id}/members`, `/spaces`, `/tokens`, `/admin/users`, `/admin/audit` (q, action, actor, since, until, facets), `/auth/sessions` - all return `{items, total, limit, offset}`; new `MemoryStore.query_memories/facets/trash_page` (SQL, portable LIKE ... ESCAPE '!'); generic `listView()` component (filters, sort, pager, page-size). (3) **Conditional forms**: System Settings shows only the fields of the chosen DB engine; SMTP form only when email 2FA is enabled; Migrations moved to the bottom as a status table with a 'Run pending migrations' button (`POST /admin/system-settings/migrate`, `AppDB.migration_info()` now has `pending`). (4) **Engine-neutral JSON export/import** (`portability.py`; `POST /admin/export`, `POST /admin/import` with skip/overwrite + dry_run; per-space `POST /spaces/{id}/import`); verified SQLite -> PostgreSQL 16 and MySQL 8.4. (5) Password policy: only min length 8 (no upper-case/digit). (6) Extras: show/hide password, `/` focuses search, token expiry badges, copy buttons, per-route page titles, empty states, searchable token space picker.

Recommendations not implemented yet: rate-limit export/import and cap payload size; scheduled automatic backups (cron-like) to a folder; per-user API token usage stats; webhook/email alerts for failed logins; SSO (OIDC) login; optional TOTP app 2FA; read-only role for space members; memory import from Markdown/CSV; per-space quotas; Prometheus /metrics; i18n (Indonesian UI); keyboard-accessible tables and focus management audit.

> Status update (2026-12-01, UI fixes): Release v0.16.1 is a dashboard bug-fix release found by a full UI audit (all 13 routes at 1280px and 390px: no horizontal overflow, no JS errors). Fixed: (1) feedback messages were written into whichever card shared the `out` element (e.g. 'current password is incorrect' appeared under *Save profile*) - all action feedback is now a toast (`toast()`/`msg()`; only login/register/2FA keep inline slots via class `inline`); (2) the one-time API token card was destroyed by an immediate re-render so the token was never visible - it is now kept in `newToken` with Copy / 'I have saved it' and forgotten when leaving /access; (3) Trash showed empty text (entries are `{memory:{...}}`, not flat); (4) History now shows version + content; (5) sidebar user chip refreshes after saving the profile; (6) Enter on the username field in login; (7) tables become stacked label/value rows below 640px so action columns (Restore, Revoke...) are no longer hidden off-screen; (8) success toasts for restore/member add/remove. No API, DB or dependency changes.

> Status update (2026-12-01, graph): Release v0.16.0 adds an interactive 3D graph inside the dashboard (Memory > Graph tab). New `dashboard_static/graph3d.js` (`BMGraph3D`, no dependency, no CDN so it works under the CSP): 3D force layout on a 2D canvas, drag-rotate / wheel+pinch zoom / right-drag pan, click select with connections panel, double-click focus, shapes per category, size by importance, theme-aware (black/white), auto-rotate/labels/reset/re-layout/fullscreen/PNG. `GET /api/spaces/{id}/graph` now does ALL filtering server-side (`q`+`expand`, `category`, `tags`, `min_importance`, `relation`, `focus`+`depth`, `hide_isolated`, `limit`, `label_length`) and returns `nodes` (with `degree`), `links`, unfiltered `facets` and `stats` (shown/matched/total/truncated). Filters panel is a sticky left column (stacked on <=1100px). New backend test `test_graph_filters_are_applied_by_the_backend`. Verified live in Chromium (filters, selection, focus, mobile, no horizontal overflow). Added screenshots 13-16. No new dependencies; no schema change.

> Status update (2026-12-01, history): Release v0.15.3 is housekeeping. The git history was rewritten (git-filter-repo `--replace-text`) to scrub an obsolete GitHub owner name from file contents in all 32 commits (commit messages/authors never contained it); commit count, tags (v0.8.0..v0.15.x re-pointed) and code are unchanged but ALL commit hashes changed, so the remote needs a force push (`git push --force-with-lease origin main` and `git push --force origin --tags`). A pre-rewrite backup bundle was kept outside the repo. Earlier PyPI releases (0.14.0-0.15.1) are immutable and still carry the old text in their metadata. No code change.

> Status update (2026-12-01, docs): Release v0.15.2 fixes the README screenshots not rendering on GitHub/PyPI: image URLs and the project URLs in `pyproject.toml` pointed to a wrong, non-existent repository owner (404); they now use `ICWR-TEAM/BrainMemory-MCP` (raw URLs verified HTTP 200). `docs/RELEASING.md` owner updated. Docs/metadata only; no code change. Git remote for pushes: `git@afrzlf4:ICWR-TEAM/BrainMemory-MCP.git`.

> Status update (2026-12-01, UI): Release v0.15.1 is a dashboard UI polish only (no API/DB change). `dashboard_static/style.css` rewritten: strictly black `#000` / white (greys are low-opacity white/black), rounded cards, soft borders, sticky blurred topbar, focus rings, light theme, reduced-motion support. Fully responsive (<=900px sidebar becomes an off-canvas drawer with backdrop, Esc/nav click closes; <=480px single-column). New sidebar show/hide toggle (burger button; desktop collapse persisted in `localStorage.bm_side`, mobile drawer). `app.js` `shell()` restructured (brand, user chip, topbar, collapsible Superadmin group, `aria-expanded`). README screenshots refreshed + hidden-sidebar/mobile shots (docs/screenshots 10-12).

> Status update (2026-12-01, later): Release v0.15.0 completes the planned multi-database work (ADL 015). The application DB (users/spaces/tokens/site settings/audit) runs on SQLite, PostgreSQL or MySQL via `dbbackend.py` (plain DBAPI, drivers are optional extras `[postgres]` `[mysql]`/`[all-databases]`, NO SQLAlchemy). Superadmin -> System Settings -> Database: Test connection, optional data copy (empty target, row counts verified), Save & Apply swaps the backend atomically with no restart (old DB keeps serving on failure; empty target is seeded with the same superadmin). Unreachable configured DB at startup -> fallback to SQLite `app.db` with a visible reason. SQLite migration v2 renames `site_settings.key/value` to `skey/svalue` (MySQL reserved word). Docker image includes both drivers; compose has optional `postgres`/`mysql` profiles. Fixed a dashboard DOM bug (nested arrays rendered as `[object HTMLElement]`). Verified against real PostgreSQL 16 and MySQL 8.4 containers. Memory content/FTS5 stays in per-space SQLite files on every setup.

> Status update (2026-12-01): Release v0.14.0 adds the **dashboard** and multi-user model (see ADL 014). Web mode serves one port: `/` -> `/dashboard/` SPA (hash routes `/#/login`, `/#/memory/{id}`, `/#/access/{id}`, `/#/superadmin/...`), `/api/*` JSON API (JWT access token + rotating refresh cookie), `/sse` + `/messages/` MCP guarded by dashboard API tokens (`bm_...`, only SHA-256 stored, per-space read/write). Two roles only; exactly one superadmin (default `admin`, random password printed once or `BRAINMEMORY_ADMIN_PASSWORD`, forced change). Memory spaces are isolated `MemoryStore`s (`default` = legacy data at data-dir root; others under `spaces/<id>/`); owners manage the space, members edit content only; all 15 tools gained an optional `space` argument; stdio bypasses auth as superadmin. Site Settings: registration (default disabled), email 2FA over SMTP (default disabled, needs a successful test mail), token lifetimes. System Settings live in `system.db` (no restart). `--key` removed (CLI exits 2 with a hint); new `--no-dashboard`, `--reset-admin [--disable-2fa]`, `--migrate-status`. Docker: `Dockerfile` + `docker-compose.yml` (`restart: unless-stopped`). README has dashboard screenshots (`docs/screenshots/`). **Not yet implemented (planned v0.15.0):** PostgreSQL/MySQL engines for the data DB (UI lists them but the API only accepts `sqlite`). No new dependencies.

> Status update (2026-09-24): Release v0.12.0 adds an optional `content_chars` parameter to `search_memory` and `list_memories` that truncates each returned memory's `content` to a preview of that many characters (positive int). Truncated memories gain `content_truncated: true` and `content_length` (original char count); full text remains available via `recall_memories`. Default (omitted / non-positive) returns full content unchanged — no breaking change. This stops listings/searches over very large memories (e.g. book-length content) from overrunning an agent's tool-result size budget. Purely presentation-layer (serialization) truncation via a new `server._apply_content_limit` helper; storage, ranking, and search behaviour are untouched. Zero new dependencies. 15-tool surface unchanged. See ADL 011.
> Status update (2026-09-24): Release v0.13.0 extends the optional `content_chars` preview (from v0.12.0) to every remaining read/browse tool that returns memory bodies: `recall_memories` (memory + included details), `recall_related` (root + related), `connect_memories` (path), `memory_map` (nodes), and — per-item — the `list_trash` / `history` ops of `restore_memories`. Same semantics and same `server._apply_content_limit` helper; truncated items gain `content_truncated`/`content_length`. Write tools (`store_memories`, `update_memories`) and `transfer_memories`/`export_graph_html` are intentionally NOT truncated so request echoes, migrations, and backups stay full-fidelity. No breaking changes (all params optional, default = full content). Zero new dependencies. 15-tool surface unchanged. See ADL 012.
> Status update (2026-09-24): Release v0.13.1 turns the `content_chars` preview into a movable window by adding an optional `content_offset` (0-based start char, default 0) to the same tools (`search_memory`, `list_memories`, `recall_memories` [memory + details], `recall_related`, `connect_memories`, `memory_map`, and per-item on `restore_memories` `list_trash`/`history`). `content_offset` + `content_chars` return `content[offset:offset+chars]` so callers can page through long content (e.g. offset=200, chars=200 → chars 200..399); `content_chars` alone still starts at 0. When offset>0 the returned item also carries `content_offset`. `_apply_content_limit` gained the offset arg (negative→0, offset beyond end→empty string). No breaking changes (all optional; offset defaults to 0 = prior behaviour). Zero new dependencies. 15-tool surface unchanged. See ADL 013.

## Mandatory Workflow

- First step for every task: always read NOTE.md before making changes.
- Check existing documentation before modifying architecture.
- Preserve existing project conventions.
- Last step for every task: always update NOTE.md and docs/changelog/[yyyy]/[mm]/[dd].md.

## Restrictions

- Do not modify core architecture without documentation.
- Do not remove existing features without confirmation.
- Do not introduce dependency without justification.
- Do not ignore existing project constraints.
- Do not commit credentials/tokens (PyPI, GitHub, etc.) into the repository or
  any file that gets pushed to GitHub. Store them only in local machine
  config that lives outside the git working tree (e.g. `~/.pypirc` for PyPI).

## Architecture Decision Log (ADL)

### ADL 017 — Revealable API tokens, per-(IP,user) lockout and honest kill-switches (2026-12-01)

**Context:** v0.17.0 tokens were hash-only, so a user who closed the "shown once" card could
never recover the key — the only remedy was revoke+recreate, which invalidated every client
config. The login lockout was a global `users.locked_until` column: any stranger could lock
the single superadmin out. Two settings (`cors_origins`, `log_level`) were stored but never
read, and the export/import path had no size cap.

**Decisions:**
- *Two copies of every token.* `token_hash` (SHA-256) still authenticates `/sse`; `token_enc`
  holds an encrypted copy for `reveal`. The ciphertext is only ever decrypted inside
  `reveal_token`; `_token_view()` returns a fixed field set so no list/detail/revoke/update
  response can leak it. Trade-off documented in the UI: if the DB *and* `secret.key` leak
  together, tokens are readable — that is why `allow_token_reveal` exists as a kill-switch
  that **purges** the ciphertext (not just hides the button).
- *Secrets are owner-only.* `_own_token(owner_only=True)` is used by reveal and regenerate, so
  a superadmin can clean up after a user (rename/revoke/delete) without being able to
  impersonate them.
- *Lockout is a limiter key, not a column.* `lock:{ip}:{username}` with 5 tries / 300 s, and
  `proxy_headers` + `BRAINMEMORY_TRUSTED_PROXIES` so the key is the real client IP behind a
  reverse proxy. `users.locked_until` is kept for display but never gates login.
- *Settings must do something.* `cors_origins` is enforced by a per-request `LiveCORSMiddleware`
  and `log_level` is applied to the running logger — both without a restart. `export_max_mb`
  is enforced on the export/import endpoints.
- *Regenerate is honest.* Revoked tokens are refused; an expired token gets a fresh expiry
  window rather than a key that is born dead.
- *Migration 3 is idempotent on server engines* (`ADD COLUMN IF NOT EXISTS` on PostgreSQL, an
  `information_schema`-guarded `PREPARE` on MySQL) because `server_ddl()` already creates the
  columns on a fresh database.

**Consequences:**
- Backups (instance JSON export and the DB-switch copy) now include the reveal columns, so
  restored tokens stay revealable. `token_enc` is instance-bound: another instance can
  authenticate the token but must regenerate it to reveal.
- No new dependencies; encryption reuses the existing `secret.key` helper.

### ADL 016 — Server-side lists, portable JSON backup and conditional settings forms (2026-12-01)

**Context:** Lists grew beyond what the UI could load at once; settings forms were long; moving data between database engines needed a documented, tested path.

**Decisions:**
- *Pagination/filtering are always backend work.* Responses carry `total/limit/offset`; SQL uses `LOWER(col) LIKE ? ESCAPE '!'` (portable across SQLite/PostgreSQL/MySQL) and `CASE WHEN col IS NULL ...` for NULL ordering. Memory browsing got dedicated `MemoryStore` methods (JSON tags matched with LIKE on the quoted tag).
- *One generic `listView()`* in the dashboard (filters, sort, pager, debounce, stale-response guard) so no list is hand-rolled.
- *Portable export format* `brainmemory-export` v1: plain JSON (strings/numbers) so it is engine-neutral; includes users/tokens by hash, never system secrets; import maps the exported superadmin onto the existing one (single-superadmin invariant), remaps owner ids, supports skip/overwrite and dry-run; memory content goes through `MemoryStore.import_data`.
- *Password policy relaxed* to min length 8 at the user's request (documented trade-off).
- *Conditional forms*: show only what the selected option needs (engine -> fields, 2FA -> SMTP).

### ADL 015 — Pluggable application database: SQLite / PostgreSQL / MySQL (2026-12-01)

**Context:** v0.14.0 deferred non-SQLite engines. Operators want the multi-user data in a managed server database, switchable from the dashboard.

**Decisions:**
- *No SQLAlchemy.* Plain DBAPI (`psycopg` 3, `PyMySQL`) as optional extras; all app SQL is written once with `?` placeholders and a tiny common dialect that `ServerBackend._tr` translates (`INSERT OR IGNORE`, `COLLATE NOCASE` -> `LOWER()=LOWER()`). Keeps the default install dependency-free. Rejected the planned SQLAlchemy Core: not needed for ~30 simple statements.
- *Scope:* only the application DB moves. Memory content stays in per-space SQLite (`MemoryStore`, FTS5/BM25), so no per-engine search backend was needed (supersedes the earlier tsvector/FULLTEXT idea).
- *Schema:* full DDL per dialect (`server_ddl`) with VARCHAR keys; MySQL has no partial index so the single-superadmin rule is also enforced in the API; PostgreSQL adds a partial unique index and case-insensitive unique indexes. `site_settings` columns became `skey/svalue` (SQLite migration v2).
- *Migrations:* `schema_migrations` on each engine; locks via `BEGIN IMMEDIATE` / `pg_advisory_lock` / `GET_LOCK`.
- *Hot swap:* `AppDB.switch_backend` migrates the target, optionally copies rows (FK order, counts verified), otherwise seeds the current superadmin, then assigns `self.backend` (atomic). Confirmed by superadmin password, audited. Settings persist in `system.db`.
- *Safety:* unreachable configured DB at boot -> SQLite fallback with `fallback_reason`.
- *Not done:* connection pooling (a connection per call; the unused `db_pool_size` setting was removed), SSL cert file options beyond `db_ssl_mode`.

### ADL 014 — Dashboard, JWT auth, RBAC and memory spaces (2026-12-01)

**Context:** Remote use needed multi-user access, separate memory rooms and managed API keys instead of one shared `--key`.

**Decisions:**
- *Spaces = separate SQLite stores* (`MemoryStore` per space) so isolation (FTS, graph, trash, history) is structural; no `space_id` column rewrite of the 2000-line store. `default` is the legacy store, so v0.13.1 data keeps working.
- *Tool layer:* a `tool` decorator adds an optional `space` arg to every tool; a `StoreProxy` resolves the store from a context variable `Principal` (stdio = local superadmin; web = token principal set by `TokenAuthMiddleware`). Read-only tokens are blocked on write tools.
- *Auth:* stdlib only — scrypt passwords, HS256 JWT (alg pinned, `iss`/`exp`/`typ` checked), rotating refresh tokens with reuse detection, optional email OTP 2FA (hashed, 5 attempts, backup codes), rate limits + lockout. Secrets in settings are encrypted with a keystream derived from `BRAINMEMORY_SECRET_KEY` or `secret.key` (0600).
- *RBAC:* `users.role` in (`superadmin`,`user`), unique partial index enforces a single superadmin; space roles `owner`/`member`.
- *Storage:* `app.db` + `system.db` with an auto-migration runner (`schema_migrations`, `BEGIN IMMEDIATE`), empty DB is installed automatically.
- *Removed:* `--key` / `BRAINMEMORY_KEY` (breaking).
- *Deferred:* PostgreSQL/MySQL data DB and hot-swap (v0.15.0; would need SQLAlchemy Core + extras).

### ADL 013 — `content_offset` movable-window preview (2026-09-24)

**Context:**
ADL 011/012 added `content_chars`, but it always previews from the *start* of a
memory's content. A user wanted to read an arbitrary slice — "start at char N,
give me M chars" — to page through very long memories (e.g. book-length
sections) without pulling the whole body, while keeping the current
"from the beginning" behaviour as the default.

**Decision:**
Extended the same helper `server._apply_content_limit(memory, max_chars,
offset=None)` with an `offset` argument, and threaded a new optional
`content_offset` parameter through every tool that already accepts
`content_chars` (`search_memory`, `list_memories`, `recall_memories` — memory
and included details, `recall_related`, `connect_memories`, `memory_map`, and
per-item on `restore_memories` `list_trash`/`history`).
- Semantics: returns `content[offset : offset+max_chars]`; with `max_chars`
  omitted the slice runs to the end from `offset`. `offset` defaults to 0
  (unchanged behaviour). Negative offset is clamped to 0; an offset past the
  end yields an empty string (still flagged).
- Flags: a windowed result carries `content_truncated: true`,
  `content_length` (original length), and — only when `offset` > 0 —
  `content_offset` (the start used), so an offset-0 preview is byte-identical
  to the pre-0.13.1 output shape.

**Consequences:**
- No breaking changes: `content_offset` is optional and defaults to 0; existing
  `content_chars`-only calls behave exactly as in v0.13.0.
- Enables client-side paging over large content in bounded slices without a new
  tool or storage change; ranking/traversal still run on full content, only the
  serialized slice is windowed.
- Zero new dependencies. 15-tool surface unchanged (parameter addition only).

### ADL 012 — Extend `content_chars` preview to all read/browse tools (2026-09-24)

**Context:**
ADL 011 (v0.12.0) added the optional `content_chars` content-preview parameter
only to `search_memory` and `list_memories`. But other tools also return full
memory bodies — `recall_memories`, `recall_related`, `connect_memories`,
`memory_map`, and the `list_trash` / `history` browse ops of
`restore_memories` — so an agent triaging memories through those paths still had
no way to cap per-item content size and could blow its token/tool-result budget.

**Decision:**
Reuse the exact ADL 011 mechanism (`server._apply_content_limit`) across every
read/browse surface that emits memory bodies:
- `recall_memories`: new `content_chars` param; applied to each memory **and**
  to each included detail (details carry `content` too).
- `recall_related`: applied to `root` + every entry in `related`.
- `connect_memories`: applied to every memory on `path`.
- `memory_map`: applied to every entry in `nodes`.
- `restore_memories`: `content_chars` accepted **per-item** on `list_trash`
  (truncates each trashed row's embedded `memory`) and `history` (truncates
  each version's embedded `memory`) — kept per-item because it is a
  mixed-operation batch tool, not a single-purpose call.

Deliberately excluded (must stay full-fidelity):
- Write tools `store_memories` / `update_memories` — their output echoes the
  caller's own input; truncating it would be surprising and lossy.
- `transfer_memories` and `export_graph_html` — data migration / backup /
  visualization export where any truncation would silently corrupt the
  exported graph.

**Consequences:**
- No breaking changes: all new params are optional and default to full content;
  the extra `content_truncated` / `content_length` keys appear only on items
  actually truncated.
- One shared helper keeps behaviour identical everywhere (same flags, same
  non-mutating copy, same "truncate after ranking/traversal" ordering).
- Zero new dependencies. 15-tool surface unchanged (parameter additions only).

### ADL 011 — Optional `content_chars` content preview for `search_memory` / `list_memories` (2026-09-24)

**Context:**
`search_memory` and `list_memories` always returned each memory's **full**
`content`. `limit`/`offset` only bound the number of rows, not per-row payload
size. As already observed empirically during the v0.11.8 migration test, a
small row count can still blow past a calling agent's tool-result size budget
when individual memories hold very large content (e.g. full book-text
sections). Agents that just want to browse/triage had no way to ask for a
short preview without pulling every full body.

**Decision:**
Added an optional `content_chars: int | None = None` parameter to both
`search_memory` and `list_memories`, implemented as a single presentation-layer
helper `server._apply_content_limit(memory_dict, max_chars)`:
- When `content_chars` is a positive int and a memory's `content` is longer, the
  serialized `content` is truncated to that many characters and the memory gains
  two flags — `content_truncated: true` and `content_length` (the original,
  untruncated character count) — so the caller knows it is a preview and can
  fetch the full text with `recall_memories`.
- `None` (default) or a non-positive / non-int value returns full content
  unchanged (backward compatible).
- Truncation is non-mutating (operates on the dict copy returned to the client)
  and happens *after* ranking/scoring, so search relevance, ordering, importance
  and recency are computed on full content — only the returned text is trimmed.

**Consequences:**
- No breaking changes: omitting `content_chars` preserves the exact prior
  output shape; the two extra keys appear only on memories that were actually
  truncated.
- Applies to the read/list surface only. `recall_memories` intentionally stays
  full-fidelity (it is the "give me everything" path). `content_chars` was not
  added there to keep a clear "preview vs. full" split.
- Zero new dependencies (stdlib only). Storage, FTS5/BM25 index, and graph
  expansion are untouched. 15-tool surface unchanged (parameter addition only).

### ADL 010 — `scope="trash"` pagination for `transfer_memories` (2026-08-28)

**Context:**
ADL 009's `scope="memories"`/`scope="links"` pagination only covers the live
graph. Soft-deleted memories (`memory_trash`, from `forget_memories` /
`restore_memories`) had no migration path at all: `export_data`/`import_data`
never touch the trash table, so a full local<->online migration could not
carry over what was currently in the trash without a manual
restore-export-forget workaround on both ends (which also mutates
`deleted_at`/history in a way that isn't a faithful copy).

**Decision:**
Added a third, independent pagination target mirroring ADL 009's shape:
- `MemoryStore.export_trash(limit, cursor)` / `MemoryStore.import_trash(data, on_conflict)`:
  same keyset-cursor pattern, keyed on `(deleted_at, id)` with a new
  `idx_trash_deleted_id` index, so it scales the same way as memories/links.
- `transfer_memories(op="export", scope="trash", ...)` routes to
  `export_trash` instead of `export_data` (before scope validation, so it
  does not need to satisfy `export_data`'s `all`/`memories`/`links` check).
  `category`/`tags` are rejected for `scope="trash"` (trash rows carry no
  filterable category/tags at the transport level — they are embedded inside
  each row's frozen `payload`).
- `transfer_memories(op="import", ...)` auto-detects a trash payload (its
  `"trash"` list key) and routes to `import_trash` — no separate import op,
  keeping the tool surface unchanged.
- Trash payload preserves the exact snapshot shape `forget_memories` writes:
  `{"id", "deleted_at", "payload": {"memory", "details", "links"}}`, id
  round-trips 1:1 so a later `restore_memories(op="restore")` on the
  destination behaves identically to what it would on the source.

**Consequences:**
- No breaking changes: `scope` still defaults to `"all"` (live graph only,
  same as before this ADL and ADL 009).
- Completes the "migrate everything" story for the local<->online large-graph
  scenario ADL 009 was written for — memories, links, and trash all page the
  same way.
- Zero new dependencies.

### ADL 009 — Keyset-paginated `transfer_memories` export for large-graph migration (2026-08-28)

**Context:**
A user asked how to migrate a *large* memory graph between two independent
`brainmemory-mcp` server processes with a specific topology: a **local stdio**
instance and a separate **online HTTP/SSE** instance, each with its own SQLite
database and no shared filesystem. The only bridge between the two is the
calling agent's context (export result -> import argument). The pre-0.11.7
`transfer_memories(op="export")` always dumped the entire filtered graph as
one JSON blob, which does not scale: for a sufficiently large graph it can
exceed the agent's context/tool-result budget well before hitting any MCP
protocol limit.

**Decision:**
Added optional keyset pagination to `op="export"` only (import already
tolerated partial payloads, so it needed no changes):
- New parameters `scope` (`"all"` default / `"memories"` / `"links"`),
  `limit`, `cursor`.
- Ordering/cursor is a stable `(created_at, id)` keyset (not `OFFSET`), backed
  by two new indexes (`idx_memories_created_id`, `idx_links_created_id`), so
  each page costs O(limit) regardless of total graph size — important for
  "brutal" (very large) graphs, not just the small ones tested in CI.
- `limit`/`cursor` require `scope="memories"` or `scope="links"` — a single
  cursor cannot page two unrelated tables at once. `scope="all"` remains the
  original unpaginated one-shot full-graph export/import, unchanged.
- Response gained top-level `has_more`/`next_cursor` (mirrored in
  `data.pagination`) so an agent can loop: export a memories page -> import it
  -> repeat until exhausted -> then repeat the same loop with
  `scope="links"`. Because `import_data` already silently skips links whose
  endpoints don't exist yet (`links_skipped`), doing memories-first-then-links
  is safe by construction, not something the caller has to get exactly right.

**Consequences:**
- No breaking changes: `transfer_memories(op="export")` with no `limit` (the
  common case for small/medium graphs) behaves exactly as before, same
  payload shape plus two new always-present, ignorable fields (`scope`,
  `pagination`).
- Zero new dependencies (stdlib `sqlite3` only, per NOTE.md restrictions).
- Large-graph migration cost moved from "one huge context-busting call" to
  "N bounded calls", trading round-trips for reliability — acceptable since
  `transfer_memories` is an infrequent, deliberate operation, not a hot path.

### ADL 008 — Expansion to 15 tools with HTML Graph Export, Soft-Delete Safety Net, and Data Transfer/Backup (2026-08-19)

**Context:**
Users and agent workflows needed (1) a standalone interactive visualization for
the full knowledge graph identical to the local `/memory-graph` skill, (2) a
safety net against destructive memory deletions or erroneous updates, and (3)
a reliable way to export/import/backup knowledge graph payloads.

**Decision:**
Expanded the server from 12 tools to 15 tools with three new tools:
1. `export_graph_html`: Renders complete knowledge graph into a standalone 3D HTML document (`three.js` + `3d-force-graph` HUD), titled `BrainMemory MCP — 3D Knowledge Graph` with byline `By HarshXor - R&D incrustwerush.org`.
2. `restore_memories`: Mixed-operation tool (`list_trash`, `restore`, `purge_trash`, `history`, `rollback`) backed by `memory_trash` and `memory_history` SQLite tables. `forget_memories` now soft-deletes into trash; `update_memories` automatically creates version snapshots before mutation.
3. `transfer_memories`: Mixed-operation tool for inline JSON migration download/upload, optional absolute-path server-local export/import, plus online SQLite DB backup snapshots. Export always returns `data`; import accepts `data` or `input_path` (but not both). File paths reject relative or dot-segment paths.

**Consequences:**
- Cross-machine stdio-to-HTTP migration works through MCP payloads without shared filesystem access.
- Large exports remain subject to MCP client/server message-size limits; server-local paths remain available where appropriate.
- Zero external Python dependencies added (`sqlite3` stdlib + template string).
- Package data updated to bundle `templates/*.html`.
- Preserved zero silent data loss principle across all CRUD operations.