"""BrainMemory-MCP server.

Exposes Cognitive memory tools over the Model Context Protocol. Two transports
are supported, both built on the official ``mcp`` SDK (``FastMCP``):

- **stdio** (default): ideal for local MCP clients that launch the server as a
  subprocess, e.g. ``uvx brainmemory-mcp``.
- **HTTP + Server-Sent Events (SSE)**: enabled with ``--web`` for remote /
  networked MCP clients. Stream at ``/sse``, message POST at ``/messages/``.

Memory is modelled internally as a small **knowledge graph** (memories =
nodes, links = directed connections, details = attached facts) so recall can be
precise and multi-hop — while the tool vocabulary stays "memory"-oriented.

Since v0.10.0 the tool surface expands to **15 tools** (3 new additions):
- export_graph_html   : render full graph as standalone 3D interactive HTML
- restore_memories    : soft-delete safety net (trash, history, rollback, purge)
- transfer_memories   : export / import memories, details & links in JSON,
  with optional keyset pagination (limit/cursor/scope) for large graphs

Cognitive tools (15):
    - store_memories      : persist one or more memories (nodes)
    - recall_memories     : fetch one or more memories by id (+ optional
                            details / connections per memory)
    - search_memory       : ranked search (FTS5/BM25 + graph expansion)
    - list_memories       : list stored memories (most important first)
    - update_memories     : modify one or more memories
    - forget_memories     : soft delete one or more memories (snapshots to trash)
    - edit_details        : add / update / delete attached facts (mixed batch)
    - edit_links          : link / unlink memory connections (mixed batch)
    - recall_related      : multi-hop recall of memories connected to one memory
    - connect_memories    : shortest connection (path) between two memories
    - memory_map          : nodes + links map of the memory graph
    - summarize_memories  : summary statistics over the memory graph
    - export_graph_html   : render full graph as standalone interactive 3D HTML
    - restore_memories    : manage soft-deleted trash, history & rollback
    - transfer_memories   : inline upload/download, keyset-paginated large-graph
                            migration, file migration + backup
"""

from __future__ import annotations

import functools
import inspect
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .appdb import AppDB, utcnow
from .auth import sha256
from .memory import DEFAULT_RELATION, default_data_dir
from .spaces import (
    LOCAL,
    READ_ONLY_TOOLS,
    Principal,
    SpaceManager,
    StoreProxy,
    current_need_write,
    current_principal,
    current_space_ref,
)

_TEMPLATE_PATH = Path(__file__).parent / "templates" / "memory_graph.html"


def require_absolute_file_path(value: str, *, parameter: str) -> Path:
    """Validate a user-controlled file path without resolving dot segments."""
    if not value or not str(value).strip():
        raise ValueError(f"{parameter} is required")
    raw = str(value).strip()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{parameter} must be an absolute path")
    if any(part in {".", ".."} for part in raw.replace("\\", "/").split("/")):
        raise ValueError(f"{parameter} must not contain . or .. path segments")
    return path


def _apply_content_limit(
    memory: dict[str, Any],
    max_chars: int | None,
    offset: int | None = None,
) -> dict[str, Any]:
    """Optionally return a windowed slice of a memory dict's ``content``.

    ``offset`` (default 0) is the 0-based character position to start from, and
    ``max_chars`` (when a positive int) is how many characters to return from
    that position; without ``max_chars`` the slice runs to the end of the
    content. When the returned slice is not the whole content (because
    ``offset`` > 0 and/or the tail was cut), the memory gains flags so callers
    know it is a preview: ``content_truncated`` (True), ``content_length`` (the
    original, untruncated character count) and — only when ``offset`` > 0 —
    ``content_offset`` (the start position used). Use ``recall_memories`` for
    the full content. When both ``max_chars`` and ``offset`` are None (or leave
    the content whole), the memory is returned unchanged.
    """
    if max_chars is None and offset is None:
        return memory
    content = memory.get("content")
    if not isinstance(content, str):
        return memory
    total = len(content)

    try:
        start = int(offset) if offset is not None else 0
    except (TypeError, ValueError):
        start = 0
    start = max(start, 0)

    limit: int | None = None
    if max_chars is not None:
        try:
            limit = int(max_chars)
        except (TypeError, ValueError):
            limit = None
        if limit is not None and limit <= 0:
            limit = None

    # Nothing effective requested (from the start, no length cap).
    if start == 0 and limit is None:
        return memory

    end = total if limit is None else min(total, start + limit)
    sliced = content[start:end] if start < total else ""
    truncated = start > 0 or end < total
    if not truncated:
        return memory

    trimmed = dict(memory)
    trimmed["content"] = sliced
    trimmed["content_truncated"] = True
    trimmed["content_length"] = total
    if start > 0:
        trimmed["content_offset"] = start
    return trimmed


