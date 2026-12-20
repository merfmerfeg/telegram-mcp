"""Core data models for read-only Telegram collection and MCP responses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class CollectedMessage(BaseModel):
    """A single Telegram channel post, discussion comment, or chat message."""

    source_key: str
    chat_id: int
    message_id: int
    kind: Literal["post", "comment", "message"]
    thread_root_post_id: int
    reply_to_message_id: int | None = None
    discussion_chat_id: int | None = None
    discussion_root_message_id: int | None = None
    author_id: int | None = None
    author_name: str | None = None
    author_username: str | None = None
    posted_at: datetime
    edited_at: datetime | None = None
    text: str = ""
    urls: list[str] = Field(default_factory=list)
    media_summary: str | None = None
    forward_from: str | None = None
    permalink: str | None = None


class SourceMetadata(BaseModel):
    """Resolved metadata for a Telegram channel and its linked discussion group."""

    source_key: str
    channel_identifier: str
    channel_id: int
    channel_username: str | None = None
    channel_title: str | None = None
    discussion_chat_id: int | None = None
    discussion_username: str | None = None
    discussion_title: str | None = None


class SyncBatch(BaseModel):
    """Incremental batch returned by a collector for one source."""

    source: SourceMetadata
    messages: list[CollectedMessage] = Field(default_factory=list)
    new_channel_last_message_id: int | None = None
    new_discussion_last_message_id: int | None = None


class ThreadBundle(BaseModel):
    """A full discussion thread assembled from stored posts and comments."""

    source: SourceMetadata
    root_post: CollectedMessage
    comments: list[CollectedMessage] = Field(default_factory=list)
    new_message_ids: list[int] = Field(default_factory=list)
    has_prior_processing: bool = False
    previously_processed_max_comment_id: int = 0
    previously_processed_post_edited_at: datetime | None = None

    @property
    def thread_key(self) -> str:
        return f"{self.source.source_key}:{self.root_post.message_id}"

    @property
    def max_comment_id(self) -> int:
        if not self.comments:
            return 0
        return max(msg.message_id for msg in self.comments)

    @property
    def total_text_chars(self) -> int:
        parts = [self.root_post.text] + [c.text for c in self.comments]
        return sum(len(part.strip()) for part in parts)


class DialogSummary(BaseModel):
    """Summary of an accessible Telegram channel, group, or chat."""

    id: int
    title: str
    username: str | None = None
    kind: Literal["channel", "supergroup", "group", "user", "unknown"] = "unknown"
    identifier: str
    unread_count: int = 0


class SourceSyncDetail(BaseModel):
    """Per-source result from an incremental sync."""

    source_key: str
    channel_identifier: str
    channel_title: str | None = None
    messages_fetched: int = 0
    messages_inserted: int = 0
    messages_updated: int = 0
    channel_cursor: int = 0
    discussion_cursor: int = 0


class SyncSummary(BaseModel):
    """Aggregate summary of a sync run."""

    sources_checked: int = 0
    messages_fetched: int = 0
    messages_inserted: int = 0
    messages_updated: int = 0
    pending_threads_count: int = 0
    sources: list[SourceSyncDetail] = Field(default_factory=list)
