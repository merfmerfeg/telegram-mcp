"""Safe, idempotent MCP client registration for Codex, Antigravity, Claude Code, and OpenCode."""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ClientName = Literal["codex", "antigravity", "claude-code", "opencode"]
ALL_CLIENTS: tuple[ClientName, ...] = ("codex", "antigravity", "claude-code", "opencode")


@dataclass
class ConnectResult:
    """Outcome of registering telegram-mcp in a single client config file."""

    client: ClientName
    config_path: Path
    status: Literal["added", "updated", "unchanged", "skipped", "would_add", "would_update"]
    reason: str = ""


def resolve_server_command(project_dir: Path, config_path: Path) -> tuple[str, list[str]]:
    """Prefer the direct .venv telegram-mcp executable for fast, PATH-independent startup."""
    proj = project_dir.resolve()
    cfg = config_path.resolve().as_posix()

    if os.name == "nt":
        venv_exe = proj / ".venv" / "Scripts" / "telegram-mcp.exe"
    else:
        venv_exe = proj / ".venv" / "bin" / "telegram-mcp"

    if venv_exe.exists():
        return venv_exe.as_posix(), ["serve", "--config", cfg]

    return "uv", [
        "--directory",
        proj.as_posix(),
        "run",
        "telegram-mcp",
        "serve",
        "--config",
        cfg,
    ]


def connect_clients(
    *,
    project_dir: Path,
    config_path: Path,
    clients: list[ClientName] | None = None,
    home_dir: Path | None = None,
    server_name: str = "telegram",
    dry_run: bool = False,
    force: bool = False,
) -> list[ConnectResult]:
    """Register telegram-mcp in selected (or all auto-detected) MCP client configs."""
    home = (home_dir or Path.home()).expanduser().resolve()
    command, args = resolve_server_command(project_dir, config_path)
    explicit = clients is not None
    targets: list[ClientName] = list(clients) if clients is not None else list(ALL_CLIENTS)

    results: list[ConnectResult] = []
    for client in targets:
        if client == "codex":
            results.append(
                _connect_codex(
                    home=home,
                    server_name=server_name,
                    command=command,
                    args=args,
                    explicit=explicit,
                    dry_run=dry_run,
                    force=force,
                )
            )
        elif client == "antigravity":
            results.extend(
                _connect_antigravity(
                    home=home,
                    server_name=server_name,
                    command=command,
                    args=args,
                    explicit=explicit,
                    dry_run=dry_run,
                    force=force,
                )
            )
        elif client == "claude-code":
            results.append(
                _connect_claude_code(
                    home=home,
                    server_name=server_name,
                    command=command,
                    args=args,
                    explicit=explicit,
                    dry_run=dry_run,
                    force=force,
                )
            )
        elif client == "opencode":
            results.append(
                _connect_opencode(
                    home=home,
                    server_name=server_name,
                    command=command,
                    args=args,
                    explicit=explicit,
                    dry_run=dry_run,
                    force=force,
                )
            )
    return results


def _toml_basic_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _render_codex_section(server_name: str, command: str, args: list[str]) -> str:
    args_rendered = ", ".join(_toml_basic_string(a) for a in args)
    return f"[mcp_servers.{server_name}]\ncommand = {_toml_basic_string(command)}\nargs = [{args_rendered}]\n"


