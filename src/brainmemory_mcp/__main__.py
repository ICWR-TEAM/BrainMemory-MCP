"""Command-line entry point for BrainMemory-MCP.

Two run modes are supported:

    # stdio (default) — for clients that launch the server as a subprocess,
    # e.g. an MCP config of:
    #   { "command": "uvx", "args": ["brainmemory-mcp"] }
    brainmemory-mcp
    python3 -m brainmemory_mcp

    # web (HTTP + SSE) — for remote / networked MCP clients
    brainmemory-mcp --web --host 0.0.0.0 --port 8765

    # web mode serves the dashboard at / (hash routes like /#/login) and MCP at /sse.
    # MCP clients authenticate with API tokens created in the dashboard (Access menu).
    # stdio needs no setup: it runs as a local superadmin with access to all spaces.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .memory import DATA_DIR_ENV, default_data_dir
from .server import run


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brainmemory-mcp",
        description=(
            "BrainMemory-MCP — Cognitive memory tools for AI agents, served over "
            "the Model Context Protocol. Runs over stdio by default (ideal for "
            "`uvx brainmemory-mcp`); use --web to serve over HTTP + SSE."
        ),
    )
    parser.add_argument(
        "--web",
        action="store_true",
        default=_env_flag("BRAINMEMORY_WEB"),
        help=(
            "Serve over HTTP + Server-Sent Events (SSE) instead of stdio. "
            "Uses --host/--port. Default: stdio."
        ),
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("BRAINMEMORY_HOST", "127.0.0.1"),
        help="Host/interface to bind in --web mode (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("BRAINMEMORY_PORT", "8765")),
        help="TCP port to listen on in --web mode (default: 8765).",
    )
    parser.add_argument(
        "--no-dashboard",
        action="store_true",
        default=_env_flag("BRAINMEMORY_NO_DASHBOARD"),
        help="In --web mode serve only the MCP endpoints (/sse), without the dashboard.",
    )
    parser.add_argument(
        "--reset-admin",
        action="store_true",
        help="Reset the superadmin password (printed once) and exit. Add --disable-2fa to clear 2FA.",
    )
    parser.add_argument("--disable-2fa", action="store_true", help="Used with --reset-admin.")
    parser.add_argument(
        "--migrate-status", action="store_true", help="Show database migration status and exit."
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help=(
            "Directory to store memories in. "
            f"Overrides ${DATA_DIR_ENV}. Default: {default_data_dir()}"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if any(a in {"--key", "--api-key"} or a.startswith(("--key=", "--api-key=")) for a in raw):
        print(
            "error: --key/--api-key was removed in v0.14.0. Create API tokens in the dashboard "
            "(Access menu) and send them as 'Authorization: Bearer <token>'.",
            file=sys.stderr,
        )
        return 2
    args = build_parser().parse_args(raw)
    if args.reset_admin or args.migrate_status:
        from pathlib import Path

        from .appdb import AppDB, migration_status

        base = Path(args.data_dir) if args.data_dir else default_data_dir()
        db = AppDB(base)
        if args.migrate_status:
            print(json.dumps(migration_status(base), indent=2))
        if args.reset_admin:
            password = db.reset_admin(disable_2fa=args.disable_2fa)
            print(f"superadmin 'admin' password reset to: {password}\n(change it at next login)")
        return 0
    try:
        run(
            web=args.web,
            host=args.host,
            port=args.port,
            data_dir=args.data_dir,
            dashboard=not args.no_dashboard,
        )
    except KeyboardInterrupt:  # pragma: no cover - interactive shutdown
        print("\nBrainMemory-MCP stopped.", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
