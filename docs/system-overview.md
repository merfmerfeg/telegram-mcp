# Project Scope

`telegram-mcp` is a universal, harness-independent, read-only MCP server for reading Telegram channels, linked discussion groups, and chats. It deliberately does **not** manage channel subscriptions or schedules — the calling agent, workflow, or external scheduler decides which chats to inspect and when.

## Core Design

1. **Harness-independent MCP (`stdio`):** Works with Codex, Antigravity, Claude Code, OpenCode, Claude Desktop, Cursor, and other MCP clients without depending on any host-specific plugin API or separate LLM API billing.
2. **On-demand SQLite cursor & history memory:** Whenever any chat or channel is synced (`sync_chats`) or read (`read_recent_messages`), local SQLite automatically records deduplicated messages and separate cursors (full thread-sync cursors vs. quick-read cursor) so follow-up calls fetch only what is new and catch late comments under older channel posts.
3. **Minimal local Setup UI (`127.0.0.1`):** Browser-based local setup for `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, interactive Telegram sign-in, sync defaults, cached cursor inspection/reset, and copy-paste MCP client configs.
4. **Read-only boundary:** Exposes zero Telegram write operations and marks all returned message content with an explicit untrusted-content notice.

## Verification Status

Verified locally with `uv run ruff check src tests` and `uv run pytest -v`:

- Real subprocess `stdio` MCP handshake (`initialize`, `list_tools`, `call_tool`) over stdin/stdout, plus live `claude mcp list` health check (`Connected`).
- Strictly read-only MCP tool registry (8 tools, zero write-to-Telegram operations).
- Full on-demand `sync_chats` lifecycle on synthetic fixtures (`examples/synthetic_day1.json`, `examples/synthetic_day2.json`) without preconfigured channels: late comments on older posts reopen threads in `incremental_update` mode with `is_new=true` flags.
- Cursor isolation: quick `read_recent_messages(only_new=True)` tracks `last_read_message_id` independently of `sync_chats` channel/discussion cursors and never downgrades stored `post` rows.
- Crash recovery: rereading after a simulated mid-run collector failure keeps strictly one copy of each message in SQLite.
- Local Web Setup UI security & behavior: loopback guard, CSRF token + Origin validation, masked `TELEGRAM_API_HASH` handling, default settings persistence, and cursor reset.
- One-line installers (`install.ps1`, `install.sh`) and `telegram-mcp connect` auto-registration tested for Codex, Antigravity, Claude Code, and OpenCode.

## Conditions for Using Sources

Before connecting a live source, verify that the proposed collection, storage, and processing are permitted. Telegram restricts access to user-generated content and prohibits collecting it or using it to develop, enhance, or deploy AI. Its terms provide for limited exceptions when all affected users individually give explicit consent for the specific content and context. [Telegram's content licensing terms](https://telegram.org/tos/content-licensing) · [Telegram API terms](https://core.telegram.org/api/terms)

Related: [Local Setup UI](setup-ui.md) · [MCP tools](mcp-tools.md) · [Clients](clients.md) · [Architecture](architecture.md)
