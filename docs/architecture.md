# Architecture and State

`telegram-mcp` keeps Telegram access and incremental SQLite cursor/history memory self-contained while delegating channel selection, scheduling, reasoning, and knowledge-base editing to whichever MCP client connects to it.

```text
Any MCP Client (Codex / Antigravity / Claude Code / OpenCode / Cursor)
   <-- stdio MCP -->
telegram-mcp serve (FastMCP, 8 read-only tools)
   --> StateStore (SQLite cursors, deduplicated messages, processed threads)
   --> TelegramReadOnlyService (Telethon MTProto, strictly read-only)

Browser (127.0.0.1 only)
   <-- HTTP + CSRF -->
telegram-mcp ui (Starlette + Uvicorn)
   --> .env (TELEGRAM_API_ID, TELEGRAM_API_HASH)
   --> sessions/telegram.session (multi-step Telethon sign-in)
   --> config.yaml (sync defaults) + SQLite cursor inspection/reset
```

## Cursor Isolation (`sync_chats` vs. `read_recent_messages`)

Each cached chat row in SQLite maintains **two independent cursor sets**:

1. **Full thread-sync cursors (`channel_last_message_id`, `discussion_last_message_id`):** Updated only by `sync_chats`. Tracks both broadcast channel posts and linked discussion group messages.
2. **Quick-read cursor (`last_read_message_id`):** Updated only by `read_recent_messages` (used when `only_new=true`).

Keeping these separate prevents an ad-hoc peek (`read_recent_messages("@channel", limit=5)`) from advancing `channel_last_message_id` and causing a later `sync_chats` call to miss discussion comments. Stored `post` and `comment` rows are never downgraded to generic `message` rows on ad-hoc reads.

## Handling Late Comments on Older Posts

In Telegram, channel posts live in the channel chat while comments live in the linked discussion supergroup. Each forwarded channel post in the discussion group serves as a discussion root message.

1. `StateStore` stores a `discussion_roots` map from `(source_key, discussion_chat_id, discussion_root_message_id)` to `channel_post_id`.
2. Each `sync_chats` call fetches new discussion messages using `min_id = discussion_last_message_id`.
3. When a late comment arrives under an older post, the collector resolves `channel_post_id` from `discussion_roots` (or fetches the discussion root message and original channel post on demand if the post predates `initial_lookback_days`).
4. `StateStore.get_pending_threads()` compares `max(comment.message_id)` against `processed_threads.last_processed_comment_id` and automatically reopens the thread in `incremental_update` mode with `is_new=true` on newly arrived comments.

## Idempotency and Crash Recovery

- **Message deduplication:** `messages` uses primary key `(source_key, chat_id, message_id)`. Rereading after a mid-run failure keeps strictly one copy of each message.
- **Cursor safety:** `channel_last_message_id` and `discussion_last_message_id` advance only after a chat's batch is committed to SQLite.
- **Context budget protection:** `get_thread` preserves the original post and newest/new comments first when truncating very long threads to `max_chars`.

Related: [Scope](system-overview.md) · [MCP tools](mcp-tools.md) · [Local Setup UI](setup-ui.md)
