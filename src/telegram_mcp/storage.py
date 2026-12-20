"""SQLite state store for sync/read cursors, deduplicated messages, and processed threads."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from telegram_mcp.config import normalize_chat_key
from telegram_mcp.models import (
    CollectedMessage,
    SourceMetadata,
    SourceSyncDetail,
    SyncBatch,
    SyncSummary,
    ThreadBundle,
)


def _iso_or_none(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


class StateStore:
    """Durable SQLite storage remembering cursors and history for every accessed chat."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                source_key TEXT PRIMARY KEY,
                channel_identifier TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                channel_username TEXT,
                channel_title TEXT,
                discussion_chat_id INTEGER,
                discussion_username TEXT,
                discussion_title TEXT,
                channel_last_message_id INTEGER NOT NULL DEFAULT 0,
                discussion_last_message_id INTEGER NOT NULL DEFAULT 0,
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                last_synced_at TEXT,
                last_read_at TEXT
            );

            CREATE TABLE IF NOT EXISTS discussion_roots (
                source_key TEXT NOT NULL,
                discussion_chat_id INTEGER NOT NULL,
                discussion_root_message_id INTEGER NOT NULL,
                channel_post_id INTEGER NOT NULL,
                PRIMARY KEY (source_key, discussion_chat_id, discussion_root_message_id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                source_key TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('post', 'comment', 'message')),
                thread_root_post_id INTEGER NOT NULL,
                reply_to_message_id INTEGER,
                discussion_chat_id INTEGER,
                discussion_root_message_id INTEGER,
                author_id INTEGER,
                author_name TEXT,
                author_username TEXT,
                posted_at TEXT NOT NULL,
                edited_at TEXT,
                text TEXT NOT NULL,
                urls_json TEXT NOT NULL,
                media_summary TEXT,
                forward_from TEXT,
                permalink TEXT,
                first_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (source_key, chat_id, message_id)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_thread
                ON messages (source_key, thread_root_post_id, kind, message_id);

            CREATE TABLE IF NOT EXISTS processed_threads (
                thread_key TEXT PRIMARY KEY,
                source_key TEXT NOT NULL,
                root_post_id INTEGER NOT NULL,
                last_processed_comment_id INTEGER NOT NULL DEFAULT 0,
                last_processed_post_edited_at TEXT,
                last_processed_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'processed',
                note TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Safe online migration for existing state databases created before read cursors
        cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(sources)").fetchall()}
        if "last_read_message_id" not in cols:
            self._conn.execute(
                "ALTER TABLE sources ADD COLUMN last_read_message_id INTEGER NOT NULL DEFAULT 0"
            )
        if "last_read_at" not in cols:
            self._conn.execute("ALTER TABLE sources ADD COLUMN last_read_at TEXT")
        self._conn.commit()

    def get_source_cursors(self, source_key: str) -> tuple[int, int]:
        """Return (channel_last_message_id, discussion_last_message_id) for full thread sync."""
        row = self._conn.execute(
            """
            SELECT channel_last_message_id, discussion_last_message_id
            FROM sources
            WHERE source_key = ?
            """,
            (source_key,),
        ).fetchone()
        if row is None:
            return 0, 0
        return int(row["channel_last_message_id"]), int(row["discussion_last_message_id"])

    def get_read_cursor(self, source_key: str) -> int:
        """Return last_read_message_id used by read_recent_messages(only_new=True)."""
        row = self._conn.execute(
            "SELECT last_read_message_id FROM sources WHERE source_key = ?",
            (source_key,),
        ).fetchone()
        if row is None:
            return 0
        return int(row["last_read_message_id"])

    def get_source(self, source_key: str) -> SourceMetadata | None:
        row = self._conn.execute("SELECT * FROM sources WHERE source_key = ?", (source_key,)).fetchone()
        if row is None:
            return None
        return self._row_to_source(row)

    def resolve_stored_source_key(self, chat_or_key: str) -> str:
        """Resolve an identifier (@username, t.me/..., numeric ID, or source_key) against known sources."""
        norm = normalize_chat_key(chat_or_key)
        row = self._conn.execute(
            """
            SELECT source_key FROM sources
            WHERE source_key = ?
               OR LOWER(COALESCE(channel_username, '')) = ?
               OR CAST(channel_id AS TEXT) = ?
               OR LOWER(channel_identifier) = ?
            LIMIT 1
            """,
            (norm, norm, chat_or_key.strip(), chat_or_key.strip().lower()),
        ).fetchone()
        return str(row["source_key"]) if row is not None else norm

    def list_sources_status(self, chat_filter: str | None = None) -> list[dict]:
        params: list[object] = []
        where = ""
        if chat_filter:
            resolved = self.resolve_stored_source_key(chat_filter)
            where = "WHERE s.source_key = ?"
            params.append(resolved)

        rows = self._conn.execute(
            f"""
            SELECT
                s.source_key,
                s.channel_identifier,
                s.channel_title,
                s.channel_last_message_id,
                s.discussion_last_message_id,
                s.last_read_message_id,
                s.last_synced_at,
                s.last_read_at,
                (SELECT COUNT(*) FROM messages m
                 WHERE m.source_key = s.source_key AND m.kind = 'post') AS posts_count,
                (SELECT COUNT(*) FROM messages m
                 WHERE m.source_key = s.source_key AND m.kind = 'comment') AS comments_count,
                (SELECT COUNT(*) FROM messages m
                 WHERE m.source_key = s.source_key AND m.kind = 'message') AS direct_messages_count,
                (SELECT COUNT(*) FROM processed_threads t
                 WHERE t.source_key = s.source_key) AS processed_threads_count
            FROM sources s
            {where}
            ORDER BY COALESCE(s.last_synced_at, s.last_read_at, '') DESC, s.source_key ASC
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def upsert_source(self, source: SourceMetadata) -> None:
        self._conn.execute(
            """
            INSERT INTO sources (
                source_key, channel_identifier, channel_id, channel_username, channel_title,
                discussion_chat_id, discussion_username, discussion_title
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET
                channel_identifier = excluded.channel_identifier,
                channel_id = excluded.channel_id,
                channel_username = COALESCE(excluded.channel_username, sources.channel_username),
                channel_title = COALESCE(excluded.channel_title, sources.channel_title),
                discussion_chat_id = COALESCE(excluded.discussion_chat_id, sources.discussion_chat_id),
                discussion_username = COALESCE(excluded.discussion_username, sources.discussion_username),
                discussion_title = COALESCE(excluded.discussion_title, sources.discussion_title)
            """,
            (
                source.source_key,
                source.channel_identifier,
                source.channel_id,
                source.channel_username,
                source.channel_title,
                source.discussion_chat_id,
                source.discussion_username,
                source.discussion_title,
            ),
        )
        self._conn.commit()

    def advance_cursors(
        self,
        source_key: str,
        channel_last_message_id: int | None = None,
        discussion_last_message_id: int | None = None,
    ) -> tuple[int, int]:
        """Advance full-sync cursors (isolated from last_read_message_id)."""
        now = _iso_or_none(datetime.now(UTC))
        current_channel_id, current_disc_id = self.get_source_cursors(source_key)
        next_channel_id = (
            max(current_channel_id, channel_last_message_id)
            if channel_last_message_id is not None
            else current_channel_id
        )
        next_disc_id = (
            max(current_disc_id, discussion_last_message_id)
            if discussion_last_message_id is not None
            else current_disc_id
        )
        self._conn.execute(
            """
            UPDATE sources
            SET channel_last_message_id = ?,
                discussion_last_message_id = ?,
                last_synced_at = ?
            WHERE source_key = ?
            """,
            (next_channel_id, next_disc_id, now, source_key),
        )
        self._conn.commit()
        return next_channel_id, next_disc_id

    def advance_read_cursor(self, source_key: str, last_read_message_id: int | None) -> int:
        """Advance the quick-read cursor without altering channel/discussion full-sync cursors."""
        now = _iso_or_none(datetime.now(UTC))
        current = self.get_read_cursor(source_key)
        next_id = max(current, last_read_message_id) if last_read_message_id is not None else current
        self._conn.execute(
            """
            UPDATE sources
            SET last_read_message_id = ?,
                last_read_at = ?
            WHERE source_key = ?
            """,
            (next_id, now, source_key),
        )
        self._conn.commit()
        return next_id

    def reset_source_cursors(self, source_key: str) -> bool:
        """Reset all cursors for one cached source so the next sync/read starts fresh."""
        resolved = self.resolve_stored_source_key(source_key)
        cur = self._conn.execute(
            """
            UPDATE sources
            SET channel_last_message_id = 0,
                discussion_last_message_id = 0,
                last_read_message_id = 0,
                last_synced_at = NULL,
                last_read_at = NULL
            WHERE source_key = ?
            """,
            (resolved,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def register_discussion_root(
        self,
        source_key: str,
        discussion_chat_id: int,
        discussion_root_message_id: int,
        channel_post_id: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO discussion_roots (
                source_key, discussion_chat_id, discussion_root_message_id, channel_post_id
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source_key, discussion_chat_id, discussion_root_message_id)
            DO UPDATE SET channel_post_id = excluded.channel_post_id
            """,
            (source_key, discussion_chat_id, discussion_root_message_id, channel_post_id),
        )
        self._conn.commit()

    def resolve_channel_post_id(
        self,
        source_key: str,
        discussion_chat_id: int,
        discussion_root_message_id: int,
    ) -> int | None:
        row = self._conn.execute(
            """
            SELECT channel_post_id
            FROM discussion_roots
            WHERE source_key = ?
              AND discussion_chat_id = ?
              AND discussion_root_message_id = ?
            """,
            (source_key, discussion_chat_id, discussion_root_message_id),
        ).fetchone()
        return int(row["channel_post_id"]) if row is not None else None

    def has_post(self, source_key: str, post_id: int) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM messages
            WHERE source_key = ? AND kind = 'post' AND message_id = ?
            LIMIT 1
            """,
            (source_key, post_id),
        ).fetchone()
        return row is not None

    def upsert_messages(self, messages: list[CollectedMessage]) -> tuple[int, int]:
        """Insert or update messages idempotently. Returns (inserted_count, updated_count)."""
        inserted = 0
        updated = 0
        now = _iso_or_none(datetime.now(UTC))

        with self._conn:
            for msg in messages:
                urls_json = json.dumps(msg.urls, ensure_ascii=False)
                posted_iso = _iso_or_none(msg.posted_at)
                edited_iso = _iso_or_none(msg.edited_at)

                if msg.discussion_chat_id is not None and msg.discussion_root_message_id is not None:
                    self._conn.execute(
                        """
                        INSERT INTO discussion_roots (
                            source_key, discussion_chat_id, discussion_root_message_id, channel_post_id
                        )
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(source_key, discussion_chat_id, discussion_root_message_id)
                        DO UPDATE SET channel_post_id = excluded.channel_post_id
                        """,
                        (
                            msg.source_key,
                            msg.discussion_chat_id,
                            msg.discussion_root_message_id,
                            msg.thread_root_post_id,
                        ),
                    )

                existing = self._conn.execute(
                    """
                    SELECT kind, text, edited_at, urls_json, media_summary, permalink,
                           thread_root_post_id, reply_to_message_id
                    FROM messages
                    WHERE source_key = ? AND chat_id = ? AND message_id = ?
                    """,
                    (msg.source_key, msg.chat_id, msg.message_id),
                ).fetchone()

                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO messages (
                            source_key, chat_id, message_id, kind, thread_root_post_id,
                            reply_to_message_id, discussion_chat_id, discussion_root_message_id,
                            author_id, author_name, author_username, posted_at, edited_at,
                            text, urls_json, media_summary, forward_from, permalink,
                            first_seen_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            msg.source_key,
                            msg.chat_id,
                            msg.message_id,
                            msg.kind,
                            msg.thread_root_post_id,
                            msg.reply_to_message_id,
                            msg.discussion_chat_id,
                            msg.discussion_root_message_id,
                            msg.author_id,
                            msg.author_name,
                            msg.author_username,
                            posted_iso,
                            edited_iso,
                            msg.text,
                            urls_json,
                            msg.media_summary,
                            msg.forward_from,
                            msg.permalink,
                            now,
                            now,
                        ),
                    )
                    inserted += 1
                else:
                    # Never downgrade 'post'/'comment' to generic 'message' on ad-hoc reads
                    existing_kind = str(existing["kind"])
                    effective_kind = (
                        existing_kind
                        if existing_kind in ("post", "comment") and msg.kind == "message"
                        else msg.kind
                    )
                    changed = (
                        existing_kind != effective_kind
                        or existing["text"] != msg.text
                        or existing["edited_at"] != edited_iso
                        or existing["urls_json"] != urls_json
                        or existing["media_summary"] != msg.media_summary
                        or existing["permalink"] != msg.permalink
                        or int(existing["thread_root_post_id"]) != msg.thread_root_post_id
                        or existing["reply_to_message_id"] != msg.reply_to_message_id
                    )
                    if changed:
                        self._conn.execute(
                            """
                            UPDATE messages
                            SET kind = ?,
                                thread_root_post_id = ?,
                                reply_to_message_id = ?,
                                discussion_chat_id = COALESCE(?, discussion_chat_id),
                                discussion_root_message_id = COALESCE(?, discussion_root_message_id),
                                author_id = COALESCE(?, author_id),
                                author_name = COALESCE(?, author_name),
                                author_username = COALESCE(?, author_username),
                                edited_at = ?,
                                text = ?,
                                urls_json = ?,
                                media_summary = ?,
                                forward_from = COALESCE(?, forward_from),
                                permalink = COALESCE(?, permalink),
                                updated_at = ?
                            WHERE source_key = ? AND chat_id = ? AND message_id = ?
                            """,
                            (
                                effective_kind,
                                msg.thread_root_post_id,
                                msg.reply_to_message_id,
                                msg.discussion_chat_id,
                                msg.discussion_root_message_id,
                                msg.author_id,
                                msg.author_name,
                                msg.author_username,
                                edited_iso,
                                msg.text,
                                urls_json,
                                msg.media_summary,
                                msg.forward_from,
                                msg.permalink,
                                now,
                                msg.source_key,
                                msg.chat_id,
                                msg.message_id,
                            ),
                        )
                        updated += 1

        return inserted, updated

    def apply_batches(self, batches: list[SyncBatch]) -> SyncSummary:
        """Persist collected batches and advance full-sync cursors safely."""
        summary = SyncSummary(sources_checked=len(batches))
        for batch in batches:
            self.upsert_source(batch.source)
            inserted, updated = self.upsert_messages(batch.messages)
            ch_cursor, disc_cursor = self.advance_cursors(
                batch.source.source_key,
                channel_last_message_id=batch.new_channel_last_message_id,
                discussion_last_message_id=batch.new_discussion_last_message_id,
            )
            summary.messages_fetched += len(batch.messages)
            summary.messages_inserted += inserted
            summary.messages_updated += updated
            summary.sources.append(
                SourceSyncDetail(
                    source_key=batch.source.source_key,
                    channel_identifier=batch.source.channel_identifier,
                    channel_title=batch.source.channel_title,
                    messages_fetched=len(batch.messages),
                    messages_inserted=inserted,
                    messages_updated=updated,
                    channel_cursor=ch_cursor,
                    discussion_cursor=disc_cursor,
                )
            )
        summary.pending_threads_count = len(self.get_pending_threads())
        return summary

    def record_quick_read(
        self,
        source: SourceMetadata,
        messages: list[CollectedMessage],
    ) -> tuple[int, int, int]:
        """Store messages seen via read_recent_messages and advance only last_read_message_id.

        Returns (inserted, updated, new_read_cursor).
        """
        self.upsert_source(source)
        inserted, updated = self.upsert_messages(messages)
        max_id = max((m.message_id for m in messages), default=None)
        new_cursor = self.advance_read_cursor(source.source_key, max_id)
        return inserted, updated, new_cursor

    def count_messages(self, source_key: str | None = None) -> int:
        if source_key is None:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM messages").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE source_key = ?",
                (source_key,),
            ).fetchone()
        return int(row["cnt"])

    def get_thread(self, thread_key: str) -> ThreadBundle | None:
        """Load any stored thread by '<source_key>:<post_id>'."""
        if ":" not in thread_key:
            return None
        source_key, post_id_raw = thread_key.rsplit(":", 1)
        try:
            post_id = int(post_id_raw)
        except ValueError:
            return None

        source = self.get_source(source_key)
        if source is None:
            return None

        post_row = self._conn.execute(
            """
            SELECT * FROM messages
            WHERE source_key = ? AND kind = 'post' AND message_id = ?
            LIMIT 1
            """,
            (source_key, post_id),
        ).fetchone()
        if post_row is None:
            return None

        return self._build_bundle(source, post_row)

    def get_pending_threads(self, chat_or_key: str | None = None) -> list[ThreadBundle]:
        """Return threads that have never been processed or received new comments/edits."""
        params: list[object] = []
        where_clause = "WHERE m.kind = 'post'"
        if chat_or_key is not None:
            resolved = self.resolve_stored_source_key(chat_or_key)
            where_clause += " AND m.source_key = ?"
            params.append(resolved)

        post_rows = self._conn.execute(
            f"""
            SELECT m.*
            FROM messages m
            {where_clause}
            ORDER BY m.posted_at ASC, m.message_id ASC
            """,
            params,
        ).fetchall()

        sources_cache: dict[str, SourceMetadata] = {}
        pending: list[ThreadBundle] = []

        for post_row in post_rows:
            skey = str(post_row["source_key"])
            if skey not in sources_cache:
                src = self.get_source(skey)
                if src is None:
                    continue
                sources_cache[skey] = src

            bundle = self._build_bundle(sources_cache[skey], post_row)
            if not bundle.has_prior_processing or bundle.new_message_ids:
                pending.append(bundle)

        return pending

    def _build_bundle(self, source: SourceMetadata, post_row: sqlite3.Row) -> ThreadBundle:
        root_post = self._row_to_message(post_row)
        thread_key = f"{source.source_key}:{root_post.message_id}"

        comment_rows = self._conn.execute(
            """
            SELECT *
            FROM messages
            WHERE source_key = ?
              AND thread_root_post_id = ?
              AND kind = 'comment'
            ORDER BY posted_at ASC, message_id ASC
            """,
            (source.source_key, root_post.message_id),
        ).fetchall()
        comments = [self._row_to_message(r) for r in comment_rows]

        proc_row = self._conn.execute(
            "SELECT * FROM processed_threads WHERE thread_key = ?",
            (thread_key,),
        ).fetchone()

        if proc_row is None:
            new_ids = [root_post.message_id] + [c.message_id for c in comments]
            return ThreadBundle(
                source=source,
                root_post=root_post,
                comments=comments,
                new_message_ids=new_ids,
                has_prior_processing=False,
                previously_processed_max_comment_id=0,
                previously_processed_post_edited_at=None,
            )

        prev_max_comment = int(proc_row["last_processed_comment_id"])
        prev_edited_at = _parse_iso(proc_row["last_processed_post_edited_at"])

        new_comments = [c for c in comments if c.message_id > prev_max_comment]
        post_edited = root_post.edited_at is not None and (
            prev_edited_at is None or root_post.edited_at > prev_edited_at
        )
        new_ids = ([root_post.message_id] if post_edited else []) + [c.message_id for c in new_comments]
        return ThreadBundle(
            source=source,
            root_post=root_post,
            comments=comments,
            new_message_ids=new_ids,
            has_prior_processing=True,
            previously_processed_max_comment_id=prev_max_comment,
            previously_processed_post_edited_at=prev_edited_at,
        )

    def mark_thread_processed(
        self,
        thread_key: str,
        *,
        status: str = "processed",
        note: str = "",
    ) -> ThreadBundle:
        """Mark a thread as processed up to its latest stored comment ID."""
        bundle = self.get_thread(thread_key)
        if bundle is None:
            raise KeyError(f"Thread not found: {thread_key}")

        now = _iso_or_none(datetime.now(UTC))
        self._conn.execute(
            """
            INSERT INTO processed_threads (
                thread_key, source_key, root_post_id,
                last_processed_comment_id, last_processed_post_edited_at,
                last_processed_at, status, note
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_key) DO UPDATE SET
                last_processed_comment_id = MAX(
                    processed_threads.last_processed_comment_id,
                    excluded.last_processed_comment_id
                ),
                last_processed_post_edited_at = COALESCE(
                    excluded.last_processed_post_edited_at,
                    processed_threads.last_processed_post_edited_at
                ),
                last_processed_at = excluded.last_processed_at,
                status = excluded.status,
                note = excluded.note
            """,
            (
                bundle.thread_key,
                bundle.source.source_key,
                bundle.root_post.message_id,
                bundle.max_comment_id,
                _iso_or_none(bundle.root_post.edited_at),
                now,
                status,
                note,
            ),
        )
        self._conn.commit()
        return bundle

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> SourceMetadata:
        return SourceMetadata(
            source_key=str(row["source_key"]),
            channel_identifier=str(row["channel_identifier"]),
            channel_id=int(row["channel_id"]),
            channel_username=row["channel_username"],
            channel_title=row["channel_title"],
            discussion_chat_id=(
                int(row["discussion_chat_id"]) if row["discussion_chat_id"] is not None else None
            ),
            discussion_username=row["discussion_username"],
            discussion_title=row["discussion_title"],
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> CollectedMessage:
        return CollectedMessage(
            source_key=str(row["source_key"]),
            chat_id=int(row["chat_id"]),
            message_id=int(row["message_id"]),
            kind=row["kind"],
            thread_root_post_id=int(row["thread_root_post_id"]),
            reply_to_message_id=(
                int(row["reply_to_message_id"]) if row["reply_to_message_id"] is not None else None
            ),
            discussion_chat_id=(
                int(row["discussion_chat_id"]) if row["discussion_chat_id"] is not None else None
            ),
            discussion_root_message_id=(
                int(row["discussion_root_message_id"])
                if row["discussion_root_message_id"] is not None
                else None
            ),
            author_id=int(row["author_id"]) if row["author_id"] is not None else None,
            author_name=row["author_name"],
            author_username=row["author_username"],
            posted_at=_parse_iso(row["posted_at"]) or datetime.now(UTC),
            edited_at=_parse_iso(row["edited_at"]),
            text=str(row["text"] or ""),
            urls=json.loads(row["urls_json"] or "[]"),
            media_summary=row["media_summary"],
            forward_from=row["forward_from"],
            permalink=row["permalink"],
        )
