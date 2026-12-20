"""Command-line interface for telegram-mcp."""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import sys
import webbrowser
from pathlib import Path

import uvicorn

from telegram_mcp import __version__
from telegram_mcp.clients import ALL_CLIENTS, connect_clients
from telegram_mcp.collectors import (
    CollectorError,
    FixtureCollector,
    TelegramReadOnlyService,
    authenticate_telegram_cli,
)
from telegram_mcp.config import ConfigurationError, load_config
from telegram_mcp.mcp_server import create_mcp_server
from telegram_mcp.storage import StateStore
from telegram_mcp.web_ui import create_ui_app

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _configure_logging(verbose: bool, *, to_stderr: bool = True) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    stream = sys.stderr if to_stderr else sys.stdout
    logging.basicConfig(
        level=level,
        stream=stream,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if not verbose:
        logging.getLogger("telethon").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)


def _cmd_init(args: argparse.Namespace) -> int:
    cwd = Path(args.dir).resolve()
    pairs = [
        (cwd / "config.example.yaml", cwd / "config.yaml"),
        (cwd / ".env.example", cwd / ".env"),
    ]
    for src, dst in pairs:
        if dst.exists():
            print(f"[skip] Already exists: {dst}")
            continue
        if not src.exists():
            print(f"[warn] Example template not found: {src}")
            continue
        shutil.copy2(src, dst)
        print(f"[ok]   Created: {dst}")

    print("\nNext steps:")
    print("1. Launch local setup UI: uv run telegram-mcp ui")
    print("   (enter TELEGRAM_API_ID / TELEGRAM_API_HASH and sign in to Telegram)")
    print("2. Connect your MCP client using the snippet shown in the UI.")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    # CRITICAL for stdio MCP: logs must go strictly to stderr, never stdout!
    _configure_logging(args.verbose, to_stderr=True)
    server = create_mcp_server(
        config_path=args.config,
        env_file=args.env_file,
        fixture_path=args.fixture,
    )
    server.run(transport="stdio")
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    _configure_logging(args.verbose, to_stderr=False)
    config = load_config(args.config, env_file=args.env_file, allow_missing=True)
    host = args.host or config.ui.host
    port = args.port or config.ui.port

    if host not in _LOOPBACK_HOSTS and not args.allow_non_loopback:
        raise ConfigurationError(
            f"Refusing to bind setup UI to non-loopback host '{host}'. "
            "Use 127.0.0.1 (recommended) or pass --allow-non-loopback explicitly."
        )

    app = create_ui_app(
        config_path=args.config,
        env_file=args.env_file,
        fixture_path=args.fixture,
    )
    url = f"http://{host}:{port}/"
    print(f"telegram-mcp local setup UI running at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(url)

    uvicorn.run(app, host=host, port=port, log_level="debug" if args.verbose else "warning")
    return 0


async def _cmd_auth_async(args: argparse.Namespace) -> int:
    config = load_config(args.config, env_file=args.env_file, allow_missing=True)
    info = await authenticate_telegram_cli(
        config,
        print_session_string=args.print_session_string,
    )
    display_user = info.get("username") or info.get("first_name") or info.get("id")
    print(f"Authenticated Telegram account: {display_user}")
    if info.get("session_path"):
        print(f"Session saved to: {info['session_path']}")
    if info.get("session_string"):
        print("\nTELEGRAM_SESSION_STRING (keep secret; store only in .env):")
        print(info["session_string"])
    return 0


async def _cmd_sync_async(args: argparse.Namespace) -> int:
    config = load_config(args.config, env_file=args.env_file, allow_missing=True)
    reader = FixtureCollector(args.fixture) if args.fixture else TelegramReadOnlyService(config)
    with StateStore(config.resolve_path(config.storage.sqlite_path)) as store:
        batches = await reader.collect(
            store,
            chats=args.chat or None,
            lookback_days=args.lookback_days,
        )
        summary = store.apply_batches(batches)

    print(f"Sources checked:   {summary.sources_checked}")
    print(
        f"Messages fetched:  {summary.messages_fetched} "
        f"(inserted={summary.messages_inserted}, updated={summary.messages_updated})"
    )
    print(f"Pending threads:   {summary.pending_threads_count}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config(args.config, env_file=args.env_file, allow_missing=True)
    db_path = config.resolve_path(config.storage.sqlite_path)
    print(f"Credentials set:   {config.telegram.has_credentials()}")
    if not db_path.exists():
        print(f"State database:    not created yet ({db_path})")
        return 0

    with StateStore(db_path) as store:
        sources = store.list_sources_status(chat_filter=args.chat)
        pending = store.get_pending_threads(chat_or_key=args.chat)

    print(f"State database:    {db_path}")
    print(f"Cached chats:      {len(sources)}")
    print(f"Pending threads:   {len(pending)}")
    for s in sources:
        print(
            f"  - {s['source_key']} ({s['channel_identifier']}): "
            f"posts={s['posts_count']}, comments={s['comments_count']}, "
            f"messages={s['direct_messages_count']}, "
            f"processed={s['processed_threads_count']}, "
            f"cursors=(ch:{s['channel_last_message_id']}, "
            f"disc:{s['discussion_last_message_id']}, "
            f"read:{s['last_read_message_id']})"
        )
    return 0


def _cmd_connect(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config).expanduser().resolve()
    project_dir = Path(args.project_dir).expanduser().resolve() if args.project_dir else cfg_path.parent
    selected = None if (not args.client or "all" in args.client) else args.client

    results = connect_clients(
        project_dir=project_dir,
        config_path=cfg_path,
        clients=selected,
        server_name=args.name,
        dry_run=args.dry_run,
        force=args.force,
    )
    for res in results:
        note = f" ({res.reason})" if res.reason else ""
        print(f"[{res.status:12}] {res.client:11} -> {res.config_path}{note}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telegram-mcp",
        description="Universal read-only Telegram MCP server with SQLite cursor memory and local setup UI.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_init = subparsers.add_parser("init", help="Create local config.yaml and .env from examples.")
    p_init.add_argument("--dir", default=".", help="Target directory.")

    p_serve = subparsers.add_parser("serve", help="Run the read-only Telegram MCP server over stdio.")
    p_serve.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_serve.add_argument("--env-file", default=".env", help="Path to .env file.")
    p_serve.add_argument(
        "--fixture", default=None, help="Serve synthetic fixture JSON instead of live Telegram."
    )
    p_serve.add_argument("--verbose", action="store_true", help="Enable debug logging to stderr.")

    p_ui = subparsers.add_parser("ui", help="Launch the local web setup UI (127.0.0.1).")
    p_ui.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_ui.add_argument("--env-file", default=".env", help="Path to .env file.")
    p_ui.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=None, help="Bind port (default: 8765).")
    p_ui.add_argument("--fixture", default=None, help="Run UI against synthetic fixture JSON.")
    p_ui.add_argument("--no-browser", action="store_true", help="Do not open browser automatically.")
    p_ui.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Explicitly allow binding outside 127.0.0.1 (not recommended).",
    )
    p_ui.add_argument("--verbose", action="store_true", help="Enable debug logging.")

    p_auth = subparsers.add_parser("auth", help="Authenticate Telegram Client API interactively in terminal.")
    p_auth.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_auth.add_argument("--env-file", default=".env", help="Path to .env file.")
    p_auth.add_argument(
        "--print-session-string",
        action="store_true",
        help="Print a StringSession for headless servers instead of saving a .session file.",
    )

    p_sync = subparsers.add_parser("sync", help="Run one on-demand incremental sync into local SQLite.")
    p_sync.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_sync.add_argument("--env-file", default=".env", help="Path to .env file.")
    p_sync.add_argument(
        "--chat",
        action="append",
        default=[],
        help="Channel or chat to sync (repeatable, e.g. --chat @channel1 --chat @channel2).",
    )
    p_sync.add_argument("--lookback-days", type=int, default=None, help="Override initial lookback days.")
    p_sync.add_argument("--fixture", default=None, help="Sync from a synthetic fixture JSON file.")
    p_sync.add_argument("--verbose", action="store_true", help="Enable debug logging.")

    p_status = subparsers.add_parser("status", help="Show local SQLite cursor memory and pending threads.")
    p_status.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_status.add_argument("--env-file", default=".env", help="Path to .env file.")
    p_status.add_argument("--chat", default=None, help="Filter status to a single cached chat.")

    p_connect = subparsers.add_parser(
        "connect",
        help="Register telegram-mcp in detected MCP clients (Codex, Antigravity, Claude Code, OpenCode).",
    )
    p_connect.add_argument("--config", default="config.yaml", help="Path to config YAML.")
    p_connect.add_argument(
        "--project-dir",
        default=None,
        help="Project directory containing .venv (defaults to config.yaml's folder).",
    )
    p_connect.add_argument(
        "--client",
        action="append",
        choices=["all", *ALL_CLIENTS],
        default=None,
        help="Client(s) to configure (default: auto-detect all installed clients).",
    )
    p_connect.add_argument("--name", default="telegram", help="MCP server name (default: telegram).")
    p_connect.add_argument("--dry-run", action="store_true", help="Preview changes without editing files.")
    p_connect.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing MCP entry with the same name.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "serve":
            return _cmd_serve(args)
        if args.command == "ui":
            return _cmd_ui(args)
        if args.command == "auth":
            _configure_logging(False, to_stderr=False)
            return asyncio.run(_cmd_auth_async(args))
        if args.command == "sync":
            _configure_logging(args.verbose, to_stderr=False)
            return asyncio.run(_cmd_sync_async(args))
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "connect":
            return _cmd_connect(args)
    except (ConfigurationError, CollectorError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
