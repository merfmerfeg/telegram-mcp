"""Strictly read-only Telegram Client API (MTProto) service powered by Telethon."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.types import (
    Channel,
    Chat,
    Message,
    MessageEntityTextUrl,
    MessageEntityUrl,
    PeerChannel,
    User,
)

from telegram_mcp.collectors.base import (
    CollectorError,
    build_comment_permalink,
    build_post_permalink,
    extract_urls_from_text,
)
from telegram_mcp.config import AppConfig, normalize_chat_key
from telegram_mcp.models import CollectedMessage, DialogSummary, SourceMetadata, SyncBatch
from telegram_mcp.storage import StateStore

logger = logging.getLogger(__name__)


def build_telegram_client(config: AppConfig) -> TelegramClient:
    """Create a Telethon client using StringSession or local .session file."""
    api_id, api_hash = config.telegram.resolve_credentials()
    session_string = config.telegram.resolve_session_string()
    if session_string:
        session: Any = StringSession(session_string)
    else:
        session_path = config.resolve_path(config.telegram.session_path)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        session = str(session_path)
    return TelegramClient(session, api_id, api_hash)


async def authenticate_telegram_cli(
    config: AppConfig,
    *,
    print_session_string: bool = False,
) -> dict[str, Any]:
    """Run interactive terminal Telegram login and persist the local session."""
    api_id, api_hash = config.telegram.resolve_credentials()
    if print_session_string:
        client = TelegramClient(StringSession(), api_id, api_hash)
    else:
        session_path = config.resolve_path(config.telegram.session_path)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        client = TelegramClient(str(session_path), api_id, api_hash)

    await client.start()
    try:
        me = await client.get_me()
        return {
            "id": getattr(me, "id", None),
            "username": getattr(me, "username", None),
            "first_name": getattr(me, "first_name", None),
            "session_path": (
                None if print_session_string else str(config.resolve_path(config.telegram.session_path))
            ),
            "session_string": client.session.save() if print_session_string else None,
        }
    finally:
        await client.disconnect()


@dataclass
class _PendingWebLogin:
    client: TelegramClient
    phone: str
    phone_code_hash: str
    awaiting_password: bool = False


class TelegramWebAuthManager:
    """Manages multi-step Telethon sign-in (phone -> code -> optional 2FA) for the local Web UI."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pending: _PendingWebLogin | None = None

    async def cancel(self) -> None:
        async with self._lock:
            await self._cleanup_pending()

    async def _cleanup_pending(self) -> None:
        if self._pending is not None:
            try:
                await self._pending.client.disconnect()
            except Exception:
                pass
            self._pending = None

    async def get_status(self, config: AppConfig) -> dict[str, Any]:
        session_path = config.resolve_path(config.telegram.session_path)
        has_creds = config.telegram.has_credentials()
        has_session_string = bool(config.telegram.resolve_session_string())
        has_session_file = session_path.exists()

        status: dict[str, Any] = {
            "has_credentials": has_creds,
            "api_id": config.telegram.get_api_id_display(),
            "api_hash_set": bool(has_creds),
            "session_mode": "string_env" if has_session_string else "file",
            "session_path": str(session_path),
            "session_exists": has_session_string or has_session_file,
            "authorized": False,
            "account": None,
            "login_step": (
                "password"
                if (self._pending and self._pending.awaiting_password)
                else ("code" if self._pending else "idle")
            ),
        }
        if not has_creds or not (has_session_string or has_session_file):
            return status

        if self._pending is not None:
            return status

        try:
            client = build_telegram_client(config)
            await client.connect()
            try:
                if await client.is_user_authorized():
                    me = await client.get_me()
                    status["authorized"] = True
                    status["account"] = {
                        "id": getattr(me, "id", None),
                        "username": getattr(me, "username", None),
                        "first_name": getattr(me, "first_name", None),
                    }
            finally:
                await client.disconnect()
        except Exception as exc:
            status["error"] = str(exc)
        return status

    async def send_code(self, config: AppConfig, phone: str) -> dict[str, Any]:
        clean_phone = phone.strip()
        if not clean_phone:
            raise CollectorError("Phone number is required (example: +15551234567).")

        async with self._lock:
            await self._cleanup_pending()
            api_id, api_hash = config.telegram.resolve_credentials()
            session_path = config.resolve_path(config.telegram.session_path)
            session_path.parent.mkdir(parents=True, exist_ok=True)
            client = TelegramClient(str(session_path), api_id, api_hash)
            await client.connect()
            try:
                if await client.is_user_authorized():
                    me = await client.get_me()
                    await client.disconnect()
                    return {
                        "status": "authorized",
                        "account": {
                            "id": getattr(me, "id", None),
                            "username": getattr(me, "username", None),
                            "first_name": getattr(me, "first_name", None),
                        },
                    }
                sent = await client.send_code_request(clean_phone)
                self._pending = _PendingWebLogin(
                    client=client,
                    phone=clean_phone,
                    phone_code_hash=sent.phone_code_hash,
                    awaiting_password=False,
                )
                return {"status": "code_sent"}
            except Exception as exc:
                await client.disconnect()
                raise CollectorError(f"Failed to send Telegram login code: {exc}") from exc

    async def verify_code(self, code: str) -> dict[str, Any]:
        clean_code = code.strip().replace(" ", "").replace("-", "")
        if not clean_code:
            raise CollectorError("Login code is required.")

        async with self._lock:
            if self._pending is None:
                raise CollectorError("No active login attempt. Enter your phone number first.")
            pending = self._pending
            try:
                await pending.client.sign_in(
                    phone=pending.phone,
                    code=clean_code,
                    phone_code_hash=pending.phone_code_hash,
                )
                me = await pending.client.get_me()
                await self._cleanup_pending()
                return {
                    "status": "authorized",
                    "account": {
                        "id": getattr(me, "id", None),
                        "username": getattr(me, "username", None),
                        "first_name": getattr(me, "first_name", None),
                    },
                }
            except SessionPasswordNeededError:
                pending.awaiting_password = True
                return {"status": "password_required"}
            except PhoneCodeInvalidError as exc:
                raise CollectorError("Invalid login code. Please try again.") from exc
            except PhoneCodeExpiredError as exc:
                await self._cleanup_pending()
                raise CollectorError("Login code expired. Request a new code.") from exc
            except Exception as exc:
                raise CollectorError(f"Telegram sign-in failed: {exc}") from exc

    async def verify_password(self, password: str) -> dict[str, Any]:
        if not password:
            raise CollectorError("2FA cloud password is required.")

        async with self._lock:
            if self._pending is None or not self._pending.awaiting_password:
                raise CollectorError("No pending 2FA password step.")
            pending = self._pending
            try:
                await pending.client.sign_in(password=password)
                me = await pending.client.get_me()
                await self._cleanup_pending()
                return {
                    "status": "authorized",
                    "account": {
                        "id": getattr(me, "id", None),
                        "username": getattr(me, "username", None),
                        "first_name": getattr(me, "first_name", None),
                    },
                }
            except PasswordHashInvalidError as exc:
                raise CollectorError("Incorrect 2FA password. Please try again.") from exc
            except Exception as exc:
                raise CollectorError(f"2FA sign-in failed: {exc}") from exc

    async def clear_local_session(self, config: AppConfig) -> None:
        async with self._lock:
            await self._cleanup_pending()
            session_path = config.resolve_path(config.telegram.session_path)
            for candidate in (
                session_path,
                session_path.with_name(session_path.name + "-journal"),
                session_path.with_name(session_path.name + "-wal"),
                session_path.with_name(session_path.name + "-shm"),
            ):
                if candidate.exists():
                    candidate.unlink()


