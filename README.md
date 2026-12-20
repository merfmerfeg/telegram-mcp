# telegram-mcp

A universal, strictly **read-only** [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for reading Telegram channels, linked discussion comments, and chats from any MCP-compatible AI client (Codex, Antigravity, Claude Code, Claude Desktop, OpenCode, Cursor, and more).

No LLM API keys or channel subscription lists live inside this server — your agent or scheduler chooses which chats to read and when, while `telegram-mcp` provides read-only Telegram access and durable local SQLite cursor/history memory.

## One-Line Install

Installs `uv` (if missing), clones or updates `telegram-mcp` into `~/.telegram-mcp`, installs dependencies, registers the MCP server in detected clients (Codex, Antigravity, Claude Code, OpenCode), and opens the local Setup UI (`http://127.0.0.1:8765/`):

**Windows (PowerShell):**

```powershell
irm https://raw.githubusercontent.com/merfmerfeg/telegram-mcp/main/install.ps1 | iex
```

**macOS / Linux:**

```bash
curl -fsSL https://raw.githubusercontent.com/merfmerfeg/telegram-mcp/main/install.sh | bash
```

In the local Setup UI:

1. Enter `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from [my.telegram.org](https://my.telegram.org) (saved locally in `.env`).
2. Sign in with your Telegram account (phone → code → optional 2FA; session stored locally in `sessions/`).
3. Restart or open a new chat in your MCP client.

Re-run the same one-liner anytime to update to the latest version (your `.env`, `config.yaml`, `sessions/`, and SQLite `data/` are preserved). See [Connecting MCP clients](docs/clients.md) for installer flags (`TELEGRAM_MCP_DIR`, `TELEGRAM_MCP_NO_CONNECT`, `TELEGRAM_MCP_NO_UI`) and manual setup.

## Key Features

- **Universal `stdio` MCP server** — harness-independent, works with any MCP client via `telegram-mcp serve`.
- **Strictly read-only to Telegram** — zero send, edit, delete, or join actions anywhere in the codebase. Every returned Telegram payload carries an explicit untrusted-content notice.
- **Automatic SQLite cursor & history memory** — pass any channel or chat to `sync_chats` or `read_recent_messages`: `telegram-mcp` remembers separate cursors for full channel+discussion sync (`channel_last_message_id` / `discussion_last_message_id`, catching late comments on older posts) and ad-hoc quick reads (`last_read_message_id` for `only_new=true`), deduplicates messages on crash recovery, and tracks processed threads.
- **Built-in local Setup UI (`127.0.0.1` only)** — configure `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`, sign in to Telegram, inspect/reset cached chat cursors, and copy ready-to-paste MCP configs.

## Manual Install & Offline Test

```powershell
git clone https://github.com/merfmerfeg/telegram-mcp.git
cd telegram-mcp
uv sync
uv run telegram-mcp init
uv run telegram-mcp connect   # auto-register in installed MCP clients
uv run telegram-mcp ui        # open http://127.0.0.1:8765/
```

Try the sync pipeline offline on bundled synthetic threads:

```powershell
uv run telegram-mcp sync --config config.example.yaml --chat @synthetic_ai_lab --fixture examples/synthetic_day1.json
uv run telegram-mcp status --config config.example.yaml
```

## Documentation

See the [documentation index](docs/index.md) for:

- [Scope and verification status](docs/system-overview.md)
- [Local Setup UI and Telegram auth](docs/setup-ui.md)
- [MCP tools reference](docs/mcp-tools.md)
- [Connecting MCP clients and one-line installer](docs/clients.md)
- [Architecture and cursor isolation](docs/architecture.md)

## License & Terms

The code and documentation are released under the [MIT License](LICENSE). Use of Telegram content is subject to [Telegram's terms](https://telegram.org/tos/content-licensing).
