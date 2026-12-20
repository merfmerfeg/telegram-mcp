"""Configuration and local .env management for telegram-mcp."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

_ENV_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


class ConfigurationError(Exception):
    """Raised when configuration or Telegram credentials are invalid or missing."""


def normalize_chat_key(identifier: str) -> str:
    """Normalize a channel/chat identifier (@user, t.me/user, or numeric ID) into a lookup key."""
    raw = identifier.strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
    raw = raw.strip("/")
    if raw.startswith("@"):
        raw = raw[1:]
    return raw.lower()


class TelegramConfig(BaseModel):
    """Telegram Client API (MTProto) read-only settings."""

    model_config = ConfigDict(extra="ignore")

    api_id_env: str = "TELEGRAM_API_ID"
    api_hash_env: str = "TELEGRAM_API_HASH"
    session_string_env: str = "TELEGRAM_SESSION_STRING"
    session_path: Path = Path("sessions/telegram.session")
    initial_lookback_days: int = Field(default=7, ge=1, le=3650)
    max_posts_per_run: int = Field(default=200, ge=1, le=10000)
    max_discussion_messages_per_run: int = Field(default=1000, ge=1, le=50000)
    include_discussion_comments: bool = True
    fallback_thread_scan_posts: int = Field(default=20, ge=0, le=500)
    request_delay_seconds: float = Field(default=1.0, ge=0.0, le=60.0)
    max_flood_wait_seconds: int = Field(default=120, ge=0, le=3600)

    def resolve_credentials(self) -> tuple[int, str]:
        api_id_raw = os.getenv(self.api_id_env, "").strip()
        api_hash = os.getenv(self.api_hash_env, "").strip()
        if not api_id_raw or not api_hash:
            raise ConfigurationError(
                f"Telegram credentials missing. Set {self.api_id_env} and {self.api_hash_env} "
                "in .env or configure them via 'telegram-mcp ui' (get them at https://my.telegram.org)."
            )
        try:
            api_id = int(api_id_raw)
        except ValueError as exc:
            raise ConfigurationError(f"{self.api_id_env} must be an integer.") from exc
        return api_id, api_hash

    def has_credentials(self) -> bool:
        api_id_raw = os.getenv(self.api_id_env, "").strip()
        api_hash = os.getenv(self.api_hash_env, "").strip()
        if not api_id_raw or not api_hash:
            return False
        try:
            int(api_id_raw)
        except ValueError:
            return False
        return True

    def get_api_id_display(self) -> str:
        return os.getenv(self.api_id_env, "").strip()

    def resolve_session_string(self) -> str | None:
        value = os.getenv(self.session_string_env, "").strip()
        return value or None


class StorageConfig(BaseModel):
    """Local SQLite state database path."""

    model_config = ConfigDict(extra="ignore")

    sqlite_path: Path = Path("data/state.sqlite3")


class UIConfig(BaseModel):
    """Local web setup UI server settings."""

    model_config = ConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)


class AppConfig(BaseModel):
    """Top-level telegram-mcp configuration (no hardcoded channel subscriptions)."""

    model_config = ConfigDict(extra="ignore")

    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    base_dir: Path = Field(default_factory=Path.cwd, exclude=True)

    def resolve_path(self, path: Path) -> Path:
        if path.is_absolute():
            return path
        return (self.base_dir / path).resolve()

    def to_serializable_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["telegram"]["session_path"] = Path(data["telegram"]["session_path"]).as_posix()
        data["storage"]["sqlite_path"] = Path(data["storage"]["sqlite_path"]).as_posix()
        return data


def load_config(
    config_path: str | Path = "config.yaml",
    env_file: str | Path | None = ".env",
    *,
    allow_missing: bool = False,
) -> AppConfig:
    """Load environment variables and YAML config into a validated AppConfig."""
    path = Path(config_path).expanduser().resolve()
    base_dir = path.parent

    if env_file is not None:
        env_candidate = Path(env_file)
        if not env_candidate.is_absolute():
            env_candidate = base_dir / env_candidate
        if env_candidate.exists():
            load_dotenv(env_candidate, override=True)

    if not path.exists():
        if allow_missing:
            cfg = AppConfig()
            cfg.base_dir = base_dir
            return cfg
        raise ConfigurationError(
            f"Config file not found: {path}. Run 'telegram-mcp init' or 'telegram-mcp ui' to create it."
        )

    raw_text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text) or {}
    if not isinstance(data, dict):
        raise ConfigurationError(f"Config file must contain a YAML mapping: {path}")

    try:
        config = AppConfig.model_validate(data)
    except Exception as exc:
        raise ConfigurationError(f"Invalid configuration in {path}: {exc}") from exc

    config.base_dir = base_dir
    return config


def save_config(config: AppConfig, config_path: str | Path) -> Path:
    """Persist AppConfig to YAML cleanly."""
    path = Path(config_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(
        config.to_serializable_dict(),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    path.write_text(rendered, encoding="utf-8")
    return path


def _format_env_value(value: str) -> str:
    clean = value.strip()
    if any(ch in clean for ch in (" ", "#", '"', "'", "\n", "\r")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def update_env_file(env_path: str | Path, updates: dict[str, str]) -> Path:
    """Update or insert key=value pairs in a local .env file while preserving other lines."""
    path = Path(env_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    existing_lines: list[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    out_lines: list[str] = []

    for line in existing_lines:
        match = _ENV_LINE_RE.match(line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            val = remaining.pop(key)
            out_lines.append(f"{key}={_format_env_value(val)}")
        else:
            out_lines.append(line)

    for key, val in remaining.items():
        out_lines.append(f"{key}={_format_env_value(val)}")

    path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    for key, val in updates.items():
        cleaned = val.strip()
        if cleaned:
            os.environ[key] = cleaned
        else:
            os.environ.pop(key, None)

    return path
