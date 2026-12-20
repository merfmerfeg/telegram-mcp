"""Tests for cross-platform MCP client auto-registration (`telegram-mcp connect`)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from telegram_mcp.clients import connect_clients


def _prepare_fake_home(tmp_path: Path) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    proj = tmp_path / "telegram-mcp"
    cfg = proj / "config.yaml"
    proj.mkdir(parents=True, exist_ok=True)
    cfg.write_text("telegram: {}\n", encoding="utf-8")

    # Seed existing Codex config with another MCP server and project block
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text(
        "[mcp_servers.playwright-chrome]\n"
        'command = "pwsh"\n'
        'args = ["-File", "start.ps1"]\n\n'
        "[projects.'d:/work/demo']\n"
        'trust_level = "trusted"\n',
        encoding="utf-8",
    )

    # Seed Antigravity (empty 0-byte CLI file + existing antigravity app folder)
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "mcp_config.json").write_text("", encoding="utf-8")
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    (home / ".gemini" / "antigravity" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"other": {"command": "node", "args": []}}}),
        encoding="utf-8",
    )

    # Seed Claude Code
    (home / ".claude").mkdir(parents=True)
    (home / ".claude.json").write_text(
        json.dumps({"numStartups": 5, "mcpServers": {"docs": {"url": "https://example.com"}}}),
        encoding="utf-8",
    )

    # Seed OpenCode
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "opencode.json").write_text(
        json.dumps({"$schema": "https://opencode.ai/config.json", "enabled_providers": ["local"]}),
        encoding="utf-8",
    )
    return home, proj, cfg


def test_connect_auto_skips_absent_clients(tmp_path: Path) -> None:
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    proj = tmp_path / "repo"
    proj.mkdir()

    results = connect_clients(
        project_dir=proj,
        config_path=proj / "config.yaml",
        home_dir=empty_home,
    )
    assert len(results) == 4
    assert all(r.status == "skipped" for r in results)


def test_connect_dry_run_does_not_modify_files(tmp_path: Path) -> None:
    home, proj, cfg = _prepare_fake_home(tmp_path)
    before_toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")

    results = connect_clients(
        project_dir=proj,
        config_path=cfg,
        home_dir=home,
        dry_run=True,
    )
    assert all(r.status == "would_add" for r in results)
    assert (home / ".codex" / "config.toml").read_text(encoding="utf-8") == before_toml


def test_connect_all_clients_preserves_existing_settings_and_is_idempotent(tmp_path: Path) -> None:
    home, proj, cfg = _prepare_fake_home(tmp_path)

    # First run adds to Codex, Antigravity (CLI + App), Claude Code, OpenCode
    results = connect_clients(project_dir=proj, config_path=cfg, home_dir=home)
    assert len(results) == 5
    assert all(r.status == "added" for r in results)

    # Verify Codex TOML is valid and preserved playwright-chrome + projects
    codex_data = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert "playwright-chrome" in codex_data["mcp_servers"]
    assert "telegram" in codex_data["mcp_servers"]
    assert codex_data["projects"]["d:/work/demo"]["trust_level"] == "trusted"

    # Verify Antigravity CLI + App JSON preserved existing entries
    ag_cli = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "telegram" in ag_cli["mcpServers"]
    ag_app = json.loads((home / ".gemini" / "antigravity" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "other" in ag_app["mcpServers"]
    assert "telegram" in ag_app["mcpServers"]

    # Verify Claude Code preserved numStartups & docs server
    claude = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert claude["numStartups"] == 5
    assert "docs" in claude["mcpServers"]
    assert claude["mcpServers"]["telegram"]["type"] == "stdio"

    # Verify OpenCode preserved schema & enabled_providers
    opencode = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
    assert opencode["enabled_providers"] == ["local"]
    assert opencode["mcp"]["servers"]["telegram"]["type"] == "local"

    # Second run is a clean no-op
    results2 = connect_clients(project_dir=proj, config_path=cfg, home_dir=home)
    assert all(r.status == "unchanged" for r in results2)

    # Force update cleanly replaces existing section when project dir changes
    proj2 = tmp_path / "telegram-mcp-v2"
    proj2.mkdir()
    cfg2 = proj2 / "config.yaml"
    results3 = connect_clients(project_dir=proj2, config_path=cfg2, home_dir=home, force=True)
    assert all(r.status == "updated" for r in results3)

    codex_after = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert "playwright-chrome" in codex_after["mcp_servers"]
    assert cfg2.as_posix() in " ".join(codex_after["mcp_servers"]["telegram"]["args"])
