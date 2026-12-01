"""BrainMemory-MCP — Cognitive memory tools served over stdio or HTTP + SSE.

A Model Context Protocol (MCP) server that gives AI/LLM agents a durable
"brain memory": the ability to store, recall, search, connect, update,
summarize, and forget information across sessions through standardized MCP tool
calls.

Since v0.4.0 memory is modelled as a small **knowledge graph** — memories are
nodes, connections between them are directed links, and extra facts attach as
details — enabling precise, multi-hop recall while keeping a "memory"-oriented
tool vocabulary.

Since v0.5.0 search works like a small **search engine**: a SQLite FTS5 index
ranks results with BM25 (multi-word / long queries welcome), and graph
**spreading activation** pulls in connected memories so related context
surfaces. Falls back to a tokenised LIKE scorer where FTS5 is unavailable.

Since v0.9.0 the tool surface is consolidated with full CRUD over all three
entities (memories, details, links): every operation takes a list (one item or
many — same call), and detail/link writes are unified into mixed-operation
batch tools (``edit_details`` with op add/update/delete, ``edit_links`` with op
link/unlink).

Since v0.10.0 expanded to **15 tools** with 3 new capabilities:
- ``export_graph_html`` : standalone interactive 3D HTML visualization
- ``restore_memories`` : soft delete trash, version history & rollback
- ``transfer_memories`` : inline upload/download, file migration & database backup

Since v0.17.0 every dashboard list is paginated and filtered by the backend, all forms carry
labels, database/SMTP forms show only the fields that apply, and the whole instance can be
exported/imported as engine-neutral JSON (SQLite <-> PostgreSQL <-> MySQL).

Since v0.16.0 the dashboard shows the memory graph as an interactive, dependency-free
3D view (drag/zoom/click) with server-side filters (search, category, tags, importance,
relation, focus + depth, limit).

Since v0.15.0 the application database (users, spaces, tokens, settings, audit)
can run on SQLite, PostgreSQL or MySQL, switched live from the dashboard
(``pip install 'brainmemory-mcp[postgres]'`` / ``[mysql]``).

Since v0.14.0 web mode ships a **dashboard** (``/``, hash routes ``/#/...``),
JWT login, two roles (superadmin/user), isolated **memory spaces**, dashboard-issued
API tokens for ``/sse`` (``--key`` removed), optional e-mail 2FA and auto-migrating
``app.db`` / ``system.db``. Every tool takes an optional ``space`` argument; stdio
runs as a local superadmin.

Since v0.11.7 ``transfer_memories`` supports keyset pagination (``limit`` +
``cursor`` + ``scope="memories"|"links"``) on ``op="export"`` so very large
graphs can be migrated between two independent servers (e.g. local stdio and
a remote HTTP/SSE deployment with no shared filesystem) in bounded-size
pages instead of one giant inline payload.

Since v0.11.9 ``scope="trash"`` extends that pagination to soft-deleted
memories: exact ``memory_trash`` snapshots (id, ``deleted_at``, embedded
memory/details/links) can be exported/imported page-by-page too, so a full
migration between two servers can include what is currently in the trash,
not just the live graph.

Since v0.12.0 ``search_memory`` and ``list_memories`` accept an optional
``content_chars`` parameter that truncates each memory's ``content`` to a
preview of that many characters (adding ``content_truncated`` /
``content_length`` flags), so listings/searches over large memories no longer
have to dump every full body — use ``recall_memories`` for the complete text.

Since v0.13.0 that optional ``content_chars`` preview is available on every
read/browse tool that returns memory bodies: ``recall_memories`` (memory +
included details), ``recall_related``, ``connect_memories``, ``memory_map``,
plus the ``list_trash`` / ``history`` ops of ``restore_memories`` (per-item
``content_chars``). Write tools and ``transfer_memories`` deliberately stay
full-fidelity so echoes and migrations are never truncated.

Since v0.13.1 those same tools also accept an optional ``content_offset`` (a
0-based start character, default 0) alongside ``content_chars`` (a length cap),
turning the preview into a movable window so callers can page through long
content (e.g. ``content_offset=200, content_chars=200`` returns characters
200..399). When ``content_offset`` > 0 the returned item also carries a
``content_offset`` field.

Runs over stdio by default (ideal for ``uvx brainmemory-mcp``); use ``--web``
to serve over HTTP + SSE. Memory is persisted locally under
``~/.brainmemory-mcp``.
"""

from __future__ import annotations

__version__ = "0.18.1"

from .memory import (
    Memory,
    MemoryDetail,
    MemoryLink,
    MemoryStore,
    default_data_dir,
)

__all__ = [
    "MemoryStore",
    "Memory",
    "MemoryDetail",
    "MemoryLink",
    "default_data_dir",
    "__version__",
]