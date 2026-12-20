# Connecting MCP Clients

`telegram-mcp` speaks standard `stdio` MCP and does not depend on Codex Host or any specific harness.

## Automatic Registration (`telegram-mcp connect`)

The one-line installers ([`install.ps1`](../install.ps1) and [`install.sh`](../install.sh)) automatically run `telegram-mcp connect`, or you can invoke it directly from your cloned folder:

```powershell
# Preview changes without modifying any client config
uv run telegram-mcp connect --dry-run

# Auto-detect and configure Codex, Antigravity, Claude Code, and OpenCode
uv run telegram-mcp connect

# Or target a specific client
uv run telegram-mcp connect --client codex --client claude-code
```

### One-Line Installer Environment Overrides

Set any of these variables before running [`install.ps1`](../install.ps1) or [`install.sh`](../install.sh):

- `TELEGRAM_MCP_DIR` — custom install directory (default: `~/.telegram-mcp`).
- `TELEGRAM_MCP_NO_CONNECT=1` — skip automatic MCP client registration.
- `TELEGRAM_MCP_NO_UI=1` — do not launch the local Setup UI at the end of installation.

## Manual Configuration

The Setup UI (`uv run telegram-mcp ui`) generates copy-paste snippets with your exact local paths; examples are shown below.

For fastest startup without depending on `uv` being on a GUI process `PATH`, you can point `command` directly at `<repo>/.venv/Scripts/telegram-mcp.exe` (Windows) or `<repo>/.venv/bin/telegram-mcp` (macOS/Linux) with `args = ["serve", "--config", "<repo>/config.yaml"]`.

### Codex (`config.toml`)

Add to your Codex `config.toml`:

```toml
[mcp_servers.telegram]
command = "uv"
args = [
  "--directory", "/path/to/telegram-mcp",
  "run", "telegram-mcp", "serve",
  "--config", "/path/to/telegram-mcp/config.yaml"
]
```

### Antigravity / Claude Desktop / Cursor (JSON)

Add to your client's MCP JSON configuration (for Antigravity: `~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "telegram": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/telegram-mcp",
        "run", "telegram-mcp", "serve",
        "--config", "/path/to/telegram-mcp/config.yaml"
      ]
    }
  }
}
```

### Claude Code CLI

```powershell
claude mcp add --scope user telegram -- uv --directory "/path/to/telegram-mcp" run telegram-mcp serve --config "/path/to/telegram-mcp/config.yaml"
```

### OpenCode CLI

```powershell
opencode mcp add --global telegram -- uv --directory "/path/to/telegram-mcp" run telegram-mcp serve --config "/path/to/telegram-mcp/config.yaml"
```

## Notes on Config Reloading & Daily Scheduling

- Each MCP tool invocation reloads `config.yaml` and `.env`, so credentials or defaults updated in `telegram-mcp ui` take effect immediately without restarting the MCP client.
- For a daily morning digest (e.g., 08:00), trigger a fresh agent chat in your knowledge base workspace via Windows Task Scheduler or cron and list the target channels in the prompt (`sync_chats(chats=[...])`) — SQLite inside `telegram-mcp` preserves all cursors and processed-thread state across fresh chats.

Related: [Local Setup UI](setup-ui.md) · [MCP tools](mcp-tools.md) · [Index](index.md)
