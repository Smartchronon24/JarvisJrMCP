"""What a harness gets of this Jarvis. The launcher and the dashboard both read it from here."""

from __future__ import annotations

import os
from pathlib import Path

from app.mcp_adapter import reserved_names
from app.workspace import FILESYSTEM_SERVER, TERMINAL_SERVER, workspace
from config.settings import MCP_SERVERS

ROOT = Path(__file__).resolve().parent.parent


def _state_path(variable: str, default: str) -> Path:
    # A harness starts the launcher in its own folder, so relative paths mean this repository.
    path = Path(os.environ.get(variable, default))
    return path if path.is_absolute() else ROOT / path


def servers_file() -> Path:
    return _state_path("JARVIS_MCP_SERVERS_FILE", "data/mcp_servers.json")


def switches_file() -> Path:
    """Not the chat's file: a harness brings its own shell and files, the chat doesn't."""
    return _state_path("JARVIS_MCP_POLICY", "data/mcp_policy_harness.json")


def reserved() -> frozenset[str]:
    return frozenset(reserved_names(MCP_SERVERS))


def builtins() -> dict[str, dict]:
    servers = {name: dict(config) for name, config in MCP_SERVERS.items()}
    if FILESYSTEM_SERVER in servers:
        servers[FILESYSTEM_SERVER]["args"] = [*servers[FILESYSTEM_SERVER]["args"], str(workspace.path)]
    if TERMINAL_SERVER in servers:
        servers[TERMINAL_SERVER]["cwd"] = str(workspace.path)
    return servers
