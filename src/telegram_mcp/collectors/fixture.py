"""Synthetic JSON fixture collector for offline testing and crash-recovery checks."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from telegram_mcp.collectors.base import (
    CollectorError,
    build_comment_permalink,
    build_post_permalink,
    extract_urls_from_text,
)
from telegram_mcp.config import normalize_chat_key
from telegram_mcp.models import CollectedMessage, DialogSummary, SourceMetadata, SyncBatch
from telegram_mcp.storage import StateStore


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class FixtureCollector:
    """Reads synthetic channel posts and comments from a JSON fixture file."""

    def __init__(
        self,
        fixture_path: str | Path,
        *,
        ignore_cursors: bool = False,
        fail_after_messages: int | None = None,
    ) -> None:
        self.fixture_path = Path(fixture_path)
        self.ignore_cursors = ignore_cursors
        self.fail_after_messages = fail_after_messages

    def _load_payload(self) -> dict:
        if not self.fixture_path.exists():
            raise CollectorError(f"Fixture file not found: {self.fixture_path}")
        try:
            payload = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise CollectorError(f"Failed to read fixture JSON {self.fixture_path}: {exc}") from exc
        if not isinstance(payload.get("sources"), list):
            raise CollectorError("Fixture JSON must contain a top-level 'sources' list.")
        return payload

    async def collect(
        self,
        store: StateStore,
        *,
        chats: list[str] | None = None,
        lookback_days: int | None = None,
        include_comments: bool | None = None,
    ) -> list[SyncBatch]:
        del lookback_days
        payload = self._load_payload()
        fetch_comments = True if include_comments is None else include_comments
        wanted = {normalize_chat_key(c) for c in (chats or []) if c.strip()}

        batches: list[SyncBatch] = []
        emitted_count = 0

        for src_data in payload["sources"]:
            source = self._parse_source(src_data)
            if wanted and source.source_key.lower() not in wanted and str(source.channel_id) not in wanted:
                continue

            channel_cursor, discussion_cursor = (
                (0, 0) if self.ignore_cursors else store.get_source_cursors(source.source_key)
            )
            messages: list[CollectedMessage] = []
            max_channel_id = channel_cursor
            max_discussion_id = discussion_cursor

            for post in src_data.get("posts", []):
                post_id = int(post["message_id"])
                edited_at = _parse_dt(post["edited_at"]) if post.get("edited_at") else None
                if not self.ignore_cursors and post_id <= channel_cursor and edited_at is None:
                    continue

                messages.append(self._parse_post(source, post))
                max_channel_id = max(max_channel_id, post_id)
                emitted_count += 1
                if self.fail_after_messages is not None and emitted_count >= self.fail_after_messages:
                    store.upsert_source(source)
                    store.upsert_messages(messages)
                    raise CollectorError("Simulated mid-run collector failure.")

            if fetch_comments:
                for comment in src_data.get("comments", []):
                    comment_id = int(comment["message_id"])
                    if not self.ignore_cursors and comment_id <= discussion_cursor:
                        continue

                    messages.append(self._parse_comment(source, comment))
                    max_discussion_id = max(max_discussion_id, comment_id)
                    emitted_count += 1
                    if self.fail_after_messages is not None and emitted_count >= self.fail_after_messages:
                        store.upsert_source(source)
                        store.upsert_messages(messages)
                        raise CollectorError("Simulated mid-run collector failure.")

            batches.append(
                SyncBatch(
                    source=source,
                    messages=messages,
                    new_channel_last_message_id=max_channel_id or None,
                    new_discussion_last_message_id=max_discussion_id or None,
                )
            )

        return batches

    async def list_dialogs(
        self,
        *,
        limit: int = 50,
        kind_filter: str | None = None,
        search: str | None = None,
    ) -> list[DialogSummary]:
        payload = self._load_payload()
        results: list[DialogSummary] = []
        search_lower = (search or "").strip().lower()
        for src_data in payload["sources"]:
            source = self._parse_source(src_data)
            if kind_filter and kind_filter != "channel":
                continue
            title = source.channel_title or source.channel_identifier
            if (
                search_lower
                and search_lower not in title.lower()
                and search_lower not in source.source_key.lower()
            ):
                continue
            results.append(
                DialogSummary(
                    id=source.channel_id,
                    title=title,
                    username=source.channel_username,
                    kind="channel",
                    identifier=source.channel_identifier,
                )
            )
            if len(results) >= limit:
                break
        return results

    async def read_recent_messages(
        self,
        chat: str,
        *,
        limit: int = 25,
        only_new: bool = False,
        store: StateStore | None = None,
    ) -> tuple[SourceMetadata, list[CollectedMessage], int, int]:
        payload = self._load_payload()
        target = normalize_chat_key(chat)
        for src_data in payload["sources"]:
            source = self._parse_source(src_data)
            if target not in {source.source_key.lower(), str(source.channel_id)}:
                continue

            previous_cursor = store.get_read_cursor(source.source_key) if store is not None else 0
            raw_posts = [self._parse_post(source, p) for p in src_data.get("posts", [])]
            # Convert to generic messages for quick-read storage (upsert preserves existing 'post' kind)
            generic = [m.model_copy(update={"kind": "message"}) for m in raw_posts]

            if only_new and previous_cursor > 0:
                selected = [m for m in generic if m.message_id > previous_cursor]
                selected.sort(key=lambda m: (m.posted_at, m.message_id))
                selected = selected[:limit]
            else:
                generic.sort(key=lambda m: (m.posted_at, m.message_id), reverse=True)
                selected = generic[:limit]

            new_cursor = previous_cursor
            if store is not None:
                _, _, new_cursor = store.record_quick_read(source, selected)
            elif selected:
                new_cursor = max(previous_cursor, max(m.message_id for m in selected))
            return source, selected, previous_cursor, new_cursor

        raise CollectorError(f"Fixture chat not found: {chat}")

    async def search_messages(
        self,
        query: str,
        *,
        chat: str | None = None,
        limit: int = 25,
    ) -> list[CollectedMessage]:
        payload = self._load_payload()
        q = query.strip().lower()
        target = normalize_chat_key(chat) if chat else None
        matches: list[CollectedMessage] = []
        for src_data in payload["sources"]:
            source = self._parse_source(src_data)
            if target and target not in {source.source_key.lower(), str(source.channel_id)}:
                continue
            all_msgs = [self._parse_post(source, p) for p in src_data.get("posts", [])] + [
                self._parse_comment(source, c) for c in src_data.get("comments", [])
            ]
            for msg in all_msgs:
                if q in msg.text.lower():
                    matches.append(msg)
        matches.sort(key=lambda m: (m.posted_at, m.message_id), reverse=True)
        return matches[:limit]

    @staticmethod
    def _parse_source(src_data: dict) -> SourceMetadata:
        return SourceMetadata(
            source_key=str(src_data["source_key"]),
            channel_identifier=str(src_data.get("channel_identifier") or f"@{src_data['source_key']}"),
            channel_id=int(src_data["channel_id"]),
            channel_username=src_data.get("channel_username"),
            channel_title=src_data.get("channel_title"),
            discussion_chat_id=(
                int(src_data["discussion_chat_id"])
                if src_data.get("discussion_chat_id") is not None
                else None
            ),
            discussion_username=src_data.get("discussion_username"),
            discussion_title=src_data.get("discussion_title"),
        )

    @staticmethod
    def _parse_post(source: SourceMetadata, post: dict) -> CollectedMessage:
        post_id = int(post["message_id"])
        text = str(post.get("text") or "")
        urls = list(dict.fromkeys([*post.get("urls", []), *extract_urls_from_text(text)]))
        permalink = post.get("permalink") or build_post_permalink(
            channel_id=source.channel_id,
            post_id=post_id,
            channel_username=source.channel_username,
        )
        return CollectedMessage(
            source_key=source.source_key,
            chat_id=source.channel_id,
            message_id=post_id,
            kind="post",
            thread_root_post_id=post_id,
            discussion_chat_id=source.discussion_chat_id,
            discussion_root_message_id=(
                int(post["discussion_root_message_id"])
                if post.get("discussion_root_message_id") is not None
                else None
            ),
            author_name=post.get("author_name"),
            author_username=post.get("author_username"),
            posted_at=_parse_dt(post["posted_at"]),
            edited_at=_parse_dt(post["edited_at"]) if post.get("edited_at") else None,
            text=text,
            urls=urls,
            media_summary=post.get("media_summary"),
            forward_from=post.get("forward_from"),
            permalink=permalink,
        )

    @staticmethod
    def _parse_comment(source: SourceMetadata, comment: dict) -> CollectedMessage:
        comment_id = int(comment["message_id"])
        root_post_id = int(comment["thread_root_post_id"])
        discussion_chat_id = source.discussion_chat_id or source.channel_id
        text = str(comment.get("text") or "")
        urls = list(dict.fromkeys([*comment.get("urls", []), *extract_urls_from_text(text)]))
        permalink = comment.get("permalink") or build_comment_permalink(
            channel_id=source.channel_id,
            post_id=root_post_id,
            comment_id=comment_id,
            channel_username=source.channel_username,
            discussion_chat_id=source.discussion_chat_id,
            discussion_username=source.discussion_username,
        )
        return CollectedMessage(
            source_key=source.source_key,
            chat_id=discussion_chat_id,
            message_id=comment_id,
            kind="comment",
            thread_root_post_id=root_post_id,
            reply_to_message_id=(
                int(comment["reply_to_message_id"])
                if comment.get("reply_to_message_id") is not None
                else None
            ),
            discussion_chat_id=source.discussion_chat_id,
            discussion_root_message_id=(
                int(comment["discussion_root_message_id"])
                if comment.get("discussion_root_message_id") is not None
                else None
            ),
            author_name=comment.get("author_name"),
            author_username=comment.get("author_username"),
            posted_at=_parse_dt(comment["posted_at"]),
            edited_at=_parse_dt(comment["edited_at"]) if comment.get("edited_at") else None,
            text=text,
            urls=urls,
            media_summary=comment.get("media_summary"),
            permalink=permalink,
        )
