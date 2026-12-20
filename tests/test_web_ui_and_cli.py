"""Tests for the simplified localhost Web Setup UI, security guards, and CLI commands."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from telegram_mcp.cli import main as cli_main
from telegram_mcp.collectors import FixtureCollector
from telegram_mcp.storage import StateStore
from telegram_mcp.web_ui import create_ui_app

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DAY1 = REPO_ROOT / "examples" / "synthetic_day1.json"


async def test_web_ui_csrf_and_origin_protection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)

    app = create_ui_app(
        config_path=tmp_path / "config.yaml",
        env_file=tmp_path / ".env",
        fixture_path=FIXTURE_DAY1,
    )
    csrf = app.state.csrf_token

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
        res_home = await client.get("/")
        assert res_home.status_code == 200
        assert res_home.headers["x-frame-options"] == "DENY"
        assert csrf in res_home.text
        assert "Tracked Channels" not in res_home.text

        # Missing CSRF header is rejected
        res_no_csrf = await client.post("/api/credentials", json={"api_id": "12345", "api_hash": "abc"})
        assert res_no_csrf.status_code == 403

        # Non-loopback Origin is rejected even with CSRF token
        res_bad_origin = await client.post(
            "/api/credentials",
            json={"api_id": "12345", "api_hash": "abc"},
            headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"},
        )
        assert res_bad_origin.status_code == 403


async def test_web_ui_credentials_settings_and_cursor_cache_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)

    env_path = tmp_path / ".env"
    env_path.write_text("UNRELATED_VAR=keep_me\n", encoding="utf-8")

    # Pre-populate SQLite cache as if an MCP client already synced a channel
    db_path = tmp_path / "data" / "state.sqlite3"
    with StateStore(db_path) as store:
        batches = await FixtureCollector(FIXTURE_DAY1).collect(store, chats=["@synthetic_ai_lab"])
        store.apply_batches(batches)

    app = create_ui_app(
        config_path=tmp_path / "config.yaml",
        env_file=env_path,
        fixture_path=FIXTURE_DAY1,
    )
    headers = {"X-CSRF-Token": app.state.csrf_token}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
        # Save credentials
        res_save = await client.post(
            "/api/credentials",
            json={"api_id": "1234567", "api_hash": "super_secret_hash_value"},
            headers=headers,
        )
        assert res_save.status_code == 200
        env_content = env_path.read_text(encoding="utf-8")
        assert "UNRELATED_VAR=keep_me" in env_content
        assert "TELEGRAM_API_ID=1234567" in env_content
        assert "TELEGRAM_API_HASH=super_secret_hash_value" in env_content

        # State endpoint must NOT leak raw TELEGRAM_API_HASH
        state = (await client.get("/api/state")).json()
        assert state["auth"]["has_credentials"] is True
        assert state["auth"]["api_id"] == "1234567"
        assert "super_secret_hash_value" not in str(state)
        assert "[mcp_servers.telegram]" in state["snippets"]["codex_toml"]
        assert '"mcpServers"' in state["snippets"]["mcp_json"]
        assert "opencode mcp add" in state["snippets"]["opencode_cli"]

        # Cached chat appears in cursor memory table
        assert len(state["cache"]["cached_chats"]) == 1
        assert state["cache"]["cached_chats"][0]["channel_last_message_id"] == 102

        # Save default settings
        res_settings = await client.post(
            "/api/settings",
            json={
                "initial_lookback_days": 10,
                "request_delay_seconds": 0.5,
                "include_discussion_comments": True,
            },
            headers=headers,
        )
        assert res_settings.status_code == 200

        # Reset cursors for the cached chat
        res_reset = await client.post(
            "/api/cache/reset-cursors",
            json={"source_key": "synthetic_ai_lab"},
            headers=headers,
        )
        assert res_reset.status_code == 200

        state_after = (await client.get("/api/state")).json()
        assert state_after["cache"]["cached_chats"][0]["channel_last_message_id"] == 0
        assert state_after["cache"]["cached_chats"][0]["discussion_last_message_id"] == 0


def test_cli_sync_status_and_ui_loopback_guard(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_path = tmp_path / "config.yaml"
    assert (
        cli_main(
            [
                "sync",
                "--config",
                str(cfg_path),
                "--chat",
                "@synthetic_ai_lab",
                "--fixture",
                str(FIXTURE_DAY1),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Messages fetched:  4 (inserted=4, updated=0)" in out
    assert "Pending threads:   2" in out

    assert cli_main(["status", "--config", str(cfg_path)]) == 0
    status_out = capsys.readouterr().out
    assert "Cached chats:      1" in status_out
    assert "Pending threads:   2" in status_out

    # UI must refuse binding to 0.0.0.0 unless explicitly opted in
    assert cli_main(["ui", "--config", str(cfg_path), "--host", "0.0.0.0", "--no-browser"]) == 2
    err_out = capsys.readouterr().err
    assert "non-loopback" in err_out
