# Connecting MCP Clients

`telegram-mcp` speaks standard `stdio` MCP and does not depend on Codex Host or any specific harness. The Setup UI (`uv run telegram-mcp ui`) generates copy-paste snippets with your exact local paths; examples are shown below.

For fastest startup on Windows (without depending on `uv` being in a GUI process `PATH`), you can also point `command` directly at `<repo>/.venv/Scripts/telegram-mcp.exe` with `args = ["serve", "--config", "<repo>/config.yaml"]`.

## Codex (`config.toml`)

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

## Antigravity / Claude Desktop / Cursor (JSON)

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

## Claude Code CLI

```powershell
claude mcp add --scope user telegram -- uv --directory "/path/to/telegram-mcp" run telegram-mcp serve --config "/path/to/telegram-mcp/config.yaml"
```

## OpenCode CLI

```powershell
opencode mcp add --global telegram -- uv --directory "/path/to/telegram-mcp" run telegram-mcp serve --config "/path/to/telegram-mcp/config.yaml"
```

## Notes on Config Reloading & Daily Scheduling

- Each MCP tool invocation reloads `config.yaml` and `.env`, so credentials or defaults updated in `telegram-mcp ui` take effect immediately without restarting the MCP client.
- For a daily morning digest (e.g., 08:00), trigger a fresh agent chat in your knowledge base workspace via Windows Task Scheduler or cron and list the target channels in the prompt (`sync_chats(chats=[...])`) — SQLite inside `telegram-mcp` preserves all cursors and processed-thread state across fresh chats.

Related: [Local Setup UI](setup-ui.md) · [MCP tools](mcp-tools.md) · [Index](index.md)
