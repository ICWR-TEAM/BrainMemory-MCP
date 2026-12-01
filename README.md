# BrainMemory-MCP

A **Model Context Protocol (MCP)** server that gives AI/LLM agents a durable
**brain memory** — the ability to store, recall, search, connect, summarize,
and forget information across sessions through standardized MCP tool calls.

Since **v0.4.0** memory is modelled internally as a small **knowledge graph**:

- **memories** are the graph **nodes** (content, category, tags, importance),
- **connections** are directed **links** between memories (e.g. `related_to`,
  `caused_by`, `part_of`),
- **details** are extra facts attached to a single memory.

This makes recall *precise* — instead of only matching words, the server can
walk the connections you build (multi-hop recall) and explain how two memories
relate (shortest path). The tool vocabulary stays "memory"-oriented (no
"entity" wording), and it is still just **SQLite** under the hood — zero extra
dependencies.

The server runs in two modes:

- **stdio** (default) — the server is launched as a subprocess by an MCP
  client (e.g. via `uvx brainmemory-mcp`).
- **web** — MCP over **HTTP + Server-Sent Events (SSE)** with `--web`, so
  remote MCP-capable clients (Claude, IDE agents, etc.) can connect over the
  network.

Memory is persisted locally under **`~/.brainmemory-mcp`** (a SQLite database).

## Cognitive Tools (15)

Since **v0.9.0** the tool surface is consolidated: **every operation takes a
list**, so acting on one memory or fifty is the same call (a single item is
just a list of one). Detail and link writes are unified into one
mixed-operation batch tool per entity. The result is full **CRUD over all
three entities** with 15 tools.

| Tool | Description |
|------|-------------|
| `store_memories` | Persist one or more memories (content, category, tags, importance). |
| `recall_memories` | Fetch one or more memories by id; opt-in `include_details` / `include_links` for the richer payload; optional `content_chars` to preview/truncate long content. |
| `search_memory` | Search-engine style: rank memories by relevance (BM25) for multi-word/long queries; also searches details; optional graph `expand`; optional `content_chars` to preview/truncate long content. |
| `list_memories` | List stored memories (most important & recent first); optional `content_chars` to preview/truncate long content. |
| `update_memories` | Modify one or more memories (only supplied fields change). |
| `forget_memories` | Delete one or more memories (now soft-deletes into trash for safety). |
| `edit_details` | Add / update / delete extra facts attached to memories — mixed ops in one batch. |
| `edit_links` | Create (`link`) / remove (`unlink`) directed connections — mixed ops in one batch. |
| `recall_related` | Multi-hop recall: memories connected to one memory, up to *depth* hops; optional `content_chars` to preview/truncate long content. |
| `connect_memories` | Shortest connection (path) between two memories; optional `content_chars` to preview/truncate long content. |
| `memory_map` | Return a map (nodes + links) of the memory graph; optional `content_chars` to preview/truncate long content. |
| `summarize_memories` | Summary statistics: totals, categories, top tags, connection stats, most-connected memories. |
| `export_graph_html` | Export the complete graph to a standalone interactive 3D HTML file at an absolute `output_path`. |
| `restore_memories` | Soft-delete trash, history, rollback, and trash purge management; `list_trash` / `history` ops accept a per-item `content_chars` to preview/truncate long content. |
| `transfer_memories` | Download/upload migration JSON inline across MCP servers, with optional absolute file paths and keyset pagination for large graphs. |

Every list-taking tool processes items independently and reports a per-item
`status` — one bad item never aborts the batch.

### File export and migration

File operations are exposed through the same MCP tool registry in both stdio
and HTTP/SSE modes. `export_graph_html` takes an absolute `output_path`.

For migration between machines, `transfer_memories(op="export")` returns the
portable migration object in its `data` field (download), and
`transfer_memories(op="import", data=...)` accepts that object directly
(upload). This avoids incorrectly asking a remote HTTP server to read a path
from the client's filesystem:

```json
{"op": "export"}
{"op": "import", "data": {"format": "brainmemory-export", "format_version": 1, "memories": []}, "on_conflict": "overwrite"}
```

Server-local file workflows remain supported by supplying an absolute
`output_path` on export or an absolute `input_path` on import. Relative paths
(including `./file` and `../file`) and explicit `.` / `..` path segments are
rejected. Parent directories are created for file exports.

