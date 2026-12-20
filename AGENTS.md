# Working on telegram-mcp

- Start with the [README](README.md) and the [documentation index](docs/index.md).
- Write and maintain all project documentation in English.
- Keep notes in `docs/` short and self-contained. Use relative links between related pages and refer to documented decisions from the index.
- Keep the Telegram client strictly **read-only**. Do not add tools that send, edit, delete, or join chats in Telegram.
- Keep all MCP server logging strictly on `stderr` so `stdio` JSON-RPC framing is never polluted.
- Keep secrets (`.env`, `config.yaml`, `*.session`, `data/`) out of Git. Use synthetic fixtures in tests and public examples.
- Update the documentation when behavior, MCP tools, or setup flows change, and record what has been verified.
- Check relative Markdown links when editing documentation.

## Verification Commands

Run from the repository root:

```powershell
uv sync
uv run ruff check src tests
uv run pytest -v
```
