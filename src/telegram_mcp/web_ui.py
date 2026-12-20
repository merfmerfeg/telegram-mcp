"""Localhost-only Web Setup UI for Telegram API credentials, login, defaults, and cursor cache."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from telegram_mcp import __version__
from telegram_mcp.collectors import (
    CollectorError,
    TelegramWebAuthManager,
)
from telegram_mcp.config import (
    AppConfig,
    ConfigurationError,
    load_config,
    save_config,
    update_env_file,
)
from telegram_mcp.storage import StateStore

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_loopback_origin(origin: str) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def build_mcp_client_snippets(project_dir: Path, config_path: Path) -> dict[str, str]:
    """Generate copy-paste MCP client snippets for Codex, Antigravity/Claude/Cursor, Claude Code, and OpenCode."""
    proj_posix = project_dir.resolve().as_posix()
    cfg_posix = config_path.resolve().as_posix()

    codex_toml = (
        "[mcp_servers.telegram]\n"
        'command = "uv"\n'
        f'args = ["--directory", "{proj_posix}", "run", "telegram-mcp", "serve", "--config", "{cfg_posix}"]\n'
    )

    json_snippet = json.dumps(
        {
            "mcpServers": {
                "telegram": {
                    "command": "uv",
                    "args": [
                        "--directory",
                        proj_posix,
                        "run",
                        "telegram-mcp",
                        "serve",
                        "--config",
                        cfg_posix,
                    ],
                }
            }
        },
        indent=2,
    )

    claude_cli = (
        f'claude mcp add --scope user telegram -- uv --directory "{proj_posix}" '
        f'run telegram-mcp serve --config "{cfg_posix}"'
    )

    opencode_cli = (
        f'opencode mcp add --global telegram -- uv --directory "{proj_posix}" '
        f'run telegram-mcp serve --config "{cfg_posix}"'
    )

    return {
        "codex_toml": codex_toml,
        "mcp_json": json_snippet,
        "claude_code_cli": claude_cli,
        "opencode_cli": opencode_cli,
    }


def create_ui_app(
    config_path: str | Path = "config.yaml",
    env_file: str | Path = ".env",
    fixture_path: str | Path | None = None,
    *,
    auth_manager: TelegramWebAuthManager | None = None,
) -> Starlette:
    """Create the Starlette ASGI app for the local setup UI."""
    cfg_path = Path(config_path).expanduser().resolve()
    env_path = Path(env_file)
    if not env_path.is_absolute():
        env_path = (cfg_path.parent / env_path).resolve()
    project_dir = cfg_path.parent
    fixture = Path(fixture_path).expanduser().resolve() if fixture_path else None

    csrf_token = secrets.token_urlsafe(24)
    web_auth = auth_manager or TelegramWebAuthManager()

    def _load() -> AppConfig:
        return load_config(cfg_path, env_file=env_path, allow_missing=True)

    def _verify_csrf(request: Request) -> JSONResponse | None:
        origin = request.headers.get("origin", "")
        if not _is_loopback_origin(origin):
            return JSONResponse({"error": "Blocked non-loopback Origin."}, status_code=403)
        provided = request.headers.get("x-csrf-token", "")
        if not secrets.compare_digest(provided, csrf_token):
            return JSONResponse({"error": "Missing or invalid CSRF token."}, status_code=403)
        return None

    async def index(_: Request) -> HTMLResponse:
        html = _render_html(csrf_token=csrf_token, version=__version__)
        return HTMLResponse(
            html,
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
            },
        )

    async def api_state(_: Request) -> JSONResponse:
        config = _load()
        auth_status = (
            {
                "has_credentials": config.telegram.has_credentials(),
                "api_id": config.telegram.get_api_id_display(),
                "api_hash_set": config.telegram.has_credentials(),
                "session_mode": "fixture",
                "session_exists": True,
                "authorized": True,
                "account": {"first_name": "Synthetic Fixture", "username": "fixture"},
                "login_step": "idle",
            }
            if fixture
            else await web_auth.get_status(config)
        )

        db_path = config.resolve_path(config.storage.sqlite_path)
        cached_chats: list[dict[str, Any]] = []
        pending_count = 0
        if db_path.exists():
            with StateStore(db_path) as store:
                cached_chats = store.list_sources_status()
                pending_count = len(store.get_pending_threads())

        return JSONResponse(
            {
                "version": __version__,
                "mode": "fixture" if fixture else "telegram",
                "config_path": str(cfg_path),
                "env_path": str(env_path),
                "auth": auth_status,
                "settings": {
                    "initial_lookback_days": config.telegram.initial_lookback_days,
                    "include_discussion_comments": config.telegram.include_discussion_comments,
                    "request_delay_seconds": config.telegram.request_delay_seconds,
                    "max_posts_per_run": config.telegram.max_posts_per_run,
                },
                "cache": {
                    "sqlite_path": str(db_path),
                    "pending_threads_count": pending_count,
                    "cached_chats": cached_chats,
                },
                "snippets": build_mcp_client_snippets(project_dir=project_dir, config_path=cfg_path),
            }
        )

    async def api_save_credentials(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        api_id_raw = str(body.get("api_id") or "").strip()
        api_hash_raw = str(body.get("api_hash") or "").strip()

        config = _load()
        if not api_id_raw:
            return JSONResponse({"error": "TELEGRAM_API_ID is required."}, status_code=400)
        try:
            int(api_id_raw)
        except ValueError:
            return JSONResponse({"error": "TELEGRAM_API_ID must be an integer."}, status_code=400)

        updates: dict[str, str] = {config.telegram.api_id_env: api_id_raw}
        if api_hash_raw:
            updates[config.telegram.api_hash_env] = api_hash_raw
        elif not config.telegram.has_credentials():
            return JSONResponse({"error": "TELEGRAM_API_HASH is required."}, status_code=400)

        update_env_file(env_path, updates)
        if not cfg_path.exists():
            save_config(config, cfg_path)
        return JSONResponse({"ok": True, "env_path": str(env_path)})

    async def api_auth_send_code(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        phone = str(body.get("phone") or "").strip()
        config = _load()
        try:
            res = await web_auth.send_code(config, phone)
            return JSONResponse(res)
        except (ConfigurationError, CollectorError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_auth_verify_code(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        code = str(body.get("code") or "").strip()
        try:
            res = await web_auth.verify_code(code)
            return JSONResponse(res)
        except CollectorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_auth_verify_password(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        password = str(body.get("password") or "")
        try:
            res = await web_auth.verify_password(password)
            return JSONResponse(res)
        except CollectorError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_auth_logout(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        config = _load()
        await web_auth.clear_local_session(config)
        return JSONResponse({"ok": True})

    async def api_save_settings(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        config = _load()
        try:
            if "initial_lookback_days" in body:
                config.telegram.initial_lookback_days = max(1, int(body["initial_lookback_days"]))
            if "include_discussion_comments" in body:
                config.telegram.include_discussion_comments = bool(body["include_discussion_comments"])
            if "request_delay_seconds" in body:
                config.telegram.request_delay_seconds = max(0.0, float(body["request_delay_seconds"]))
            if "max_posts_per_run" in body:
                config.telegram.max_posts_per_run = max(1, int(body["max_posts_per_run"]))
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": f"Invalid setting value: {exc}"}, status_code=400)
        save_config(config, cfg_path)
        return JSONResponse({"ok": True})

    async def api_reset_cursors(request: Request) -> JSONResponse:
        if err := _verify_csrf(request):
            return err
        body = await request.json()
        source_key = str(body.get("source_key") or "").strip()
        if not source_key:
            return JSONResponse({"error": "source_key is required."}, status_code=400)
        config = _load()
        db_path = config.resolve_path(config.storage.sqlite_path)
        if not db_path.exists():
            return JSONResponse({"error": "State database does not exist yet."}, status_code=404)
        with StateStore(db_path) as store:
            updated = store.reset_source_cursors(source_key)
        if not updated:
            return JSONResponse({"error": f"Cached chat not found: {source_key}"}, status_code=404)
        return JSONResponse({"ok": True})

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await web_auth.cancel()

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/credentials", api_save_credentials, methods=["POST"]),
        Route("/api/auth/send-code", api_auth_send_code, methods=["POST"]),
        Route("/api/auth/verify-code", api_auth_verify_code, methods=["POST"]),
        Route("/api/auth/verify-password", api_auth_verify_password, methods=["POST"]),
        Route("/api/auth/logout", api_auth_logout, methods=["POST"]),
        Route("/api/settings", api_save_settings, methods=["POST"]),
        Route("/api/cache/reset-cursors", api_reset_cursors, methods=["POST"]),
    ]

    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.csrf_token = csrf_token
    return app


def _render_html(*, csrf_token: str, version: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>telegram-mcp — Local Setup</title>
<style>
  :root {{
    --bg: #0f172a;
    --card: #1e293b;
    --card-border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --accent-hover: #0ea5e9;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
    --input-bg: #0b1220;
    --radius: 12px;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 28px 18px 60px;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 920px; margin: 0 auto; }}
  header {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-bottom: 24px;
  }}
  h1 {{ margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }}
  .subtitle {{ color: var(--muted); font-size: 0.9rem; margin-top: 4px; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .pill {{
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 600;
    border: 1px solid var(--card-border);
    background: var(--card);
  }}
  .pill.ok {{ border-color: rgba(34,197,94,0.5); color: #86efac; }}
  .pill.warn {{ border-color: rgba(245,158,11,0.5); color: #fcd34d; }}
  .grid {{ display: grid; gap: 18px; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--card-border);
    border-radius: var(--radius);
    padding: 20px;
  }}
  .card h2 {{ margin: 0 0 8px; font-size: 1.1rem; }}
  .hint {{ color: var(--muted); font-size: 0.88rem; margin: 0 0 14px; }}
  a {{ color: var(--accent); }}
  label {{ display: block; font-size: 0.85rem; color: var(--muted); margin-bottom: 5px; }}
  input[type="text"], input[type="password"], input[type="number"] {{
    width: 100%;
    padding: 9px 12px;
    border-radius: 8px;
    border: 1px solid var(--card-border);
    background: var(--input-bg);
    color: var(--text);
    font-size: 0.95rem;
  }}
  .row {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 12px; }}
  .actions {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 10px; }}
  button {{
    padding: 9px 15px;
    border-radius: 8px;
    border: 1px solid transparent;
    background: var(--accent);
    color: #082f49;
    font-weight: 600;
    font-size: 0.9rem;
    cursor: pointer;
  }}
  button:hover {{ background: var(--accent-hover); }}
  button.secondary {{
    background: transparent;
    color: var(--text);
    border-color: var(--card-border);
  }}
  button.secondary:hover {{ border-color: var(--accent); color: var(--accent); }}
  button.danger {{
    background: transparent;
    color: #fca5a5;
    border-color: rgba(239,68,68,0.45);
  }}
  button.danger:hover {{ background: rgba(239,68,68,0.12); }}
  .msg {{ font-size: 0.88rem; margin-top: 10px; min-height: 1.2em; }}
  .msg.ok {{ color: #86efac; }}
  .msg.err {{ color: #fca5a5; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 9px 8px; border-bottom: 1px solid var(--card-border); }}
  th {{ color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; }}
  pre {{
    background: var(--input-bg);
    border: 1px solid var(--card-border);
    border-radius: 8px;
    padding: 12px;
    overflow-x: auto;
    font-size: 0.84rem;
    margin: 8px 0 12px;
  }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }}
  .tab {{ padding: 6px 12px; font-size: 0.84rem; }}
  .tab.active {{ background: var(--accent); color: #082f49; }}
  .hidden {{ display: none; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.85rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>telegram-mcp <span style="font-size:0.85rem;color:var(--muted);font-weight:500;">v{version}</span></h1>
      <div class="subtitle">Universal Read-Only Telegram MCP Server · Local Setup UI (127.0.0.1 only)</div>
    </div>
    <div class="pills">
      <span id="pill-creds" class="pill warn">API Credentials: ...</span>
      <span id="pill-auth" class="pill warn">Telegram: ...</span>
      <span id="pill-pending" class="pill">Pending threads: 0</span>
    </div>
  </header>

  <div class="grid">
    <!-- 1. Credentials -->
    <section class="card">
      <h2>1. Telegram API Credentials</h2>
      <p class="hint">
        Create an app once at <a href="https://my.telegram.org" target="_blank" rel="noreferrer">my.telegram.org</a>
        (API development tools) to get <code>api_id</code> and <code>api_hash</code>. Saved locally to
        <span id="env-path" class="mono">.env</span> (gitignored).
      </p>
      <div class="row">
        <div>
          <label for="api-id">TELEGRAM_API_ID</label>
          <input id="api-id" type="text" placeholder="e.g. 12345678" autocomplete="off">
        </div>
        <div>
          <label for="api-hash">TELEGRAM_API_HASH <span id="hash-status"></span></label>
          <input id="api-hash" type="password" placeholder="Leave blank to keep existing hash" autocomplete="off">
        </div>
      </div>
      <div class="actions">
        <button id="btn-save-creds">Save Credentials</button>
      </div>
      <div id="msg-creds" class="msg"></div>
    </section>

    <!-- 2. Telegram Login -->
    <section class="card">
      <h2>2. Telegram Account Authorization (Read-Only Client)</h2>
      <p class="hint">
        Sign in once with your Telegram account. Your session is stored locally on disk and never sent anywhere.
      </p>
      <div id="auth-signed-in" class="hidden">
        <p style="margin:0 0 10px;">Signed in as <strong id="account-label"></strong></p>
        <div class="actions">
          <button id="btn-logout" class="danger">Reset Local Session</button>
        </div>
      </div>
      <div id="auth-flow">
        <div class="row">
          <div>
            <label for="phone">Phone Number (international format)</label>
            <input id="phone" type="text" placeholder="+15551234567">
          </div>
          <div style="align-self:end;">
            <button id="btn-send-code">Send Login Code</button>
          </div>
        </div>
        <div id="step-code" class="row hidden">
          <div>
            <label for="login-code">Code from Telegram app</label>
            <input id="login-code" type="text" placeholder="12345" autocomplete="one-time-code">
          </div>
          <div style="align-self:end;">
            <button id="btn-verify-code">Verify Code</button>
          </div>
        </div>
        <div id="step-password" class="row hidden">
          <div>
            <label for="twofa-password">2FA Cloud Password</label>
            <input id="twofa-password" type="password" placeholder="Your Telegram 2FA password">
          </div>
          <div style="align-self:end;">
            <button id="btn-verify-password">Complete Sign-In</button>
          </div>
        </div>
      </div>
      <div id="msg-auth" class="msg"></div>
    </section>

    <!-- 3. Defaults & Local Cursor Cache -->
    <section class="card">
      <h2>3. Defaults &amp; Local SQLite Cursor Memory</h2>
      <p class="hint">
        No channel subscriptions live here — your agent decides which channels or chats to query via
        <code>sync_chats</code> or <code>read_recent_messages</code>. Every accessed chat is cached below with its saved cursors.
      </p>
      <div class="row">
        <div>
          <label for="set-lookback">Default Initial Lookback (days)</label>
          <input id="set-lookback" type="number" min="1" max="3650">
        </div>
        <div>
          <label for="set-delay">Delay Between Requests (seconds)</label>
          <input id="set-delay" type="number" min="0" max="60" step="0.2">
        </div>
        <div style="display:flex;align-items:end;gap:8px;padding-bottom:8px;">
          <input id="set-comments" type="checkbox" style="width:auto;">
          <label for="set-comments" style="margin:0;color:var(--text);">Include linked discussion comments</label>
        </div>
      </div>
      <div class="actions">
        <button id="btn-save-settings" class="secondary">Save Defaults</button>
      </div>
      <div id="msg-settings" class="msg"></div>

      <table>
        <thead>
          <tr><th>Cached Chat</th><th>Stored Items</th><th>Cursors (ch / disc / read)</th><th>Actions</th></tr>
        </thead>
        <tbody id="cache-tbody"></tbody>
      </table>
    </section>

    <!-- 4. MCP Client Config -->
    <section class="card">
      <h2>4. Connect Any MCP Client</h2>
      <p class="hint">
        Works independently with Codex, Antigravity, Claude Code, Claude Desktop, OpenCode, Cursor, and any MCP client.
      </p>
      <div class="tabs">
        <button class="secondary tab active" data-tab="codex_toml">Codex (config.toml)</button>
        <button class="secondary tab" data-tab="mcp_json">JSON (Antigravity / Claude / Cursor)</button>
        <button class="secondary tab" data-tab="claude_code_cli">Claude Code CLI</button>
        <button class="secondary tab" data-tab="opencode_cli">OpenCode CLI</button>
      </div>
      <pre id="snippet-box"></pre>
      <div class="actions">
        <button id="btn-copy-snippet" class="secondary">Copy Snippet</button>
        <span id="msg-copy" class="msg" style="margin:0;"></span>
      </div>
    </section>
  </div>
</div>

<script>
const CSRF_TOKEN = {json.dumps(csrf_token)};
let currentSnippets = {{}};
let activeTab = "codex_toml";

function esc(str) {{
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}}

async function api(path, method = "GET", body = null) {{
  const opts = {{ method, headers: {{}} }};
  if (method !== "GET") {{
    opts.headers["Content-Type"] = "application/json";
    opts.headers["X-CSRF-Token"] = CSRF_TOKEN;
    opts.body = JSON.stringify(body || {{}});
  }}
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}}

function setMsg(id, text, isErr = false) {{
  const el = document.getElementById(id);
  el.textContent = text;
  el.className = "msg " + (text ? (isErr ? "err" : "ok") : "");
}}

function renderSnippet() {{
  document.getElementById("snippet-box").textContent = currentSnippets[activeTab] || "";
}}

async function refreshState() {{
  const state = await api("/api/state");
  document.getElementById("env-path").textContent = state.env_path;

  const pillCreds = document.getElementById("pill-creds");
  pillCreds.textContent = state.auth.has_credentials ? "API Credentials: SET" : "API Credentials: MISSING";
  pillCreds.className = "pill " + (state.auth.has_credentials ? "ok" : "warn");

  const pillAuth = document.getElementById("pill-auth");
  if (state.auth.authorized && state.auth.account) {{
    const acct = state.auth.account.username ? "@" + state.auth.account.username : (state.auth.account.first_name || state.auth.account.id);
    pillAuth.textContent = "Telegram: " + acct;
    pillAuth.className = "pill ok";
    document.getElementById("auth-signed-in").classList.remove("hidden");
    document.getElementById("auth-flow").classList.add("hidden");
    document.getElementById("account-label").textContent = acct;
  }} else {{
    pillAuth.textContent = "Telegram: Not signed in";
    pillAuth.className = "pill warn";
    document.getElementById("auth-signed-in").classList.add("hidden");
    document.getElementById("auth-flow").classList.remove("hidden");
    document.getElementById("step-code").classList.toggle("hidden", state.auth.login_step === "idle");
    document.getElementById("step-password").classList.toggle("hidden", state.auth.login_step !== "password");
  }}

  document.getElementById("pill-pending").textContent = "Pending threads: " + state.cache.pending_threads_count;
  document.getElementById("api-id").value = state.auth.api_id || "";
  document.getElementById("hash-status").textContent = state.auth.api_hash_set ? "(currently set)" : "(required)";

  document.getElementById("set-lookback").value = state.settings.initial_lookback_days;
  document.getElementById("set-delay").value = state.settings.request_delay_seconds;
  document.getElementById("set-comments").checked = !!state.settings.include_discussion_comments;

  const tbody = document.getElementById("cache-tbody");
  tbody.innerHTML = "";
  const chats = state.cache.cached_chats || [];
  if (!chats.length) {{
    tbody.innerHTML = '<tr><td colspan="4" style="color:var(--muted);">No chats cached yet. Call sync_chats or read_recent_messages from any MCP client.</td></tr>';
  }} else {{
    for (const c of chats) {{
      const tr = document.createElement("tr");
      const titlePart = c.channel_title ? ` <span style="color:var(--muted);">(${{esc(c.channel_title)}})</span>` : "";
      const itemsText = `${{esc(c.posts_count)}} posts · ${{esc(c.comments_count)}} comments · ${{esc(c.direct_messages_count)}} msgs`;
      const cursorsText = `${{esc(c.channel_last_message_id)}} / ${{esc(c.discussion_last_message_id)}} / ${{esc(c.last_read_message_id)}}`;
      tr.innerHTML = `
        <td class="mono">${{esc(c.channel_identifier)}}${{titlePart}}</td>
        <td>${{itemsText}}</td>
        <td class="mono">${{cursorsText}}</td>
        <td><button class="secondary" style="padding:4px 9px;font-size:0.8rem;" data-reset="${{esc(c.source_key)}}">Reset Cursors</button></td>`;
      tbody.appendChild(tr);
    }}
  }}

  currentSnippets = state.snippets || {{}};
  renderSnippet();
}}

document.getElementById("btn-save-creds").onclick = async () => {{
  try {{
    await api("/api/credentials", "POST", {{
      api_id: document.getElementById("api-id").value,
      api_hash: document.getElementById("api-hash").value,
    }});
    document.getElementById("api-hash").value = "";
    setMsg("msg-creds", "Saved credentials to local .env.");
    await refreshState();
  }} catch (e) {{
    setMsg("msg-creds", e.message, true);
  }}
}};

document.getElementById("btn-send-code").onclick = async () => {{
  try {{
    const res = await api("/api/auth/send-code", "POST", {{ phone: document.getElementById("phone").value }});
    if (res.status === "authorized") {{
      setMsg("msg-auth", "Already authorized!");
    }} else {{
      document.getElementById("step-code").classList.remove("hidden");
      setMsg("msg-auth", "Login code sent! Check your Telegram app.");
    }}
    await refreshState();
  }} catch (e) {{
    setMsg("msg-auth", e.message, true);
  }}
}};

document.getElementById("btn-verify-code").onclick = async () => {{
  try {{
    const res = await api("/api/auth/verify-code", "POST", {{ code: document.getElementById("login-code").value }});
    if (res.status === "password_required") {{
      document.getElementById("step-password").classList.remove("hidden");
      setMsg("msg-auth", "2FA enabled on your account. Enter your cloud password.");
    }} else {{
      setMsg("msg-auth", "Signed in to Telegram successfully!");
      await refreshState();
    }}
  }} catch (e) {{
    setMsg("msg-auth", e.message, true);
  }}
}};

document.getElementById("btn-verify-password").onclick = async () => {{
  try {{
    await api("/api/auth/verify-password", "POST", {{ password: document.getElementById("twofa-password").value }});
    document.getElementById("twofa-password").value = "";
    setMsg("msg-auth", "Signed in with 2FA successfully!");
    await refreshState();
  }} catch (e) {{
    setMsg("msg-auth", e.message, true);
  }}
}};

document.getElementById("btn-logout").onclick = async () => {{
  try {{
    await api("/api/auth/logout", "POST");
    setMsg("msg-auth", "Local Telegram session removed.");
    await refreshState();
  }} catch (e) {{
    setMsg("msg-auth", e.message, true);
  }}
}};

document.getElementById("btn-save-settings").onclick = async () => {{
  try {{
    await api("/api/settings", "POST", {{
      initial_lookback_days: document.getElementById("set-lookback").value,
      request_delay_seconds: document.getElementById("set-delay").value,
      include_discussion_comments: document.getElementById("set-comments").checked,
    }});
    setMsg("msg-settings", "Default settings saved to config.yaml.");
    await refreshState();
  }} catch (e) {{
    setMsg("msg-settings", e.message, true);
  }}
}};

document.getElementById("cache-tbody").onclick = async (ev) => {{
  const btn = ev.target.closest("button");
  if (!btn || !btn.dataset.reset) return;
  try {{
    await api("/api/cache/reset-cursors", "POST", {{ source_key: btn.dataset.reset }});
    setMsg("msg-settings", "Reset cursors for " + btn.dataset.reset);
    await refreshState();
  }} catch (e) {{
    setMsg("msg-settings", e.message, true);
  }}
}};

document.querySelectorAll(".tab").forEach((btn) => {{
  btn.onclick = () => {{
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeTab = btn.dataset.tab;
    renderSnippet();
  }};
}});

document.getElementById("btn-copy-snippet").onclick = async () => {{
  try {{
    await navigator.clipboard.writeText(currentSnippets[activeTab] || "");
    setMsg("msg-copy", "Copied!");
    setTimeout(() => setMsg("msg-copy", ""), 2000);
  }} catch (e) {{
    setMsg("msg-copy", "Select and copy manually.", true);
  }}
}};

refreshState().catch((e) => setMsg("msg-creds", e.message, true));
</script>
</body>
</html>
"""