```json
{"output_path": "/absolute/workspace/memory-graph.html"}
{"op": "export", "output_path": "/absolute/workspace/brainmemory.json"}
{"op": "import", "input_path": "/absolute/workspace/brainmemory.json", "on_conflict": "skip"}
```

#### Paginated migration for large graphs (v0.11.7+)

Two independent servers (e.g. a **local stdio** server and a **remote
HTTP/SSE** server, or vice versa) share no filesystem, so migrating between
them goes through the calling agent's context — one giant `export` can be too
big for a huge memory graph. Add `limit` (and `scope="memories"`,
`scope="links"`, or `scope="trash"`) to page through it instead:

```json
{"op": "export", "scope": "memories", "limit": 200}
```

Each call returns `has_more` / `next_cursor` at the top level; keep calling
with `cursor=<next_cursor>` until `has_more` is `false`, feeding each page's
`data` straight into `{"op": "import", "data": ...}` on the destination
server. Page through every `scope="memories"` batch **first**, then repeat
with `scope="links"` — an `import` never errors on a link whose endpoints
don't exist yet, it just skips it (reported in `links_skipped`), so
exporting links before their memories only under-imports links, it never
corrupts data. `scope="all"` (the default) stays a single unpaginated
full-graph export/import, unchanged from before; `limit`/`cursor` require a
single scope (`"memories"`, `"links"`, or `"trash"` — not `"all"`).
Pagination uses a stable keyset cursor (plain base64url text — safe to
copy/paste through any client), so it stays O(page size) per call regardless
of how large the graph is.

Row count alone does not bound payload size: a `limit` of 100 can still be
too big if some memories hold large content (e.g. full book-text sections).
Start with a modest `limit` (15-25) for graphs with long-content memories and
raise it once you have confirmed pages stay comfortably within your client's
tool-result budget.

```json
{"op": "export", "scope": "memories", "limit": 200, "cursor": "<next_cursor>"}
{"op": "export", "scope": "links", "limit": 500}
{"op": "export", "scope": "trash", "limit": 50}
```

`scope="trash"` transfers exact soft-delete snapshots separately, preserving
memory IDs, `deleted_at`, embedded details, and embedded links without a
restore/forget workaround. Import trash pages with the same `op="import"`
(the payload's own `"trash"` key routes it automatically — no separate
import op); `on_conflict="skip"` is idempotent and `"overwrite"` replaces an
existing trash snapshot. `category`/`tags` filters and `scope="all"` are not
applicable to `scope="trash"` (trash rows carry no category/tag filtering).

### Mixed-operation batches

`edit_details` — each item's `op` selects the operation:

```json
{"items": [
  {"op": "add",    "memory_id": "<id>", "content": "config lives in /etc/nginx"},
  {"op": "update", "detail_id": "<id>", "content": "corrected fact"},
  {"op": "delete", "detail_id": "<id>"}
]}
```

`edit_links` — connect/disconnect memories, mixed in one call:

```json
{"items": [
  {"op": "link",   "from_id": "<a>", "to_id": "<b>", "relation": "depends_on", "weight": 0.9},
  {"op": "link",   "from_id": "<a>", "to_id": "<c>"},
  {"op": "unlink", "from_id": "<a>", "to_id": "<d>"}
]}
```

Re-linking the same from/to/relation updates the weight (upsert). Detail ids
are returned by the `add` op and by `recall_memories(include_details=true)`.

Two read-only resources are exposed as JSON: `brainmemory://stats` (the summary)
and `brainmemory://graph` (the nodes + links map).

> **Migrating from v0.8.0 or earlier:** the singular tools (`store_memory`,
> `recall_memory`, `update_memory`, `forget_memory`, `add_detail`,
> `link_memories`, `unlink_memories`) and the v0.8.0 bulk names
> (`store_memories` kept its name; `add_details`, `link_memories_bulk`,
> `unlink_memories_bulk` were folded into `edit_details` / `edit_links`) are
> replaced by the 15 tools above. The **database is untouched** — only the
> tool names/shapes changed, not the storage or graph model.

## Search (like a search engine)

`search_memory` no longer needs a single keyword. It tokenises your query and
ranks memories by relevance, so full sentences work:

- **Full-text + BM25** — a SQLite **FTS5** index over content/tags/category/
  details (kept in sync by triggers), ranked with BM25. Multi-word / long
  queries match memories containing *any* (or, with `mode="all"`, *every*) term,
  with prefix + Porter stemming (`sync` matches `syncing`).