def _connect_codex(
    *,
    home: Path,
    server_name: str,
    command: str,
    args: list[str],
    explicit: bool,
    dry_run: bool,
    force: bool,
) -> ConnectResult:
    codex_dir = home / ".codex"
    cfg_file = codex_dir / "config.toml"

    if not explicit and not codex_dir.exists():
        return ConnectResult("codex", cfg_file, "skipped", "~/.codex not found")

    existing_text = cfg_file.read_text(encoding="utf-8") if cfg_file.exists() else ""
    parsed: dict[str, Any] = tomllib.loads(existing_text) if existing_text.strip() else {}
    existing_entry = parsed.get("mcp_servers", {}).get(server_name)

    desired = {"command": command, "args": args}
    if existing_entry == desired:
        return ConnectResult("codex", cfg_file, "unchanged", "already configured")

    if existing_entry is not None and not force:
        return ConnectResult(
            "codex",
            cfg_file,
            "unchanged",
            f"[mcp_servers.{server_name}] already exists (pass --force to overwrite)",
        )

    new_block = _render_codex_section(server_name, command, args)
    if existing_entry is not None:
        header_re = re.compile(rf"(?ms)^\[mcp_servers\.{re.escape(server_name)}\]\s*\r?\n.*?(?=^\[|\Z)")
        updated_text = header_re.sub(new_block + "\n", existing_text, count=1)
        status: Literal["updated", "would_update"] = "would_update" if dry_run else "updated"
    else:
        sep = "\n\n" if existing_text.strip() else ""
        updated_text = existing_text.rstrip() + sep + new_block
        status = "would_add" if dry_run else "added"

    # Validate TOML syntax strictly before writing to disk
    tomllib.loads(updated_text)
    if not dry_run:
        codex_dir.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(updated_text, encoding="utf-8")
    return ConnectResult("codex", cfg_file, status)


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def _merge_json_server(
    *,
    client: ClientName,
    cfg_file: Path,
    server_name: str,
    desired_entry: dict[str, Any],
    path_keys: tuple[str, ...],
    dry_run: bool,
    force: bool,
) -> ConnectResult:
    data = _load_json_dict(cfg_file)
    container: dict[str, Any] = data
    for key in path_keys:
        child = container.get(key)
        if not isinstance(child, dict):
            child = {}
            container[key] = child
        container = child

    existing_entry = container.get(server_name)
    if existing_entry == desired_entry:
        return ConnectResult(client, cfg_file, "unchanged", "already configured")

    if existing_entry is not None and not force:
        return ConnectResult(
            client,
            cfg_file,
            "unchanged",
            f"'{server_name}' already exists (pass --force to overwrite)",
        )

    container[server_name] = desired_entry
    if existing_entry is not None:
        status: Literal["updated", "would_update"] = "would_update" if dry_run else "updated"
    else:
        status = "would_add" if dry_run else "added"

    if not dry_run:
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return ConnectResult(client, cfg_file, status)


def _connect_antigravity(
    *,
    home: Path,
    server_name: str,
    command: str,
    args: list[str],
    explicit: bool,
    dry_run: bool,
    force: bool,
) -> list[ConnectResult]:
    gemini_dir = home / ".gemini"
    cli_cfg = gemini_dir / "config" / "mcp_config.json"
    app_cfg = gemini_dir / "antigravity" / "mcp_config.json"

    if not explicit and not gemini_dir.exists():
        return [ConnectResult("antigravity", cli_cfg, "skipped", "~/.gemini not found")]

    desired = {"command": command, "args": args}
    results = [
        _merge_json_server(
            client="antigravity",
            cfg_file=cli_cfg,
            server_name=server_name,
            desired_entry=desired,
            path_keys=("mcpServers",),
            dry_run=dry_run,
            force=force,
        )
    ]
    if (gemini_dir / "antigravity").exists():
        results.append(
            _merge_json_server(
                client="antigravity",
                cfg_file=app_cfg,
                server_name=server_name,
                desired_entry=desired,
                path_keys=("mcpServers",),
                dry_run=dry_run,
                force=force,
            )
        )
    return results


def _connect_claude_code(
    *,
    home: Path,
    server_name: str,
    command: str,
    args: list[str],
    explicit: bool,
    dry_run: bool,
    force: bool,
) -> ConnectResult:
    claude_json = home / ".claude.json"
    claude_dir = home / ".claude"
    if not explicit and not claude_json.exists() and not claude_dir.exists():
        return ConnectResult("claude-code", claude_json, "skipped", "~/.claude not found")

    desired = {"type": "stdio", "command": command, "args": args, "env": {}}
    return _merge_json_server(
        client="claude-code",
        cfg_file=claude_json,
        server_name=server_name,
        desired_entry=desired,
        path_keys=("mcpServers",),
        dry_run=dry_run,
        force=force,
    )


def _connect_opencode(
    *,
    home: Path,
    server_name: str,
    command: str,
    args: list[str],
    explicit: bool,
    dry_run: bool,
    force: bool,
) -> ConnectResult:
    opencode_dir = home / ".config" / "opencode"
    cfg_file = opencode_dir / "opencode.json"
    if not explicit and not opencode_dir.exists():
        return ConnectResult("opencode", cfg_file, "skipped", "~/.config/opencode not found")

    desired = {"type": "local", "command": [command, *args]}
    return _merge_json_server(
        client="opencode",
        cfg_file=cfg_file,
        server_name=server_name,
        desired_entry=desired,
        path_keys=("mcp", "servers"),
        dry_run=dry_run,
        force=force,
    )