class TelegramReadOnlyService:
    """Read-only Telegram Client API service for on-demand syncing, browsing, and searching."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    async def _connect_authorized(self) -> TelegramClient:
        client = build_telegram_client(self.config)
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise CollectorError(
                "Telegram session is not authorized. Open 'telegram-mcp ui' or run "
                "'telegram-mcp auth' to sign in first."
            )
        return client

    async def _polite_delay(self) -> None:
        delay = self.config.telegram.request_delay_seconds
        if delay > 0:
            await asyncio.sleep(delay)

    async def _call_with_flood_retry(self, coro_factory: Any) -> Any:
        try:
            return await coro_factory()
        except FloodWaitError as exc:
            max_wait = self.config.telegram.max_flood_wait_seconds
            if exc.seconds <= max_wait:
                logger.warning("Telegram FloodWait for %ss; sleeping before retry.", exc.seconds)
                await asyncio.sleep(exc.seconds + 1)
                return await coro_factory()
            raise CollectorError(
                f"Telegram requested FloodWait of {exc.seconds}s (exceeds limit {max_wait}s)."
            ) from exc

    async def _resolve_entity(self, client: TelegramClient, identifier: str) -> Any:
        raw = identifier.strip()
        for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
            if raw.lower().startswith(prefix):
                raw = raw[len(prefix) :].strip("/")
        target: Any = raw
        if raw.lstrip("-").isdigit():
            target = int(raw)
        return await self._call_with_flood_retry(lambda: client.get_entity(target))

    async def list_dialogs(
        self,
        *,
        limit: int = 50,
        kind_filter: str | None = None,
        search: str | None = None,
    ) -> list[DialogSummary]:
        client = await self._connect_authorized()
        try:
            results: list[DialogSummary] = []
            search_lower = (search or "").strip().lower()
            async for dialog in client.iter_dialogs(limit=max(limit * 4, 200)):
                entity = dialog.entity
                kind = _classify_entity(entity)
                if kind_filter and kind != kind_filter:
                    continue
                title = dialog.name or getattr(entity, "title", None) or str(dialog.id)
                username = getattr(entity, "username", None)
                if search_lower:
                    haystack = f"{title} {username or ''} {dialog.id}".lower()
                    if search_lower not in haystack:
                        continue
                identifier = f"@{username}" if username else str(dialog.id)
                results.append(
                    DialogSummary(
                        id=int(dialog.id),
                        title=title,
                        username=username,
                        kind=kind,
                        identifier=identifier,
                        unread_count=int(dialog.unread_count or 0),
                    )
                )
                if len(results) >= limit:
                    break
            return results
        finally:
            await client.disconnect()

    async def read_recent_messages(
        self,
        chat: str,
        *,
        limit: int = 25,
        only_new: bool = False,
        store: StateStore | None = None,
    ) -> tuple[SourceMetadata, list[CollectedMessage], int, int]:
        """Read recent or strictly new messages from any accessible chat and update read cursor."""
        client = await self._connect_authorized()
        try:
            entity = await self._resolve_entity(client, chat)
            source = _entity_to_source(chat, entity)
            previous_cursor = store.get_read_cursor(source.source_key) if store is not None else 0

            messages: list[CollectedMessage] = []
            if only_new and previous_cursor > 0:
                async for msg in client.iter_messages(
                    entity,
                    min_id=previous_cursor,
                    reverse=True,
                    limit=limit,
                ):
                    if isinstance(msg, Message) and _has_useful_content(msg):
                        messages.append(_normalize_generic_message(source, msg))
            else:
                async for msg in client.iter_messages(entity, limit=limit):
                    if isinstance(msg, Message) and _has_useful_content(msg):
                        messages.append(_normalize_generic_message(source, msg))

            new_cursor = previous_cursor
            if store is not None:
                _, _, new_cursor = store.record_quick_read(source, messages)
            elif messages:
                new_cursor = max(previous_cursor, max(m.message_id for m in messages))
            return source, messages, previous_cursor, new_cursor
        finally:
            await client.disconnect()

    async def search_messages(
        self,
        query: str,
        *,
        chat: str | None = None,
        limit: int = 25,
    ) -> list[CollectedMessage]:
        clean_query = query.strip()
        if not clean_query:
            raise CollectorError("Search query cannot be empty.")

        client = await self._connect_authorized()
        try:
            entity = await self._resolve_entity(client, chat) if chat else None
            fallback_source = _entity_to_source(chat, entity) if (chat and entity is not None) else None
            results: list[CollectedMessage] = []
            async for msg in client.iter_messages(entity, search=clean_query, limit=limit):
                if not isinstance(msg, Message) or not _has_useful_content(msg):
                    continue
                src = fallback_source or _message_chat_to_source(msg)
                results.append(_normalize_generic_message(src, msg))
            return results
        finally:
            await client.disconnect()

    async def collect(
        self,
        store: StateStore,
        *,
        chats: list[str] | None = None,
        lookback_days: int | None = None,
        include_comments: bool | None = None,
    ) -> list[SyncBatch]:
        targets = [c.strip() for c in (chats or []) if c and c.strip()]
        if not targets:
            raise CollectorError(
                "Pass at least one channel or chat identifier in 'chats' "
                "(example: ['@my_channel'] or ['https://t.me/my_channel'])."
            )

        effective_lookback = lookback_days or self.config.telegram.initial_lookback_days
        effective_comments = (
            self.config.telegram.include_discussion_comments if include_comments is None else include_comments
        )

        client = await self._connect_authorized()
        try:
            batches: list[SyncBatch] = []
            for identifier in targets:
                batch = await self._collect_chat(
                    client,
                    identifier,
                    store,
                    lookback_days=effective_lookback,
                    include_comments=effective_comments,
                )
                batches.append(batch)
                await self._polite_delay()
            return batches
        finally:
            await client.disconnect()

    async def _collect_chat(
        self,
        client: TelegramClient,
        identifier: str,
        store: StateStore,
        *,
        lookback_days: int,
        include_comments: bool,
    ) -> SyncBatch:
        entity = await self._resolve_entity(client, identifier)
        chat_id = int(entity.id)
        username = getattr(entity, "username", None)
        title = getattr(entity, "title", None) or _format_sender_name(entity) or identifier
        source_key = (username or normalize_chat_key(identifier) or str(chat_id)).lower()
        is_broadcast = isinstance(entity, Channel) and bool(getattr(entity, "broadcast", False))

        discussion_entity = None
        discussion_chat_id: int | None = None
        discussion_username: str | None = None
        discussion_title: str | None = None

        if include_comments and is_broadcast:
            try:
                full = await self._call_with_flood_retry(lambda: client(GetFullChannelRequest(entity)))
                linked_id = getattr(full.full_chat, "linked_chat_id", None)
                if linked_id:
                    discussion_entity = await self._call_with_flood_retry(
                        lambda: client.get_entity(PeerChannel(linked_id))
                    )
                    discussion_chat_id = int(discussion_entity.id)
                    discussion_username = getattr(discussion_entity, "username", None)
                    discussion_title = getattr(discussion_entity, "title", None)
            except Exception as exc:
                logger.warning(
                    "Could not resolve linked discussion group for %s: %s",
                    source_key,
                    exc,
                )

        source = SourceMetadata(
            source_key=source_key,
            channel_identifier=f"@{username}" if username else identifier,
            channel_id=chat_id,
            channel_username=username,
            channel_title=title,
            discussion_chat_id=discussion_chat_id,
            discussion_username=discussion_username,
            discussion_title=discussion_title,
        )

        channel_cursor, discussion_cursor = store.get_source_cursors(source_key)
        max_posts = self.config.telegram.max_posts_per_run
        cutoff = datetime.now(UTC) - timedelta(days=lookback_days)

        collected: list[CollectedMessage] = []
        collected_post_ids: set[int] = set()
        max_channel_id = channel_cursor
        max_discussion_id = discussion_cursor

        # 1. Fetch posts/messages incrementally
        raw_messages: list[Message] = []
        if channel_cursor > 0:
            async for msg in client.iter_messages(
                entity,
                min_id=channel_cursor,
                reverse=True,
                limit=max_posts,
            ):
                if isinstance(msg, Message):
                    raw_messages.append(msg)
        else:
            async for msg in client.iter_messages(entity, limit=max_posts):
                if not isinstance(msg, Message):
                    continue
                if _ensure_utc(msg.date) < cutoff:
                    break
                raw_messages.append(msg)
            raw_messages.reverse()

        for msg in raw_messages:
            max_channel_id = max(max_channel_id, msg.id)
            if not _has_useful_content(msg):
                continue
            if is_broadcast:
                collected.append(_normalize_post(source, msg))
                collected_post_ids.add(msg.id)
            else:
                collected.append(_normalize_generic_message(source, msg))

        # 2. Fetch linked discussion group comments (including late comments on older posts)
        if include_comments and is_broadcast and discussion_entity is not None:
            disc_messages: list[Message] = []
            max_disc = self.config.telegram.max_discussion_messages_per_run
            if discussion_cursor > 0:
                async for msg in client.iter_messages(
                    discussion_entity,
                    min_id=discussion_cursor,
                    reverse=True,
                    limit=max_disc,
                ):
                    if isinstance(msg, Message):
                        disc_messages.append(msg)
            else:
                async for msg in client.iter_messages(discussion_entity, limit=max_disc):
                    if not isinstance(msg, Message):
                        continue
                    if _ensure_utc(msg.date) < cutoff:
                        break
                    disc_messages.append(msg)
                disc_messages.reverse()

            local_root_map: dict[int, int] = {}

            for msg in disc_messages:
                max_discussion_id = max(max_discussion_id, msg.id)

                fwd_post_id = _extract_forwarded_channel_post_id(msg, chat_id)
                if fwd_post_id is not None:
                    local_root_map[msg.id] = fwd_post_id
                    if discussion_chat_id is not None:
                        store.register_discussion_root(source_key, discussion_chat_id, msg.id, fwd_post_id)
                    continue

                if not _has_useful_content(msg):
                    continue

                reply_to = getattr(msg, "reply_to", None)
                if reply_to is None:
                    continue

                disc_root_id = getattr(reply_to, "reply_to_top_id", None) or getattr(
                    reply_to, "reply_to_msg_id", None
                )
                if not disc_root_id:
                    continue

                root_post_id = local_root_map.get(disc_root_id)
                if root_post_id is None and discussion_chat_id is not None:
                    root_post_id = store.resolve_channel_post_id(source_key, discussion_chat_id, disc_root_id)

                if root_post_id is None:
                    root_post_id = await self._resolve_older_discussion_root(
                        client=client,
                        discussion_entity=discussion_entity,
                        channel_id=chat_id,
                        disc_root_id=disc_root_id,
                    )
                    if root_post_id is not None and discussion_chat_id is not None:
                        local_root_map[disc_root_id] = root_post_id
                        store.register_discussion_root(
                            source_key, discussion_chat_id, disc_root_id, root_post_id
                        )

                if root_post_id is None:
                    continue

                if root_post_id not in collected_post_ids and not store.has_post(source_key, root_post_id):
                    orig_post = await self._fetch_single_post(client, entity, root_post_id)
                    if orig_post is not None:
                        collected.append(_normalize_post(source, orig_post))
                        collected_post_ids.add(root_post_id)

                collected.append(
                    _normalize_comment(
                        source=source,
                        msg=msg,
                        root_post_id=root_post_id,
                        discussion_root_message_id=disc_root_id,
                    )
                )

        # 3. Fallback thread scan if comments exist without an accessible linked discussion group
        elif (
            include_comments
            and is_broadcast
            and discussion_entity is None
            and self.config.telegram.fallback_thread_scan_posts > 0
        ):
            recent_posts = raw_messages[-self.config.telegram.fallback_thread_scan_posts :]
            for post_msg in recent_posts:
                replies_info = getattr(post_msg, "replies", None)
                if not replies_info or not getattr(replies_info, "comments", False):
                    continue
                try:
                    async for reply_msg in client.iter_messages(
                        entity,
                        reply_to=post_msg.id,
                        reverse=True,
                        limit=200,
                    ):
                        if not isinstance(reply_msg, Message) or not _has_useful_content(reply_msg):
                            continue
                        collected.append(
                            _normalize_comment(
                                source=source,
                                msg=reply_msg,
                                root_post_id=post_msg.id,
                                discussion_root_message_id=None,
                            )
                        )
                        max_discussion_id = max(max_discussion_id, reply_msg.id)
                    await self._polite_delay()
                except Exception as exc:
                    logger.warning(
                        "Fallback comment scan failed for %s post #%s: %s",
                        source_key,
                        post_msg.id,
                        exc,
                    )

        return SyncBatch(
            source=source,
            messages=collected,
            new_channel_last_message_id=max_channel_id or None,
            new_discussion_last_message_id=max_discussion_id or None,
        )

    async def _resolve_older_discussion_root(
        self,
        client: TelegramClient,
        discussion_entity: Any,
        channel_id: int,
        disc_root_id: int,
    ) -> int | None:
        try:
            root_msg = await self._call_with_flood_retry(
                lambda: client.get_messages(discussion_entity, ids=disc_root_id)
            )
            await self._polite_delay()
        except Exception as exc:
            logger.debug("Could not fetch discussion root #%s: %s", disc_root_id, exc)
            return None
        if isinstance(root_msg, Message):
            return _extract_forwarded_channel_post_id(root_msg, channel_id)
        return None

    async def _fetch_single_post(
        self,
        client: TelegramClient,
        channel_entity: Any,
        post_id: int,
    ) -> Message | None:
        try:
            msg = await self._call_with_flood_retry(lambda: client.get_messages(channel_entity, ids=post_id))
            await self._polite_delay()
        except Exception as exc:
            logger.debug("Could not fetch historical channel post #%s: %s", post_id, exc)
            return None
        return msg if isinstance(msg, Message) else None


def _classify_entity(entity: Any) -> str:
    if isinstance(entity, Channel):
        return "channel" if getattr(entity, "broadcast", False) else "supergroup"
    if isinstance(entity, Chat):
        return "group"
    if isinstance(entity, User):
        return "user"
    return "unknown"


def _entity_to_source(identifier: str, entity: Any) -> SourceMetadata:
    entity_id = int(getattr(entity, "id", 0))
    username = getattr(entity, "username", None)
    title = getattr(entity, "title", None) or _format_sender_name(entity) or identifier
    source_key = (username or str(entity_id)).lower()
    return SourceMetadata(
        source_key=source_key,
        channel_identifier=f"@{username}" if username else identifier,
        channel_id=entity_id,
        channel_username=username,
        channel_title=title,
    )


def _message_chat_to_source(msg: Message) -> SourceMetadata:
    chat = getattr(msg, "chat", None)
    chat_id = int(getattr(msg, "chat_id", 0) or getattr(chat, "id", 0) or 0)
    username = getattr(chat, "username", None) if chat else None
    title = getattr(chat, "title", None) if chat else None
    return SourceMetadata(
        source_key=(username or str(chat_id)).lower(),
        channel_identifier=f"@{username}" if username else str(chat_id),
        channel_id=chat_id,
        channel_username=username,
        channel_title=title or str(chat_id),
    )


def _normalize_post(source: SourceMetadata, msg: Message) -> CollectedMessage:
    text = msg.message or ""
    return CollectedMessage(
        source_key=source.source_key,
        chat_id=source.channel_id,
        message_id=msg.id,
        kind="post",
        thread_root_post_id=msg.id,
        discussion_chat_id=source.discussion_chat_id,
        author_name=source.channel_title,
        author_username=source.channel_username,
        posted_at=_ensure_utc(msg.date),
        edited_at=_ensure_utc(msg.edit_date) if msg.edit_date else None,
        text=text,
        urls=_extract_message_urls(msg, text),
        media_summary=_summarize_media(msg),
        forward_from=_summarize_forward(msg),
        permalink=build_post_permalink(
            channel_id=source.channel_id,
            post_id=msg.id,
            channel_username=source.channel_username,
        ),
    )


def _normalize_comment(
    source: SourceMetadata,
    msg: Message,
    root_post_id: int,
    discussion_root_message_id: int | None,
) -> CollectedMessage:
    text = msg.message or ""
    sender = getattr(msg, "sender", None)
    author_id = getattr(msg, "sender_id", None)
    author_username = getattr(sender, "username", None) if sender else None
    author_name = _format_sender_name(sender)
    reply_to_id = getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None)
    chat_id = source.discussion_chat_id or getattr(msg, "chat_id", None) or source.channel_id

    return CollectedMessage(
        source_key=source.source_key,
        chat_id=int(chat_id),
        message_id=msg.id,
        kind="comment",
        thread_root_post_id=root_post_id,
        reply_to_message_id=reply_to_id,
        discussion_chat_id=source.discussion_chat_id,
        discussion_root_message_id=discussion_root_message_id,
        author_id=int(author_id) if isinstance(author_id, int) else None,
        author_name=author_name,
        author_username=author_username,
        posted_at=_ensure_utc(msg.date),
        edited_at=_ensure_utc(msg.edit_date) if msg.edit_date else None,
        text=text,
        urls=_extract_message_urls(msg, text),
        media_summary=_summarize_media(msg),
        forward_from=_summarize_forward(msg),
        permalink=build_comment_permalink(
            channel_id=source.channel_id,
            post_id=root_post_id,
            comment_id=msg.id,
            channel_username=source.channel_username,
            discussion_chat_id=source.discussion_chat_id,
            discussion_username=source.discussion_username,
        ),
    )


def _normalize_generic_message(source: SourceMetadata, msg: Message) -> CollectedMessage:
    text = msg.message or ""
    sender = getattr(msg, "sender", None)
    author_id = getattr(msg, "sender_id", None)
    reply_to_id = getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None)
    return CollectedMessage(
        source_key=source.source_key,
        chat_id=source.channel_id,
        message_id=msg.id,
        kind="message",
        thread_root_post_id=msg.id,
        reply_to_message_id=reply_to_id,
        author_id=int(author_id) if isinstance(author_id, int) else None,
        author_name=_format_sender_name(sender) or source.channel_title,
        author_username=getattr(sender, "username", None) if sender else source.channel_username,
        posted_at=_ensure_utc(msg.date),
        edited_at=_ensure_utc(msg.edit_date) if msg.edit_date else None,
        text=text,
        urls=_extract_message_urls(msg, text),
        media_summary=_summarize_media(msg),
        forward_from=_summarize_forward(msg),
        permalink=build_post_permalink(
            channel_id=source.channel_id,
            post_id=msg.id,
            channel_username=source.channel_username,
        ),
    )


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _has_useful_content(msg: Message) -> bool:
    return bool((msg.message or "").strip() or msg.media is not None)


def _extract_forwarded_channel_post_id(msg: Message, channel_id: int) -> int | None:
    fwd = getattr(msg, "fwd_from", None)
    if fwd is None:
        return None
    channel_post = getattr(fwd, "channel_post", None)
    if not channel_post:
        return None
    saved_from = getattr(fwd, "saved_from_peer", None) or getattr(fwd, "from_id", None)
    fwd_channel_id = getattr(saved_from, "channel_id", None)
    if fwd_channel_id is not None and int(fwd_channel_id) != int(channel_id):
        return None
    return int(channel_post)


def _extract_message_urls(msg: Message, text: str) -> list[str]:
    urls: list[str] = []
    for entity in getattr(msg, "entities", None) or []:
        if isinstance(entity, MessageEntityTextUrl) and getattr(entity, "url", None):
            urls.append(str(entity.url))
        elif isinstance(entity, MessageEntityUrl):
            offset = getattr(entity, "offset", 0)
            length = getattr(entity, "length", 0)
            extracted = text[offset : offset + length].strip()
            if extracted:
                urls.append(extracted)
    urls.extend(extract_urls_from_text(text))
    return list(dict.fromkeys(urls))


def _summarize_media(msg: Message) -> str | None:
    media = getattr(msg, "media", None)
    if media is None:
        return None
    media_type = type(media).__name__
    if hasattr(media, "webpage") and getattr(media.webpage, "url", None):
        title = getattr(media.webpage, "title", None)
        return f"webpage: {title or media.webpage.url}"
    if hasattr(media, "document") and media.document is not None:
        for attr in getattr(media.document, "attributes", None) or []:
            file_name = getattr(attr, "file_name", None)
            if file_name:
                return f"document: {file_name}"
        return "document"
    return media_type.replace("MessageMedia", "").lower() or "media"


def _summarize_forward(msg: Message) -> str | None:
    fwd = getattr(msg, "fwd_from", None)
    if fwd is None:
        return None
    from_name = getattr(fwd, "from_name", None)
    return str(from_name) if from_name else None


def _format_sender_name(sender: Any) -> str | None:
    if sender is None:
        return None
    title = getattr(sender, "title", None)
    if title:
        return str(title)
    parts = [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]
    joined = " ".join(p for p in parts if p)
    return joined or getattr(sender, "username", None)