- **Graph spreading activation** — with `expand=True` (default), memories
  connected in the knowledge graph to a text hit are pulled in with a decayed
  score, so related context surfaces even without the query words.
- **Ranking** blends text relevance with importance and recency. Each result
  carries `relevance` (0..1), `match_type` (`text` | `related` | `list`),
  `matched_terms`, and `distance` (hops from a text hit).
- **Fallback** — where a SQLite build lacks FTS5, search degrades to a tokenised
  `LIKE` term-coverage scorer, so it always works. `summarize_memories` reports
  the active engine (`fts5-bm25` or `like-fallback`).

Example: `search_memory("Burp Firefox proxy sync")` returns the relevant
memories ranked, plus anything linked to them — in a single call.

### Preview long content (`content_chars`)

Every read/browse tool that returns memory bodies accepts an optional
`content_chars` (positive int) parameter that truncates each memory's `content`
to a preview of that many characters instead of returning the full body — handy
for saving an agent's token/tool-result budget when browsing large memories
(e.g. book-length content). It is available on:

- `search_memory` and `list_memories`
- `recall_memories` (applies to the memory **and** any included details)
- `recall_related` (root + related memories)
- `connect_memories` (memories on the path)
- `memory_map` (nodes)
- `restore_memories` — per-item on the `list_trash` and `history` ops

Any item that gets truncated also gains `content_truncated: true` and
`content_length` (the original character count), so callers know there is more
and can fetch the full text with `recall_memories`. Omit it (or pass a
non-positive value) to keep the full content — the default is unchanged.

Since v0.13.1 the same tools also accept an optional `content_offset` (a 0-based
start character, default `0` = from the beginning) alongside `content_chars`
(the length cap). Together they form a movable window so you can *page through*
long content — e.g. `content_offset=200, content_chars=200` returns characters
200–399. When `content_offset > 0` the returned item also carries a
`content_offset` field. (For `restore_memories`, pass `content_offset` per-item
on the `list_trash` / `history` ops, same as `content_chars`.)

Write tools (`store_memories`, `update_memories`) and `transfer_memories`
deliberately **do not** truncate, so request echoes and graph migrations stay
full-fidelity.

## Install

From PyPI:

```bash
python3 -m pip install brainmemory-mcp
```

From a local checkout:

```bash
python3 -m pip install .
```

Both install the package and a console script named `brainmemory-mcp`.

For development (editable install):

```bash
python3 -m pip install -e ".[dev]"
```

To build/publish a release, see [`docs/RELEASING.md`](docs/RELEASING.md).

## Run

### stdio mode (default)

Best for local MCP clients that launch the server themselves. Memory in
`~/.brainmemory-mcp`.

```bash
brainmemory-mcp

# Or without the console script
python3 -m brainmemory_mcp

# With a custom memory location
brainmemory-mcp --data-dir /path/to/memory
```

### Web mode (dashboard + HTTP/SSE)

Enable with `--web`. One port serves everything:

| URL | What |
|-----|------|
| `/` | redirects to the dashboard (`/dashboard/`, hash routes such as `/#/login`) |
| `/sse`, `/messages/` | the MCP endpoint (Bearer **API token**) |
| `/api/*` | dashboard JSON API (JWT) |
| `/healthz` | health check |

```bash
brainmemory-mcp --web                      # 127.0.0.1:8765
brainmemory-mcp --web --host 0.0.0.0 --port 9000 --data-dir /path/to/memory
brainmemory-mcp --web --no-dashboard       # MCP only
brainmemory-mcp --reset-admin              # new superadmin password (printed once)
brainmemory-mcp --migrate-status           # database migration status
```

On first start a `superadmin` account (`admin`) is created. Its random password
is printed **once** in the log (or set `BRAINMEMORY_ADMIN_PASSWORD`) and must be
changed at first login. There is exactly one superadmin.

> **Breaking change (v0.14.0):** `--key` / `BRAINMEMORY_KEY` were removed. Create
> API tokens in the dashboard (**Access**) and send `Authorization: Bearer bm_...`.
> **stdio mode needs no setup**: it runs as a local superadmin and sees every memory space.

### Dashboard

Polished black (`#000`) & white UI that is fully responsive, with a show/hide sidebar toggle (collapsible on desktop and remembered; slide-in drawer on mobile), hash routing (`/#/memory/{id}`, `/#/access/{id}`, ...), JWT login
(short-lived access token + rotating refresh cookie), two roles (**superadmin**, **user**).

