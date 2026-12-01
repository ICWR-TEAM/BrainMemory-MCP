"""Memory spaces: isolated memory graphs and access resolution.

A *space* is an isolated memory graph. Each space owns its own
:class:`MemoryStore` (``memory.db``), so memories, links, details, trash,
history and the FTS index can never leak across spaces. The ``default`` space
is the legacy store at the data-dir root (pre-0.14 data keeps working).
"""

from __future__ import annotations

import contextvars
import shutil
import threading
from dataclasses import dataclass, field
from typing import Any

from .appdb import DEFAULT_SPACE_ID, AppDB
from .memory import MemoryStore


@dataclass
class Principal:
    """Who is calling: local stdio (superadmin bypass), a user, or an API token."""

    kind: str  # "local" | "token"
    user_id: str = ""
    # space_id -> "read" | "write"; None means every space with write access.
    spaces: dict[str, str] | None = None
    label: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


LOCAL = Principal(kind="local", label="stdio (superadmin bypass)")

current_principal: contextvars.ContextVar[Principal] = contextvars.ContextVar(
    "bm_principal", default=LOCAL
)
current_space_ref: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bm_space_ref", default=None
)
current_need_write: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "bm_need_write", default=False
)

READ_ONLY_TOOLS = {
    "recall_memories",
    "search_memory",
    "list_memories",
    "recall_related",
    "connect_memories",
    "memory_map",
    "summarize_memories",
    "export_graph_html",
}


class SpaceManager:
    def __init__(self, db: AppDB) -> None:
        self.db = db
        self._stores: dict[str, MemoryStore] = {}
        self._lock = threading.Lock()

    def store_for(self, space_id: str) -> MemoryStore:
        with self._lock:
            store = self._stores.get(space_id)
            if store is None:
                store = MemoryStore(data_dir=self.db.space_dir(space_id))
                self._stores[space_id] = store
            return store

    def drop(self, space_id: str) -> None:
        """Forget the cached store and delete the space's files (not default)."""
        if space_id == DEFAULT_SPACE_ID:
            raise ValueError("the default space cannot be deleted")
        with self._lock:
            self._stores.pop(space_id, None)
        shutil.rmtree(self.db.space_dir(space_id), ignore_errors=True)

    def resolve(
        self, principal: Principal, ref: str | None, need_write: bool
    ) -> MemoryStore:
        """Return the store a caller may use, or raise with a clear message."""
        if principal.spaces is None:
            space = self.db.find_space(ref or DEFAULT_SPACE_ID)
            if space is None:
                raise ValueError(f"unknown space: {ref!r}")
            return self.store_for(space["id"])

        allowed = principal.spaces
        if not allowed:
            raise PermissionError("this token has no spaces assigned")
        if ref is None:
            if len(allowed) != 1:
                names = [
                    s["name"] for s in (self.db.find_space(i) for i in allowed) if s is not None
                ]
                raise ValueError(
                    "this token can access several spaces; pass the `space` argument. "
                    f"Available: {', '.join(sorted(names))}"
                )
            space_id = next(iter(allowed))
        else:
            space = self.db.find_space(ref)
            if space is None or space["id"] not in allowed:
                raise PermissionError(f"this token has no access to space {ref!r}")
            space_id = space["id"]
        if need_write and allowed[space_id] != "write":
            raise PermissionError("this token is read-only for that space")
        return self.store_for(space_id)


class StoreProxy:
    """Looks like a MemoryStore; resolves the right space per call context."""

    def __init__(self, manager: SpaceManager) -> None:
        self._manager = manager

    def __getattr__(self, name: str) -> Any:
        store = self._manager.resolve(
            current_principal.get(), current_space_ref.get(), current_need_write.get()
        )
        return getattr(store, name)
