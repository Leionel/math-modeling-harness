"""Generate and optionally write MCP client configurations for external agents."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SUPPORTED_CLIENTS = ("claude", "cursor", "codex")
SERVER_NAME = "math_harness"

_CLIENT_FORMAT = {
    "claude": "json",
    "cursor": "json",
    "codex": "toml",
}

_TOML_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")


def default_config_path(client: str, project_root: Path) -> Path:
    """Return the default project-scoped config file path for a supported client."""

    root = project_root.resolve()
    if client == "claude":
        return root / ".mcp.json"
    if client == "cursor":
        return root / ".cursor" / "mcp.json"
    if client == "codex":
        return root / ".codex" / "config.toml"
    raise ValueError(f"unsupported MCP client: {client}")


def build_server_entry(project_root: Path, *, agent_role: str | None = None) -> dict[str, Any]:
    """Build the command/args specification for ``harness mcp serve``."""

    resolved = project_root.resolve()
    args = ["mcp", "serve", "--allowed-root", str(resolved)]
    if agent_role:
        args.extend(["--agent-role", agent_role])
    return {"command": "harness", "args": args}


def _render_toml_section(entry: dict[str, Any]) -> str:
    args_literal = ", ".join(json.dumps(item, ensure_ascii=False) for item in entry["args"])
    return (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"command = {json.dumps(entry['command'], ensure_ascii=False)}\n"
        f"args = [{args_literal}]\n"
    )


def render_client_config(
    client: str,
    project_root: Path,
    *,
    agent_role: str | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Render a ready-to-use JSON or TOML MCP configuration snippet for ``client``."""

    if client not in _CLIENT_FORMAT:
        raise ValueError(f"unsupported MCP client: {client}")
    resolved = project_root.resolve()
    entry = build_server_entry(resolved, agent_role=agent_role)
    fmt = _CLIENT_FORMAT[client]
    target = output_path.resolve() if output_path is not None else default_config_path(client, resolved)
    if fmt == "json":
        config: dict[str, Any] = {"mcpServers": {SERVER_NAME: entry}}
        snippet = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    else:
        config = {"mcp_servers": {SERVER_NAME: entry}}
        snippet = _render_toml_section(entry)
    return {
        "client": client,
        "format": fmt,
        "server_name": SERVER_NAME,
        "project_root": str(resolved),
        "agent_role": agent_role,
        "config_path": str(target),
        "written": False,
        "config": config,
        "snippet": snippet,
    }


def _merge_json_config(target: Path, entry: dict[str, Any]) -> None:
    if target.is_file():
        existing = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            raise ValueError(f"existing config at {target} must be a JSON object")
    else:
        existing = {}
    servers = existing.get("mcpServers")
    if servers is None:
        servers = {}
        existing["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ValueError(f"existing mcpServers in {target} must be a JSON object")
    servers[SERVER_NAME] = entry
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _merge_toml_config(target: Path, section_text: str) -> None:
    section_header = f"mcp_servers.{SERVER_NAME}"
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(section_text, encoding="utf-8")
        return
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    start: int | None = None
    end: int = len(lines)
    for idx, line in enumerate(lines):
        match = _TOML_SECTION_RE.match(line)
        if not match:
            continue
        name = match.group(1).strip()
        if start is None:
            if name == section_header:
                start = idx
        else:
            end = idx
            break
    section_lines = section_text.splitlines(keepends=True)
    if start is not None:
        replacement = list(section_lines)
        if end < len(lines) and not replacement[-1].endswith("\n\n"):
            replacement.append("\n")
        updated = lines[:start] + replacement + lines[end:]
    else:
        updated = list(lines)
        if updated and not updated[-1].endswith("\n"):
            updated[-1] = updated[-1] + "\n"
        if updated and updated[-1].strip():
            updated.append("\n")
        updated.extend(section_lines)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(updated), encoding="utf-8")


def write_client_config(rendered: dict[str, Any]) -> dict[str, Any]:
    """Write ``rendered`` to its target config file without overwriting unrelated entries."""

    target = Path(rendered["config_path"])
    fmt = rendered["format"]
    if fmt == "json":
        entry = rendered["config"]["mcpServers"][SERVER_NAME]
        _merge_json_config(target, entry)
    else:
        _merge_toml_config(target, rendered["snippet"])
    return {**rendered, "written": True}