- **Memory** – create isolated *memory spaces*; share a space with other users by
  username. Members edit the content only; the owner manages name, members and deletion.
- **3D graph** – each memory space has an interactive 3D graph right in the dashboard (no CDN, no extra
  dependency): drag to rotate, scroll/pinch to zoom, right-drag to pan, click a node for details and its
  connections, double-click to focus. Shapes show the category, size shows importance. Filters run on the
  **server** (`GET /api/spaces/{id}/graph`): full-text search (optionally with related memories), categories,
  tags, minimum importance, relation, *focus on a memory + N hops*, hide unconnected, and a node limit.
  Export as PNG or standalone 3D HTML.
- **Access** – API tokens with per-space read/write. The key is shown once at creation and can be
  **revealed again later** (account password required, audited, auto-hides after 30 s) unless the
  `allow_token_reveal` system setting is off. Ready-to-paste Claude Desktop / Cursor snippets are
  included. Tokens can be **revoked** (kept for the audit trail) or **deleted permanently**, and a
  *Clean up* button removes every revoked/expired token at once. Only the SHA-256 hash authenticates
  `/sse`; the revealable copy is encrypted with the instance key.
- **Superadmin** – User Management, Site Settings (registration on/off — default
  **disabled**; optional e-mail 2FA over SMTP — default **disabled**), System Settings
  (live settings in `system.db`, migrations), Audit Log.