class TokenAuthMiddleware:
    """Authenticate MCP requests (/sse, /messages) with dashboard-issued API tokens.

    Sets the calling :class:`Principal` (allowed spaces + read/write) in a
    context variable that the tool layer reads.
    """

    def __init__(self, app: Any, db: AppDB) -> None:
        self.app = app
        self.db = db

    def _principal(self, supplied: str) -> Principal | None:
        row = self.db.one(
            "SELECT t.*, u.is_active, u.role AS urole FROM api_tokens t "
            "JOIN users u ON u.id=t.owner_id WHERE t.token_hash=?",
            (sha256(supplied),),
        )
        if row is None or row["revoked"] or not row["is_active"]:
            return None
        if row["expires_at"] and row["expires_at"] < time.time():
            return None
        grants = {
            r["space_id"]: r["access"]
            for r in self.db.query(
                "SELECT space_id, access FROM token_spaces WHERE token_id=?", (row["id"],)
            )
        }
        # A token never exceeds its owner's current membership.
        if row["urole"] != "superadmin":
            member = {
                r["space_id"]
                for r in self.db.query(
                    "SELECT space_id FROM space_members WHERE user_id=?", (row["owner_id"],)
                )
            }
            grants = {k: v for k, v in grants.items() if k in member}
        self.db.execute("UPDATE api_tokens SET last_used=? WHERE id=?", (utcnow(), row["id"]))
        return Principal(kind="token", user_id=row["owner_id"], spaces=grants, label=row["name"])

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, supplied = authorization.partition(" ")
        principal = (
            self._principal(supplied.strip())
            if separator == " " and scheme.lower() == "bearer"
            else None
        )
        if principal is not None:
            reset = current_principal.set(principal)
            try:
                await self.app(scope, receive, send)
            finally:
                current_principal.reset(reset)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return

        body = b'{"error":"unauthorized"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: str | None = None,
) -> FastMCP:
    """Create and configure the BrainMemory-MCP :class:`FastMCP` server."""

    from pathlib import Path as _Path

    app_db = AppDB(_Path(data_dir) if data_dir else default_data_dir())
    spaces = SpaceManager(app_db)
    store = StoreProxy(spaces)

    mcp = FastMCP(
        name="BrainMemory-MCP",
        instructions=(
            "Cognitive brain-memory for AI agents, modelled as a knowledge "
            "graph. Use these tools to persist durable memories across "
            "sessions, then recall/search them later. Store concise, "
            "self-contained facts; tag them and set an importance from 1 "
            "(trivial) to 5 (critical). Every write/fetch tool takes a LIST — "
            "acting on one item or many is the same call (a single item is "
            "just a list of one). Connect related memories with `edit_links` "
            "(op:'link') so you can later `recall_related` (multi-hop) or "
            "`connect_memories` (shortest path) for precise, contextual "
            "recall; attach or fix extra facts with `edit_details`. Search "
            "before storing to avoid duplicates."
        ),
        host=host,
        port=port,
    )

    # ----------------------------------------------------------------- tools #

    def tool(fn: Any) -> Any:
        """Register ``fn`` as an MCP tool with an extra optional ``space`` argument."""
        sig = inspect.signature(fn)
        extra = inspect.Parameter(
            "space",
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=None,
            annotation="str | None",
        )
        write = fn.__name__ not in READ_ONLY_TOOLS

        @functools.wraps(fn)
        def wrapper(*args: Any, space: str | None = None, **kwargs: Any) -> Any:
            t1 = current_space_ref.set(space)
            t2 = current_need_write.set(write)
            try:
                return fn(*args, **kwargs)
            finally:
                current_space_ref.reset(t1)
                current_need_write.reset(t2)

        wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]
            parameters=[*sig.parameters.values(), extra]
        )
        wrapper.__doc__ = (fn.__doc__ or "") + (
            "\n\n        space: Optional memory space (name or id). Required only when the"
            " API token can access several spaces; stdio defaults to 'default'.\n"
        )
        return mcp.tool()(wrapper)

    @tool
    def store_memories(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Persist one or more new memories in the brain.

        A single memory is just a list of one item.

        Args:
            items: List of memories to store. Each item is a dict with:
                ``content`` (required), ``category`` (default "general"),
                ``tags`` (optional list of keywords), ``importance``
                (1 trivial .. 5 critical, default 3).

        Returns:
            ``results`` has one entry per input item, in order, each with
            ``status`` ("stored" or "error") and, on success, the stored
            ``memory`` (including its generated ``id``).
        """
        results: list[dict[str, Any]] = []
        stored = 0
        for idx, item in enumerate(items):
            content = (item or {}).get("content")
            if not content or not str(content).strip():
                results.append({"index": idx, "status": "error", "error": "content is required"})
                continue
            try:
                mem = store.store(
                    content,
                    category=item.get("category", "general"),
                    tags=item.get("tags") or [],
                    importance=item.get("importance", 3),
                )
            except ValueError as exc:
                results.append({"index": idx, "status": "error", "error": str(exc)})
                continue
            results.append({"index": idx, "status": "stored", "memory": mem.to_dict()})
            stored += 1
        return {"status": "ok", "count": len(items), "stored": stored, "results": results}

    @tool
    def recall_memories(
        memory_ids: list[str],
        include_details: bool = False,
        include_links: bool = False,
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """Recall one or more memories by id.

        A single memory is just a list of one id. By default the response is
        lean (memory fields only); opt into the richer payload per memory with
        the include flags.

        Args:
            memory_ids: The ids returned when the memories were stored.
            include_details: Also include each memory's attached details
                (each with its ``id``, usable with `edit_details`).
            include_links: Also include each memory's connections
                (outgoing + incoming links).
            content_chars: Optional max characters of ``content`` to return per
                memory (and per included detail) — a length cap. When set
                (positive int), longer content is truncated to a preview and
                each affected item gains ``content_truncated`` (True) and
                ``content_length`` (the original length); call again without it
                for the full text. ``None`` (default) or a non-positive value
                applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning),
                applied to the memory and each included detail. Combine with
                ``content_chars`` to page through long content. When > 0 the
                affected item also gains ``content_offset`` in the output.

        Returns:
            ``memories`` has one entry per requested id, in order, each with
            ``status`` ("ok" or "not_found").
        """
        results: list[dict[str, Any]] = []
        for mid in memory_ids:
            mem = store.get(mid)
            if mem is None:
                results.append({"id": mid, "status": "not_found"})
                continue
            entry: dict[str, Any] = {
                "id": mid,
                "status": "ok",
                "memory": _apply_content_limit(mem.to_dict(), content_chars, content_offset),
            }
            if include_details:
                entry["details"] = [
                    _apply_content_limit(d.to_dict(), content_chars, content_offset)
                    for d in store.list_details(mid)
                ]
            if include_links:
                links = store.links_of(mid)
                entry["connections"] = {
                    "outgoing": [l.to_dict() for l in links["outgoing"]],
                    "incoming": [l.to_dict() for l in links["incoming"]],
                }
            results.append(entry)
        found = sum(1 for r in results if r["status"] == "ok")
        return {
            "status": "ok",
            "count": len(memory_ids),
            "found": found,
            "memories": results,
        }

    @tool
    def search_memory(
        query: str = "",
        category: str | None = None,
        tags: list[str] | None = None,
        min_importance: int | None = None,
        limit: int = 20,
        expand: bool = True,
        mode: str = "any",
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """Search memories like a search engine (ranked by relevance).

        Multi-word / long queries work: results are ranked by full-text
        relevance (BM25) blended with importance and recency — you do NOT need
        to reduce a question to a single keyword. Matching also covers any
        details attached to a memory. When ``expand`` is on, memories connected
        in the knowledge graph to a text hit are pulled in too, so related
        context surfaces even if it does not contain the query words.

        Args:
            query: Natural-language query or keywords (a full sentence is fine).
            category: Restrict to a single category.
            tags: Only memories containing ALL of these tags.
            min_importance: Only memories with importance >= this value (1..5).
            limit: Maximum number of results (default 20).
            expand: Also include graph-connected memories via spreading
                activation (default True).
            mode: "any" (match any term, default) or "all" (require every term).
            content_chars: Optional max characters of ``content`` to return per
                memory (a length cap). When set (positive int), longer content
                is truncated to a preview and each affected memory gains
                ``content_truncated`` (True) and ``content_length`` (the original
                length); use ``recall_memories`` for the full text. ``None``
                (default) or a non-positive value applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning).
                Combine with ``content_chars`` to page through long content
                (e.g. offset=200, content_chars=200 returns chars 200..399).
                When > 0 the memory also gains ``content_offset`` in the output.

        Returns:
            Ranked memories; each includes ``relevance`` (0..1), ``match_type``
            ("text" | "related" | "list"), ``matched_terms`` and ``distance``
            (hops from a text hit; 0 for direct hits).
        """
        results = store.search_scored(
            query=query or None,
            category=category,
            tags=tags or None,
            min_importance=min_importance,
            limit=limit,
            expand=expand,
            mode=mode,
        )
        results = [_apply_content_limit(m, content_chars, content_offset) for m in results]
        return {
            "status": "ok",
            "count": len(results),
            "memories": results,
        }

    @tool
    def list_memories(
        limit: int = 100,
        offset: int = 0,
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """List stored memories, most important and most recent first.

        Args:
            limit: Maximum number of memories to return (default 100).
            offset: Number of memories to skip (for pagination).
            content_chars: Optional max characters of ``content`` to return per
                memory (a length cap). When set (positive int), longer content
                is truncated to a preview and each affected memory gains
                ``content_truncated`` (True) and ``content_length`` (the original
                length); use ``recall_memories`` for the full text. ``None``
                (default) or a non-positive value applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning).
                Combine with ``content_chars`` to page through long content.
                When > 0 the memory also gains ``content_offset`` in the output.
        """
        results = store.list_all(limit=limit, offset=offset)
        memories = [
            _apply_content_limit(m.to_dict(), content_chars, content_offset) for m in results
        ]
        return {
            "status": "ok",
            "count": len(results),
            "memories": memories,
        }

    @tool
    def update_memories(updates: list[dict[str, Any]]) -> dict[str, Any]:
        """Update fields of one or more existing memories.

        A single memory is just a list of one item. Only supplied fields
        change.

        Args:
            updates: List of updates. Each item is a dict with:
                ``memory_id`` (required), and optionally ``content``,
                ``category``, ``tags`` (replacement list), ``importance``
                (1..5).

        Returns:
            ``results`` has one entry per input item, in order, each with
            ``status`` ("updated", "not_found" or "error") and, on success,
            the updated ``memory``.
        """
        results: list[dict[str, Any]] = []
        updated = 0
        for idx, item in enumerate(updates):
            memory_id = (item or {}).get("memory_id")
            if not memory_id:
                results.append({"index": idx, "status": "error", "error": "memory_id is required"})
                continue
            mem = store.update(
                memory_id,
                content=item.get("content"),
                category=item.get("category"),
                tags=item.get("tags"),
                importance=item.get("importance"),
            )
            if mem is None:
                results.append({"index": idx, "memory_id": memory_id, "status": "not_found"})
                continue
            results.append(
                {
                    "index": idx,
                    "memory_id": memory_id,
                    "status": "updated",
                    "memory": mem.to_dict(),
                }
            )
            updated += 1
        return {"status": "ok", "count": len(updates), "updated": updated, "results": results}

    @tool
    def forget_memories(memory_ids: list[str]) -> dict[str, Any]:
        """Forget (soft delete) one or more memories by id.

        A single memory is just a list of one id. Each memory, its details, and
        its links are safely snapshotted into the trash (``memory_trash``)
        before removal, allowing recovery with `restore_memories`.

        Args:
            memory_ids: The ids of the memories to delete.

        Returns:
            ``results`` has one entry per input id, in order, each with
            ``status`` ("forgotten" or "not_found").
        """
        results: list[dict[str, Any]] = []
        removed = 0
        for memory_id in memory_ids:
            ok = store.forget(memory_id)
            results.append({"memory_id": memory_id, "status": "forgotten" if ok else "not_found"})
            if ok:
                removed += 1
        return {
            "status": "ok",
            "count": len(memory_ids),
            "removed": removed,
            "results": results,
        }

    @tool
    def edit_details(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Add, update, or delete extra facts (details) attached to memories.

        One call can mix operations across different memories. Each item's
        ``op`` selects the operation:

        - ``{"op": "add",    "memory_id": <id>, "content": <fact>}`` —
          attach a new detail; the result carries its ``detail`` (with ``id``).
        - ``{"op": "update", "detail_id": <id>, "content": <new fact>}`` —
          rewrite an existing detail's content.
        - ``{"op": "delete", "detail_id": <id>}`` — remove a single detail.

        Detail ids are returned by the "add" op and by
        `recall_memories(include_details=True)`.

        Args:
            items: List of operations (see shapes above).

        Returns:
            ``results`` has one entry per input item, in order, each with
            ``status`` ("added" / "updated" / "deleted", "not_found" or
            "error").
        """
        results: list[dict[str, Any]] = []
        applied = 0
        for idx, item in enumerate(items):
            op = str((item or {}).get("op", "")).strip().lower()
            if op == "add":
                memory_id = item.get("memory_id")
                content = item.get("content")
                if not memory_id or not content or not str(content).strip():
                    results.append(
                        {
                            "index": idx,
                            "op": "add",
                            "status": "error",
                            "error": "add requires memory_id and content",
                        }
                    )
                    continue
                detail = store.add_detail(memory_id, content)
                if detail is None:
                    results.append(
                        {
                            "index": idx,
                            "op": "add",
                            "memory_id": memory_id,
                            "status": "not_found",
                        }
                    )
                    continue
                results.append(
                    {
                        "index": idx,
                        "op": "add",
                        "status": "added",
                        "detail": detail.to_dict(),
                    }
                )
                applied += 1
            elif op == "update":
                detail_id = item.get("detail_id")
                content = item.get("content")
                if not detail_id or not content or not str(content).strip():
                    results.append(
                        {
                            "index": idx,
                            "op": "update",
                            "status": "error",
                            "error": "update requires detail_id and content",
                        }
                    )
                    continue
                detail = store.update_detail(detail_id, content)
                if detail is None:
                    results.append(
                        {
                            "index": idx,
                            "op": "update",
                            "detail_id": detail_id,
                            "status": "not_found",
                        }
                    )
                    continue
                results.append(
                    {
                        "index": idx,
                        "op": "update",
                        "status": "updated",
                        "detail": detail.to_dict(),
                    }
                )
                applied += 1
            elif op == "delete":
                detail_id = item.get("detail_id")
                if not detail_id:
                    results.append(
                        {
                            "index": idx,
                            "op": "delete",
                            "status": "error",
                            "error": "delete requires detail_id",
                        }
                    )
                    continue
                ok = store.delete_detail(detail_id)
                results.append(
                    {
                        "index": idx,
                        "op": "delete",
                        "detail_id": detail_id,
                        "status": "deleted" if ok else "not_found",
                    }
                )
                if ok:
                    applied += 1
            else:
                results.append(
                    {
                        "index": idx,
                        "status": "error",
                        "error": "op must be one of: add, update, delete",
                    }
                )
        return {"status": "ok", "count": len(items), "applied": applied, "results": results}

    @tool
    def edit_links(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Create or remove directed connections (links) between memories.

        One call can mix operations. Each item's ``op`` selects the operation:

        - ``{"op": "link", "from_id": <id>, "to_id": <id>,
          "relation": <str, default "related_to">, "weight": <float, default
          1.0>}`` — connect two memories. Re-linking the same
          from/to/relation updates the weight (upsert). Relations are free
          text, e.g. "related_to", "caused_by", "part_of", "depends_on".
        - ``{"op": "unlink", "from_id": <id>, "to_id": <id>,
          "relation": <optional>}`` — remove the connection(s) between two
          memories; if ``relation`` is omitted, every connection between the
          pair is removed.

        Building connections powers `recall_related` (multi-hop),
        `connect_memories` (shortest path), `memory_map`, and the graph
        expansion in `search_memory`.

        Args:
            items: List of operations (see shapes above).

        Returns:
            ``results`` has one entry per input item, in order, each with
            ``status`` ("linked" / "unlinked", "not_found" or "error"); the
            "unlink" results include ``removed`` (number of connections
            removed).
        """
        results: list[dict[str, Any]] = []
        applied = 0
        for idx, item in enumerate(items):
            op = str((item or {}).get("op", "")).strip().lower()
            from_id = (item or {}).get("from_id")
            to_id = (item or {}).get("to_id")
            if op == "link":
                if not from_id or not to_id:
                    results.append(
                        {
                            "index": idx,
                            "op": "link",
                            "status": "error",
                            "error": "link requires from_id and to_id",
                        }
                    )
                    continue
                try:
                    link = store.link(
                        from_id,
                        to_id,
                        relation=item.get("relation", DEFAULT_RELATION),
                        weight=item.get("weight", 1.0),
                    )
                except ValueError as exc:
                    results.append(
                        {
                            "index": idx,
                            "op": "link",
                            "from_id": from_id,
                            "to_id": to_id,
                            "status": "error",
                            "error": str(exc),
                        }
                    )
                    continue
                if link is None:
                    results.append(
                        {
                            "index": idx,
                            "op": "link",
                            "from_id": from_id,
                            "to_id": to_id,
                            "status": "not_found",
                        }
                    )
                    continue
                results.append(
                    {
                        "index": idx,
                        "op": "link",
                        "status": "linked",
                        "connection": link.to_dict(),
                    }
                )
                applied += 1
            elif op == "unlink":
                if not from_id or not to_id:
                    results.append(
                        {
                            "index": idx,
                            "op": "unlink",
                            "status": "error",
                            "error": "unlink requires from_id and to_id",
                        }
                    )
                    continue
                removed = store.unlink(from_id, to_id, relation=item.get("relation"))
                results.append(
                    {
                        "index": idx,
                        "op": "unlink",
                        "from_id": from_id,
                        "to_id": to_id,
                        "status": "unlinked" if removed else "not_found",
                        "removed": removed,
                    }
                )
                if removed:
                    applied += 1
            else:
                results.append(
                    {
                        "index": idx,
                        "status": "error",
                        "error": "op must be one of: link, unlink",
                    }
                )
        return {"status": "ok", "count": len(items), "applied": applied, "results": results}

    @tool
    def recall_related(
        memory_id: str,
        depth: int = 1,
        relation: str | None = None,
        limit: int = 50,
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """Recall memories connected to a memory, up to ``depth`` hops away.

        This is the precise, graph-aware recall: instead of matching words, it
        walks the connections built with `edit_links`.

        Args:
            memory_id: The memory to start from.
            depth: How many hops to traverse (1 = direct neighbours). Default 1.
            relation: Only traverse connections of this relation type (optional).
            limit: Maximum number of related memories to return (default 50).
            content_chars: Optional max characters of ``content`` to return per
                memory (root + related) — a length cap. When set (positive int),
                longer content is truncated to a preview and each affected memory
                gains ``content_truncated`` (True) and ``content_length`` (the
                original length); use ``recall_memories`` for the full text.
                ``None`` (default) or a non-positive value applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning).
                Combine with ``content_chars`` to page through long content.
                When > 0 the affected memory also gains ``content_offset``.
        """
        result = store.recall_related(memory_id, depth=depth, relation=relation, limit=limit)
        if result is None:
            return {"status": "not_found", "memory_id": memory_id}
        if "root" in result:
            result["root"] = _apply_content_limit(result["root"], content_chars, content_offset)
        if "related" in result:
            result["related"] = [
                _apply_content_limit(m, content_chars, content_offset) for m in result["related"]
            ]
        return {"status": "ok", **result}

    @tool
    def connect_memories(
        from_id: str,
        to_id: str,
        max_depth: int = 6,
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """Find the shortest connection (path) between two memories.

        Explains *how* two memories relate by returning the chain of memories and
        links that connect them.

        Args:
            from_id: Source memory id.
            to_id: Target memory id.
            max_depth: Maximum path length to search (default 6).
            content_chars: Optional max characters of ``content`` to return per
                memory on the path — a length cap. When set (positive int),
                longer content is truncated to a preview and each affected memory
                gains ``content_truncated`` (True) and ``content_length`` (the
                original length); use ``recall_memories`` for the full text.
                ``None`` (default) or a non-positive value applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning).
                Combine with ``content_chars`` to page through long content.
                When > 0 the affected memory also gains ``content_offset``.
        """
        result = store.connect_memories(from_id, to_id, max_depth=max_depth)
        if result is None:
            return {"status": "not_found", "from_id": from_id, "to_id": to_id}
        if result.get("path"):
            result["path"] = [
                _apply_content_limit(m, content_chars, content_offset) for m in result["path"]
            ]
        return {"status": "ok", **result}

    @tool
    def memory_map(
        memory_id: str | None = None,
        depth: int = 2,
        limit: int = 100,
        content_chars: int | None = None,
        content_offset: int | None = None,
    ) -> dict[str, Any]:
        """Return a map (nodes + links) of the memory graph.

        Args:
            memory_id: If given, map the neighbourhood around this memory;
                otherwise map the whole graph (capped by ``limit``).
            depth: Hops to include around ``memory_id`` (default 2).
            limit: Maximum number of nodes to include (default 100).
            content_chars: Optional max characters of ``content`` to return per
                node — a length cap. When set (positive int), longer content is
                truncated to a preview and each affected node gains
                ``content_truncated`` (True) and ``content_length`` (the original
                length); use ``recall_memories`` for the full text. ``None``
                (default) or a non-positive value applies no length cap.
            content_offset: Optional 0-based character position to start the
                ``content`` preview from (default 0 = from the beginning).
                Combine with ``content_chars`` to page through long content.
                When > 0 the affected node also gains ``content_offset``.
        """
        result = store.memory_map(memory_id, depth=depth, limit=limit)
        if result.get("nodes"):
            result["nodes"] = [
                _apply_content_limit(n, content_chars, content_offset) for n in result["nodes"]
            ]
        return {"status": "ok", **result}

    @tool
    def summarize_memories() -> dict[str, Any]:
        """Summarize the brain memory: totals, categories, top tags, connections."""
        return {"status": "ok", "summary": store.stats()}

    # -- new tools (v0.10.0) ------------------------------------------------ #

    @tool
    def export_graph_html(
        output_path: str,
        category: str | None = None,
        tags: list[str] | None = None,
        label_length: int = 80,
    ) -> dict[str, Any]:
        """Render the complete knowledge graph into a 3D interactive HTML file.

        Args:
            output_path: Absolute destination file path. Relative paths and paths
                containing ``.`` or ``..`` segments are rejected.
            category: Optional category filter.
            tags: Optional tags filter (all must match).
            label_length: Max characters for node labels in graph.
        """
        import json

        try:
            out_file = require_absolute_file_path(output_path, parameter="output_path")
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not _TEMPLATE_PATH.exists():
            return {"status": "error", "error": f"template file missing at {_TEMPLATE_PATH}"}

        template = _TEMPLATE_PATH.read_text(encoding="utf-8")
        graph_data = store.export_graph(category=category, tags=tags, label_length=label_length)
        rendered = template.replace(
            "/*__GRAPH_DATA__*/", json.dumps(graph_data, ensure_ascii=False)
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(rendered, encoding="utf-8")
        return {
            "status": "ok",
            "output_path": str(out_file),
            "nodes_count": len(graph_data["nodes"]),
            "links_count": len(graph_data["links"]),
            "bytes": len(rendered.encode("utf-8")),
        }

    @tool
    def restore_memories(items: list[dict[str, Any]]) -> dict[str, Any]:
        """Soft delete safety net: manage trashed memories, history & rollback.

        Each item in ``items`` is a dict with an ``op`` field selecting the
        action:

        - ``{"op": "list_trash", "limit": 50, "content_chars": 200,
          "content_offset": 0}`` — list trashed (forgotten) memories. Optional
          ``content_chars`` (positive int) caps each trashed memory's
          ``content`` preview length and optional ``content_offset`` (0-based)
          starts it at a given character (adding ``content_truncated`` /
          ``content_length`` / ``content_offset``) to save tokens.
        - ``{"op": "restore", "memory_id": <id>}`` — bring a trashed memory
          back, including its details and valid connections.
        - ``{"op": "purge_trash", "memory_ids": [<id>...], "older_than_days": 30}``
          — permanently remove entries from the trash (irreversible).
        - ``{"op": "history", "memory_id": <id>, "limit": 20,
          "content_chars": 200, "content_offset": 0}`` — view past versions of
          a memory. Optional ``content_chars`` / ``content_offset`` window each
          version's ``content`` preview the same way as ``list_trash``.
        - ``{"op": "rollback", "memory_id": <id>, "version_id": <ver_id>}`` —
          revert a memory to a historical version.

        Args:
            items: List of mixed operations (see shapes above).

        Returns:
            ``results`` list with per-item status and results.
        """
        results: list[dict[str, Any]] = []
        applied = 0
        for idx, item in enumerate(items):
            op = str((item or {}).get("op", "")).strip().lower()
            if op == "list_trash":
                limit = item.get("limit", 50)
                trash = store.list_trash(limit=limit)
                cc = item.get("content_chars")
                co = item.get("content_offset")
                if cc is not None or co is not None:
                    for row in trash:
                        if isinstance(row.get("memory"), dict):
                            row["memory"] = _apply_content_limit(row["memory"], cc, co)
                results.append(
                    {
                        "index": idx,
                        "op": "list_trash",
                        "status": "ok",
                        "count": len(trash),
                        "trash": trash,
                    }
                )
                applied += 1
            elif op == "restore":
                mid = item.get("memory_id")
                if not mid:
                    results.append(
                        {
                            "index": idx,
                            "op": "restore",
                            "status": "error",
                            "error": "memory_id is required",
                        }
                    )
                    continue
                res = store.restore(mid)
                if res is None:
                    results.append(
                        {
                            "index": idx,
                            "op": "restore",
                            "memory_id": mid,
                            "status": "not_found",
                        }
                    )
                    continue
                results.append({"index": idx, "op": "restore", "memory_id": mid, **res})
                if res.get("status") == "restored":
                    applied += 1
            elif op == "purge_trash":
                mids = item.get("memory_ids")
                older_than = item.get("older_than_days")
                purged = store.purge_trash(memory_ids=mids, older_than_days=older_than)
                results.append(
                    {
                        "index": idx,
                        "op": "purge_trash",
                        "status": "ok",
                        "purged": purged,
                    }
                )
                applied += 1
            elif op == "history":
                mid = item.get("memory_id")
                if not mid:
                    results.append(
                        {
                            "index": idx,
                            "op": "history",
                            "status": "error",
                            "error": "memory_id is required",
                        }
                    )
                    continue
                hist = store.history_of(mid, limit=item.get("limit", 20))
                cc = item.get("content_chars")
                co = item.get("content_offset")
                if cc is not None or co is not None:
                    for ver in hist:
                        if isinstance(ver.get("memory"), dict):
                            ver["memory"] = _apply_content_limit(ver["memory"], cc, co)
                results.append(
                    {
                        "index": idx,
                        "op": "history",
                        "memory_id": mid,
                        "status": "ok",
                        "count": len(hist),
                        "history": hist,
                    }
                )
                applied += 1
            elif op == "rollback":
                mid = item.get("memory_id")
                vid = item.get("version_id")
                if not mid or not vid:
                    results.append(
                        {
                            "index": idx,
                            "op": "rollback",
                            "status": "error",
                            "error": "memory_id and version_id are required",
                        }
                    )
                    continue
                mem = store.rollback(mid, vid)
                if mem is None:
                    results.append(
                        {
                            "index": idx,
                            "op": "rollback",
                            "memory_id": mid,
                            "version_id": vid,
                            "status": "not_found",
                        }
                    )
                    continue
                results.append(
                    {
                        "index": idx,
                        "op": "rollback",
                        "memory_id": mid,
                        "status": "rolled_back",
                        "memory": mem.to_dict(),
                    }
                )
                applied += 1
            else:
                results.append(
                    {
                        "index": idx,
                        "status": "error",
                        "error": "op must be one of: list_trash, restore, purge_trash, history, rollback",
                    }
                )
        return {"status": "ok", "count": len(items), "applied": applied, "results": results}

    @tool
    def transfer_memories(
        op: str,
        data: dict[str, Any] | None = None,
        input_path: str | None = None,
        output_path: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        on_conflict: str = "skip",
        scope: str = "all",
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Upload/download graph data or use server-local migration files.

        Inline ``data`` is transport-safe: an export can be downloaded in the
        MCP result and passed directly to an HTTP/SSE server for import. Paths
        remain available for same-host workflows and database backups.

        For large graphs moving between two independent servers that share no
        filesystem (e.g. local stdio <-> remote HTTP/SSE), a single ``export``
        can be too big for the calling agent's context. Pass ``limit`` (and
        ``scope="memories"`` or ``scope="links"``) to page through the graph
        instead: each call returns at most ``limit`` rows plus ``has_more`` /
        ``next_cursor``; keep calling with the returned ``cursor`` until
        ``has_more`` is ``false``, feeding each page's ``data`` straight into
        an ``import`` call on the destination. Page through every
        ``scope="memories"`` batch first, then ``scope="links"`` — importing
        a link before both its endpoint memories exist just skips it
        (reported in ``links_skipped``), it never corrupts data.

        Args:
            op: Operation to perform: ``export``, ``import``, or ``backup``.
            data: Migration object uploaded directly for import.
            input_path: Optional server-local absolute JSON path for import.
            output_path: Optional server-local absolute JSON path for export.
            category: Optional category filter for export.
            tags: Optional tags filter for export (all must match).
            on_conflict: Import handling: ``skip`` (default) or ``overwrite``.
            scope: Export scope: ``"all"`` (default), ``"memories"``,
                ``"links"``, or ``"trash"``. ``limit``/``cursor`` pagination
                requires a single scope (not ``"all"``).
            limit: Max rows to export in this call (enables pagination).
            cursor: Opaque cursor from a previous export's ``next_cursor``.
        """
        import json

        op_norm = str(op or "").strip().lower()
        if op_norm == "export":
            try:
                if str(scope or "all").strip().lower() == "trash":
                    if category or tags:
                        raise ValueError("category/tags filters are not supported for scope='trash'")
                    payload = store.export_trash(limit=limit, cursor=cursor)
                else:
                    payload = store.export_data(
                        category=category, tags=tags, scope=scope, limit=limit, cursor=cursor
                    )
            except ValueError as exc:
                return {"status": "error", "error": str(exc)}
            pagination = payload["pagination"]
            result: dict[str, Any] = {
                "status": "ok",
                "op": "export",
                "scope": payload["scope"],
                "counts": payload["counts"],
                "has_more": pagination["has_more"],
                "next_cursor": pagination["next_cursor"],
                "data": payload,
            }
            if output_path:
                try:
                    target = require_absolute_file_path(output_path, parameter="output_path")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except (ValueError, OSError) as exc:
                    return {"status": "error", "error": str(exc)}
                result.update(output_path=str(target), bytes=target.stat().st_size)
            return result
        if op_norm == "import":
            if data is not None and input_path:
                return {
                    "status": "error",
                    "error": "provide either data or input_path, not both",
                }
            source: Path | None = None
            try:
                if data is None:
                    source = require_absolute_file_path(
                        input_path or "", parameter="input_path or data"
                    )
                    data = json.loads(source.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise TypeError("data must be a migration JSON object")
                if data.get("scope") == "trash" or "trash" in data:
                    summary = store.import_trash(data, on_conflict=on_conflict)
                else:
                    summary = store.import_data(data, on_conflict=on_conflict)
            except (TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
                return {"status": "error", "error": str(exc)}
            result = {"status": "ok", "op": "import", "source": "upload", **summary}
            if source is not None:
                result.update(source="file", input_path=str(source))
            return result
        if op_norm == "backup":
            path = store.backup_now()
            return {"status": "ok", "op": "backup", "backup_path": str(path)}
        return {
            "status": "error",
            "error": "op must be one of: export, import, backup",
        }

    # ------------------------------------------------------------- resources #

    @mcp.resource("brainmemory://stats")
    def stats_resource() -> str:
        """Live summary statistics of the stored memories (JSON)."""
        import json

        return json.dumps(store.stats(), indent=2)

    @mcp.resource("brainmemory://graph")
    def graph_resource() -> str:
        """Live map of the memory graph: nodes + links (JSON)."""
        import json

        return json.dumps(store.memory_map(), indent=2)

    mcp.app_db = app_db  # type: ignore[attr-defined]
    mcp.spaces = spaces  # type: ignore[attr-defined]
    return mcp


def build_web_app(server: FastMCP) -> Any:
    """One ASGI app: dashboard + API at ``/``, MCP (token-protected) at /sse."""
    from .dashboard import build_app

    db: AppDB = server.app_db  # type: ignore[attr-defined]
    dashboard = build_app(db, server.spaces)  # type: ignore[attr-defined]
    mcp_app = TokenAuthMiddleware(server.sse_app(), db)

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await mcp_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/sse" or path.startswith(("/sse/", "/messages")):
            await mcp_app(scope, receive, send)
        else:
            await dashboard(scope, receive, send)

    return app


def run(
    *,
    web: bool = False,
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: str | None = None,
    dashboard: bool = True,
) -> None:
    """Create the server and run it.

    Args:
        web: When ``True``, serve over HTTP + SSE (+ the dashboard). Otherwise
            use stdio, which runs as a local superadmin (no auth, all spaces).
        host: Interface to bind in web mode.
        port: TCP port to listen on in web mode.
        data_dir: Directory to persist memories in.
        dashboard: Serve the dashboard/API in web mode (``--no-dashboard`` off).
    """
    server = create_server(host=host, port=port, data_dir=data_dir)
    resolved_dir = data_dir or str(default_data_dir())
    db: AppDB = server.app_db  # type: ignore[attr-defined]

    # Apply the configured log level before anything starts logging.
    level_name = (db.system.get("log_level") or "info").strip().lower()
    if level_name not in {"critical", "error", "warning", "info", "debug", "notset"}:
        level_name = "info"
    logging.getLogger().setLevel(getattr(logging, level_name.upper(), logging.INFO))
    logging.getLogger("uvicorn").setLevel(getattr(logging, level_name.upper(), logging.INFO))

    if web:
        import uvicorn

        generated = db.ensure_admin_password()
        print(
            f"BrainMemory-MCP (web) on http://{host}:{port}\n"
            f"  dashboard        : http://{host}:{port}/  (hash routes, e.g. /#/login)\n"
            f"  MCP (SSE)        : http://{host}:{port}/sse  (Bearer API token from the dashboard)\n"
            f"  data directory   : {resolved_dir}",
            flush=True,
        )
        if generated:
            print(
                "  FIRST RUN - superadmin account created:\n"
                f"    username: admin\n    password: {generated}\n"
                "    (shown once; you must change it at first login)",
                flush=True,
            )
        if dashboard:
            app = build_web_app(server)
        else:
            app = TokenAuthMiddleware(server.sse_app(), db)
        uvicorn.run(
            app, host=host, port=port, log_level=level_name,
            proxy_headers=True,
            forwarded_allow_ips=os.environ.get("BRAINMEMORY_TRUSTED_PROXIES", "127.0.0.1,::1"),
        )
    else:
        # stdio mode: stdout is reserved for the MCP protocol, so log to stderr.
        current_principal.set(LOCAL)
        print(
            f"BrainMemory-MCP (stdio, local superadmin) ready.\n"
            f"  memory directory : {resolved_dir}",
            file=sys.stderr,
            flush=True,
        )
        server.run(transport="stdio")
