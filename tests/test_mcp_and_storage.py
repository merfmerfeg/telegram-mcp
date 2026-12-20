"""End-to-end tests for read-only Telegram MCP tools, cursor isolation, and crash recovery."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from telegram_mcp.collectors import CollectorError, FixtureCollector
from telegram_mcp.config import load_config
from telegram_mcp.mcp_server import UNTRUSTED_CONTENT_NOTICE, create_mcp_server
from telegram_mcp.storage import StateStore

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DAY1 = REPO_ROOT / "examples" / "synthetic_day1.json"
FIXTURE_DAY2 = REPO_ROOT / "examples" / "synthetic_day2.json"


def _extract_tool_json(result: Any) -> dict[str, Any]:
    """Decode FastMCP call_tool return value across SDK response shapes."""
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return result[1]
    if isinstance(result, list) and result:
        first = result[0]
        if hasattr(first, "text"):
            return json.loads(first.text)
    if isinstance(result, dict):
        return result
    raise AssertionError(f"Unexpected MCP call_tool result: {result!r}")


def _write_temp_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_data = {
        "telegram": {"initial_lookback_days": 7},
        "storage": {"sqlite_path": str(tmp_path / "state.sqlite3")},
    }
    cfg_path.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")
    return cfg_path


async def test_mcp_tool_registry_is_strictly_readonly_for_telegram(tmp_path: Path) -> None:
    cfg_path = _write_temp_config(tmp_path)
    server = create_mcp_server(config_path=cfg_path, env_file=None, fixture_path=FIXTURE_DAY1)
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}

    expected = {
        "get_sync_status",
        "sync_chats",
        "list_pending_threads",
        "get_thread",
        "mark_thread_processed",
        "list_dialogs",
        "read_recent_messages",
        "search_messages",
    }
    assert tool_names == expected
    for name in tool_names:
        assert not any(bad in name for bad in ("send", "delete", "edit", "post", "join"))


async def test_on_demand_sync_chats_and_late_comment_reopening(tmp_path: Path) -> None:
    cfg_path = _write_temp_config(tmp_path)
    day1_server = create_mcp_server(config_path=cfg_path, env_file=None, fixture_path=FIXTURE_DAY1)

    # 1. Day 1 on-demand sync (no preconfigured channels in config.yaml!)
    sync1 = _extract_tool_json(await day1_server.call_tool("sync_chats", {"chats": ["@synthetic_ai_lab"]}))
    assert sync1["sources_checked"] == 1
    assert sync1["messages_inserted"] == 4
    assert sync1["pending_threads_count"] == 2

    # 2. List pending threads filtered by chat
    pending1 = _extract_tool_json(
        await day1_server.call_tool("list_pending_threads", {"chat": "@synthetic_ai_lab"})
    )
    assert pending1["security_notice"] == UNTRUSTED_CONTENT_NOTICE
    assert pending1["total_pending"] == 2
    assert [t["thread_key"] for t in pending1["threads"]] == [
        "synthetic_ai_lab:101",
        "synthetic_ai_lab:102",
    ]

    # 3. Inspect thread #101
    thread101 = _extract_tool_json(
        await day1_server.call_tool("get_thread", {"thread_key": "synthetic_ai_lab:101"})
    )
    assert thread101["security_notice"] == UNTRUSTED_CONTENT_NOTICE
    assert thread101["mode"] == "initial"
    assert thread101["root_post"]["permalink"] == "https://t.me/synthetic_ai_lab/101"
    assert [c["message_id"] for c in thread101["comments"]] == [5010, 5011]

    # 4. Mark both Day 1 threads processed
    marked1 = _extract_tool_json(
        await day1_server.call_tool(
            "mark_thread_processed",
            {"thread_key": "synthetic_ai_lab:101", "status": "saved", "note": "Saved to vault"},
        )
    )
    assert marked1["last_processed_comment_id"] == 5011
    await day1_server.call_tool(
        "mark_thread_processed",
        {"thread_key": "synthetic_ai_lab:102", "status": "irrelevant"},
    )

    pending_after = _extract_tool_json(await day1_server.call_tool("list_pending_threads", {}))
    assert pending_after["total_pending"] == 0

    # 5. Day 2: late comment #5042 arrives under older post #101
    day2_server = create_mcp_server(config_path=cfg_path, env_file=None, fixture_path=FIXTURE_DAY2)
    sync2 = _extract_tool_json(await day2_server.call_tool("sync_chats", {"chats": ["@synthetic_ai_lab"]}))
    assert sync2["messages_fetched"] == 1
    assert sync2["messages_inserted"] == 1
    assert sync2["pending_threads_count"] == 1

    pending2 = _extract_tool_json(await day2_server.call_tool("list_pending_threads", {}))
    assert pending2["total_pending"] == 1
    assert pending2["threads"][0]["thread_key"] == "synthetic_ai_lab:101"
    assert pending2["threads"][0]["mode"] == "incremental_update"
    assert pending2["threads"][0]["new_comments_count"] == 1

    updated_thread = _extract_tool_json(
        await day2_server.call_tool("get_thread", {"thread_key": "synthetic_ai_lab:101"})
    )
    new_flags = {c["message_id"]: c["is_new"] for c in updated_thread["comments"]}
    assert new_flags == {5010: False, 5011: False, 5042: True}


async def test_read_recent_cursor_is_isolated_from_sync_chats_cursors(tmp_path: Path) -> None:
    """Quick ad-hoc reads must track last_read_message_id without breaking full sync_chats."""
    cfg_path = _write_temp_config(tmp_path)
    server = create_mcp_server(config_path=cfg_path, env_file=None, fixture_path=FIXTURE_DAY1)

    # 1. Quick peek via read_recent_messages records read cursor = 102
    first_read = _extract_tool_json(
        await server.call_tool("read_recent_messages", {"chat": "@synthetic_ai_lab", "limit": 5})
    )
    assert first_read["security_notice"] == UNTRUSTED_CONTENT_NOTICE
    assert first_read["count"] == 2
    assert first_read["previous_read_cursor"] == 0
    assert first_read["new_read_cursor"] == 102

    # 2. Reading with only_new=True returns 0 since nothing newer than 102 arrived
    second_read = _extract_tool_json(
        await server.call_tool(
            "read_recent_messages",
            {"chat": "@synthetic_ai_lab", "limit": 5, "only_new": True},
        )
    )
    assert second_read["count"] == 0
    assert second_read["previous_read_cursor"] == 102
    assert second_read["new_read_cursor"] == 102

    # 3. Full sync cursors must still be (0, 0) before sync_chats runs
    status_before = _extract_tool_json(
        await server.call_tool("get_sync_status", {"chat": "@synthetic_ai_lab"})
    )
    cached = status_before["cached_chats"][0]
    assert cached["last_read_message_id"] == 102
    assert cached["channel_last_message_id"] == 0
    assert cached["discussion_last_message_id"] == 0

    # 4. Calling sync_chats still fetches all posts + discussion comments cleanly
    sync_res = _extract_tool_json(await server.call_tool("sync_chats", {"chats": ["@synthetic_ai_lab"]}))
    assert sync_res["messages_fetched"] == 4
    # Posts 101 & 102 were upgraded from kind='message' to kind='post'; 2 comments inserted
    assert sync_res["messages_inserted"] == 2
    assert sync_res["messages_updated"] == 2
    assert sync_res["pending_threads_count"] == 2

    # 5. Another quick read afterward must NOT downgrade stored 'post' rows back to 'message'
    await server.call_tool("read_recent_messages", {"chat": "@synthetic_ai_lab", "limit": 2})
    pending = _extract_tool_json(await server.call_tool("list_pending_threads", {}))
    assert pending["total_pending"] == 2


async def test_mcp_adhoc_dialogs_and_search(tmp_path: Path) -> None:
    cfg_path = _write_temp_config(tmp_path)
    server = create_mcp_server(config_path=cfg_path, env_file=None, fixture_path=FIXTURE_DAY1)

    dialogs = _extract_tool_json(await server.call_tool("list_dialogs", {"kind": "channel"}))
    assert dialogs["count"] == 1
    assert dialogs["dialogs"][0]["identifier"] == "@synthetic_ai_lab"

    search = _extract_tool_json(
        await server.call_tool("search_messages", {"query": "num_ctx", "chat": "@synthetic_ai_lab"})
    )
    assert search["count"] == 2


async def test_reread_after_crash_keeps_one_copy_of_each_message(tmp_path: Path) -> None:
    db_path = tmp_path / "state.sqlite3"
    with StateStore(db_path) as store:
        with pytest.raises(CollectorError, match="Simulated mid-run collector failure"):
            await FixtureCollector(FIXTURE_DAY1, fail_after_messages=2).collect(
                store, chats=["@synthetic_ai_lab"]
            )

        assert store.count_messages() == 2
        assert store.get_source_cursors("synthetic_ai_lab") == (0, 0)

        batches = await FixtureCollector(FIXTURE_DAY1).collect(store, chats=["@synthetic_ai_lab"])
        summary = store.apply_batches(batches)
        assert summary.messages_fetched == 4
        assert summary.messages_inserted == 2
        assert summary.messages_updated == 0
        assert store.count_messages() == 4

        # Forced full reread still keeps strictly 4 messages
        batches_again = await FixtureCollector(FIXTURE_DAY1, ignore_cursors=True).collect(
            store, chats=["@synthetic_ai_lab"]
        )
        summary_again = store.apply_batches(batches_again)
        assert summary_again.messages_inserted == 0
        assert summary_again.messages_updated == 0
        assert store.count_messages() == 4


def test_config_ignores_legacy_sections(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "telegram": {"initial_lookback_days": 10},
                "channels": ["@example_chan"],
                "llm": {"active": "openai_default", "providers": {}},
                "storage": {"sqlite_path": "data/state.sqlite3"},
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_path, env_file=None)
    assert cfg.telegram.initial_lookback_days == 10


async def test_stdio_subprocess_mcp_handshake(tmp_path: Path) -> None:
    cfg_path = _write_temp_config(tmp_path)
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "telegram_mcp.cli",
            "serve",
            "--config",
            str(cfg_path),
            "--fixture",
            str(FIXTURE_DAY1),
        ],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            assert "sync_chats" in names
            assert "read_recent_messages" in names

            res = await session.call_tool("sync_chats", {"chats": ["@synthetic_ai_lab"]})
            payload = json.loads(res.content[0].text)
            assert payload["messages_inserted"] == 4
            assert payload["pending_threads_count"] == 2