| | |
|---|---|
| ![Login](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/01-login.png) | ![Overview](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/02-overview.png) |
| ![Memory list](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/03-memory-list.png) | ![Browse](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/04-memory-browse.png) |
| ![Graph](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/05-memory-graph.png) | ![Access](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/06-access.png) |
| ![Users](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/07-users.png) | ![Site settings](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/08-site-settings.png) |
| ![System settings](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/09-system-settings.png) | ![Sidebar hidden](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/10-sidebar-hidden.png) |
| ![Mobile](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/11-mobile.png) | ![Mobile menu](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/12-mobile-menu.png) |
| ![3D graph](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/13-graph-3d.png) | ![3D graph selected](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/14-graph-3d-selected.png) |
| ![3D graph focus](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/15-graph-3d-focus.png) | ![3D graph mobile](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/16-graph-3d-mobile.png) |
| ![System settings: PostgreSQL](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/17-system-settings-postgresql.png) | ![Reveal an API token](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/18-token-reveal.png) |
| ![System settings (reveal + export cap)](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/19-system-settings-v018.png) | ![Access on mobile](https://raw.githubusercontent.com/ICWR-TEAM/BrainMemory-MCP/main/docs/screenshots/20-access-mobile.png) |

Databases are created and migrated automatically on first start. Use HTTPS through a
reverse proxy when exposing the server.

### Databases: SQLite, PostgreSQL, MySQL (v0.15.0)

The application database (users, spaces, tokens, site settings, audit) defaults to
SQLite (`app.db`) and can be switched **live, without a restart**, from
*Superadmin → System Settings → Database*:

```bash
pip install 'brainmemory-mcp[postgres]'   # PostgreSQL driver (psycopg 3)
pip install 'brainmemory-mcp[mysql]'      # MySQL / MariaDB driver (PyMySQL)
```

1. Fill the engine, host, port, database, user, password, SSL mode and press **Test connection**
   (checks login, server version and `CREATE TABLE` permission).
2. Optionally tick **Copy existing data** (target must be empty; row counts are verified).
3. Confirm with your superadmin password and press **Save & Apply**. The new database is
   migrated first and swapped in atomically; on any error the old one keeps serving.
   Without *copy*, an empty target is seeded with your current superadmin (same login).

Settings are stored in `system.db` (always SQLite, applied live; the DB password is encrypted).
If the configured database is unreachable at startup the server falls back to the local
SQLite `app.db` and shows the reason, so you can never be locked out. Every setting can
also be forced with `BRAINMEMORY_<SETTING>` env vars (e.g. `BRAINMEMORY_DB_ENGINE`).

> Memory *content* (the knowledge graph and FTS5/BM25 search) stays in per-space SQLite files
> under the data directory on every setup; only the application data moves to PostgreSQL/MySQL.

### Lists, filters and pagination

Every list in the dashboard (memories, trash, memory spaces, members, API tokens, users, audit log,
sessions) is paginated and filtered **by the server** (`limit`/`offset` + `total` in every response),
so it stays fast with thousands of rows. Each list has its own filters and sorting, for example:

| List | Filters |
|------|---------|
| Memories | full-text search, categories, tags, minimum importance, sort |
| Trash | text search |
| Memory spaces | search, owned / shared, sort |
| API tokens | search, active / expired / revoked, sort |
| Users | search, active, two-factor, sort |
| Audit log | search, action, actor, from/to date |

Tip: press **/** to jump to the search box. Settings forms only show the fields that apply (a SQLite
database needs just a file path; PostgreSQL/MySQL show host, port, user ...; the SMTP form appears only
when email 2FA is enabled).

### Export / import (JSON, any database)

*Superadmin -> System Settings -> Backup, export and import* writes one engine-neutral JSON file
(users, spaces, members, API tokens, site settings, optional audit log and the memory content of every
space). Import it into a SQLite, PostgreSQL or MySQL instance (switch the database first, then import) with
**skip** or **overwrite** semantics and a **dry-run preview**. Existing API tokens and logins keep working
because their hashes are preserved. Secrets that cannot move (database password, JWT secret, SMTP
password) are never exported. Each memory space also has its own *Export / import* in its Settings tab.

Passwords only need to be at least 8 characters (no upper-case or digit rule).

### Docker Compose

```bash
cp .env.example .env      # optionally set BRAINMEMORY_ADMIN_PASSWORD
docker compose up -d --build
```

The service uses `restart: unless-stopped`, stores data in `./data`, and listens on
port 8765 (dashboard at `http://localhost:8765/`). The image includes both database drivers;
`docker compose --profile postgres up -d` (or `--profile mysql`) also starts a database you can
select in System Settings (host `postgres` / `mysql`, db/user `brainmemory`, password from `.env`).

### Configuration

| Option | Env var | Default |
|--------|---------|---------|
| `--web` | `BRAINMEMORY_WEB` | `false` (stdio) |
| `--host` | `BRAINMEMORY_HOST` | `127.0.0.1` |
| `--port` | `BRAINMEMORY_PORT` | `8765` |
| `--no-dashboard` | `BRAINMEMORY_NO_DASHBOARD` | `false` |
| _(removed in 0.14)_ `--key` | `BRAINMEMORY_KEY` | use dashboard API tokens |
| `--data-dir` | `BRAINMEMORY_HOME` | `~/.brainmemory-mcp` |

## Connect a client

### stdio (recommended for local use)

Configure the client to launch the server as a subprocess:

```json
{
  "mcpServers": {
    "brainmemory": {
      "command": "uvx",
      "args": ["brainmemory-mcp"]
    }
  }
}
```

If installed on your `PATH`, you can use `"command": "brainmemory-mcp"` with
`"args": []` instead.

### Web (SSE)

Start the server with `--web`, create a token in the dashboard (**Access**), then point an SSE-capable client at the `/sse`
endpoint:

```json
{
  "mcpServers": {
    "brainmemory": {
      "url": "http://127.0.0.1:8765/sse",
      "headers": {
        "Authorization": "Bearer bm_your_token_from_the_dashboard"
      }
    }
  }
}
```

## How memory is stored

Memories live in `~/.brainmemory-mcp/memory.db` (SQLite, WAL mode) across three
tables:

- `memories` — nodes: `id`, `content`, `category`, `tags`, `importance` (1–5),
  `created_at`, `updated_at`.
- `memory_details` — extra facts attached to a memory (cascade-deleted with it).
- `memory_links` — directed connections `source_id -> target_id` with a
  `relation` and `weight` (cascade-deleted with either endpoint).

Search uses a SQLite **FTS5** full-text index (`memories_fts`, kept in sync by
triggers) ranked with BM25, augmented by graph spreading activation. Graph
operations (multi-hop `recall_related`, shortest-path `connect_memories`, degree
centrality in `summarize_memories`) are computed with plain SQL + a little
Python — no external services or vector database required.

Nothing is ever silently deleted — removal only happens through
`forget_memories` or explicit `delete` ops in `edit_details` / `edit_links`.
When an older database is opened that lacks the newest schema (the graph
tables or the FTS index), it is **backed up automatically** to
`~/.brainmemory-mcp/backups/` before the new objects are added.

## License

MIT
## Memory spaces and the `space` argument

Every tool accepts an optional `space` (name or id). A token that can reach a single
space uses it automatically; with several spaces `space` is required. stdio defaults to
the `default` space (your pre-0.14 data).
