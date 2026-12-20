# Local Setup UI and Telegram Auth

Run the local setup web interface from the repository directory:

```powershell
uv run telegram-mcp ui
```

This starts a local server on `http://127.0.0.1:8765/` and opens your browser.

## What You Can Configure in the UI

1. **Telegram API Credentials:** Enter `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` obtained from [my.telegram.org](https://my.telegram.org) (*API development tools*). Values are saved to your local `.env` file (excluded by [`.gitignore`](../.gitignore)).
2. **Telegram Sign-In:** Enter your phone number in international format, then the login code sent to your Telegram app, and optionally your 2FA cloud password. The session is stored locally in `sessions/telegram.session`.
3. **Defaults & Cached Cursors:** Configure default `initial_lookback_days`, `include_discussion_comments`, and `request_delay_seconds`, inspect every chat currently cached in local SQLite (with its `channel / discussion / read` cursors), and reset cursors for any cached chat if needed.
4. **MCP Client Snippets:** Copy the ready-to-use configuration block for Codex, Antigravity / Claude Desktop / Cursor, Claude Code, or OpenCode.

## Security Boundaries

- **Loopback only:** Binds strictly to `127.0.0.1` and refuses non-loopback hosts unless `--allow-non-loopback` is passed explicitly.
- **CSRF & Origin protection:** Every mutating API call requires a per-launch random `X-CSRF-Token` header and a loopback `Origin`.
- **No secret reflection:** `TELEGRAM_API_HASH` is never returned by `/api/state` after saving.
- **No external CDN assets:** All HTML, CSS, and JavaScript are self-contained locally; untrusted Telegram chat titles are escaped before rendering.

## CLI Fallback (Headless / Server)

If you prefer terminal login or need a `TELEGRAM_SESSION_STRING` for a headless server:

```powershell
uv run telegram-mcp init
uv run telegram-mcp auth
# or print a StringSession for .env:
uv run telegram-mcp auth --print-session-string
```

Related: [MCP tools](mcp-tools.md) · [Connecting clients](clients.md) · [Index](index.md)
