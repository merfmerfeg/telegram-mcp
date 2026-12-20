"""Shared collector abstractions and message normalization helpers."""

from __future__ import annotations

import re
from typing import Protocol

from telegram_mcp.models import SyncBatch
from telegram_mcp.storage import StateStore

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")


class CollectorError(Exception):
    """Raised when a collector fails to connect or fetch messages."""


class Collector(Protocol):
    """Source collector returning incremental message batches for requested chats."""

    async def collect(
        self,
        store: StateStore,
        *,
        chats: list[str] | None = None,
        lookback_days: int | None = None,
        include_comments: bool | None = None,
    ) -> list[SyncBatch]:
        """Collect new messages for requested chats using stored sync cursors."""
        ...


def extract_urls_from_text(text: str) -> list[str]:
    """Extract unique HTTP(S) URLs from plain message text."""
    seen: set[str] = set()
    urls: list[str] = []
    for match in _URL_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?)]}")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def build_post_permalink(
    channel_id: int,
    post_id: int,
    channel_username: str | None = None,
) -> str:
    """Build canonical Telegram link to a channel post."""
    if channel_username:
        return f"https://t.me/{channel_username.lstrip('@')}/{post_id}"
    bare_id = _strip_channel_prefix(channel_id)
    return f"https://t.me/c/{bare_id}/{post_id}"


def build_comment_permalink(
    channel_id: int,
    post_id: int,
    comment_id: int,
    channel_username: str | None = None,
    discussion_chat_id: int | None = None,
    discussion_username: str | None = None,
) -> str:
    """Build canonical Telegram link to a discussion comment."""
    if channel_username:
        return f"https://t.me/{channel_username.lstrip('@')}/{post_id}?comment={comment_id}"
    if discussion_username:
        return f"https://t.me/{discussion_username.lstrip('@')}/{comment_id}"
    if discussion_chat_id is not None:
        return f"https://t.me/c/{_strip_channel_prefix(discussion_chat_id)}/{comment_id}"
    return f"https://t.me/c/{_strip_channel_prefix(channel_id)}/{post_id}?comment={comment_id}"


def _strip_channel_prefix(chat_id: int) -> str:
    raw = str(abs(chat_id))
    if raw.startswith("100") and len(raw) > 10:
        return raw[3:]
    return raw
