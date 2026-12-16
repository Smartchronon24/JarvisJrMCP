"""How a server the user added is started. Every program using the hub starts it the same way."""

from __future__ import annotations

import os
from pathlib import Path

from mcp import StdioServerParameters

from jarvismcp.hub.spec import ServerSpec

# The MCP SDK passes on PATH, the profile folders and little else. These are what npx,
# uvx and batch files also need on Windows. An added server gets no other variable,
# so it never sees the keys of the program that started it.
_PASS_THROUGH = (
    "PATHEXT", "COMSPEC", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "PROGRAMDATA", "TMP", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
)


def user_server_params(spec: ServerSpec, config_file: Path) -> StdioServerParameters:
    env = {key: os.environ[key] for key in _PASS_THROUGH if key in os.environ} | dict(spec.env or {})
    cwd = spec.cwd
    if cwd and not Path(cwd).is_dir():
        raise ValueError(f"The folder {cwd} does not exist.")
    if not cwd:
        folder = Path(config_file).resolve().parent / "mcp" / spec.name
        folder.mkdir(parents=True, exist_ok=True)
        cwd = str(folder)
    return StdioServerParameters(command=spec.command, args=list(spec.args), env=env, cwd=cwd)
