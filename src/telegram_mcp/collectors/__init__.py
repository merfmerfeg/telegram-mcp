"""Read-only Telegram and synthetic fixture collectors."""

from telegram_mcp.collectors.base import (
    Collector,
    CollectorError,
    build_comment_permalink,
    build_post_permalink,
    extract_urls_from_text,
)
from telegram_mcp.collectors.fixture import FixtureCollector
from telegram_mcp.collectors.telegram import (
    TelegramReadOnlyService,
    TelegramWebAuthManager,
    authenticate_telegram_cli,
    build_telegram_client,
)

__all__ = [
    "Collector",
    "CollectorError",
    "FixtureCollector",
    "TelegramReadOnlyService",
    "TelegramWebAuthManager",
    "authenticate_telegram_cli",
    "build_comment_permalink",
    "build_post_permalink",
    "build_telegram_client",
    "extract_urls_from_text",
]
