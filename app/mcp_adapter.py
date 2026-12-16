"""Connects the standalone ``mcp_hub`` package to Jarvis.

The hub decides when a server starts, changes or goes away. This file says what that
means in Jarvis: the registry and index, the Router's capabilities, execution and
the on/off policy. Nothing else in Jarvis needs to know how syncing works.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import nullcontext
from pathlib import Path
from typing import Any, AsyncContextManager, Callable

from mcp import StdioServerParameters

from app import native_confirm
from app.agents.multi_agent import CAPABILITY_REGISTRY
from app.tools.models import SERVER_CAPABILITY_MAP
from app.workspace import FILESYSTEM_SERVER, TERMINAL_SERVER, workspace
from mcp_hub import ConfigStore, Endpoint, McpHub, ServerSpec
from mcp_hub.connection import renamed

BASE_DIR = Path(__file__).resolve().parent.parent

# The MCP SDK passes on PATH, the profile folders and little else. These are what npx,
# uvx and batch files also need on Windows. An added server gets no other variable,
# so it never sees Jarvis's keys.
_PASS_THROUGH = (
    "PATHEXT", "COMSPEC", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "PROGRAMDATA", "TMP", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
)

# The UI hides tool events from servers with the first three names.
_RESERVED_NAMES = {"router", "worker", "planner", "jarvis", "general", "constructor"}

_URL_QUESTIONS = {
    "add": "Connect Jarvis to this MCP server?\n\nJarvis will send it the headers below and your tool requests.",
    "changed": "Connect to this new or edited MCP server?\n\nJarvis will send it the headers below and your tool requests.",
}
_QUESTIONS = {
    "add": "Add this MCP server to Jarvis?\n\nIt is a program that will run on this computer as you.",
    "changed": "Start this new or edited MCP server?\n\nIt is a program that will run on this computer as you.",
    "remove": "Remove this MCP server from Jarvis?\n\nIts saved settings will be deleted.",
}


def _config_file() -> Path:
    return Path(os.environ.get("JARVIS_MCP_SERVERS_FILE", BASE_DIR / "data" / "mcp_servers.json"))


class JarvisHubHost:
    def __init__(self, agent: Any, registry: Any) -> None:
        self.agent = agent
        self.registry = registry
        # The web server replaces this, so tools never change in the middle of a request.
        self.gate: Callable[[], AsyncContextManager[None]] = nullcontext
        self.installed: dict[str, dict[str, Any]] = {}

    def exclusive(self) -> AsyncContextManager[None]:
        return self.gate()

    def capabilities(self) -> dict[str, dict[str, Any]]:
        """The built-in capabilities plus one for each server the user added."""
        return {**CAPABILITY_REGISTRY, **self.installed}

    def prepare(self, spec: ServerSpec) -> tuple[StdioServerParameters | Endpoint, dict[str, Any]]:
        if spec.url:
            return spec.endpoint, {}
        args, env, cwd = list(spec.args), spec.env, spec.cwd
        options: dict[str, Any] = {}
        if spec.builtin:
            if spec.name == FILESYSTEM_SERVER:
                # The workspace is its only folder, from the start and through roots
                # afterwards, so a new workspace needs no restart.
                args.append(str(workspace.path))
                options["list_roots_callback"] = self.agent._list_roots
            elif spec.name == TERMINAL_SERVER:
                cwd = str(workspace.path)
            if cwd:
                Path(cwd).mkdir(parents=True, exist_ok=True)
        else:
            env = {key: os.environ[key] for key in _PASS_THROUGH if key in os.environ} | dict(spec.env or {})
            if cwd and not Path(cwd).is_dir():
                raise ValueError(f"The folder {cwd} does not exist.")
            if not cwd:
                folder = _config_file().resolve().parent / "mcp" / spec.name
                folder.mkdir(parents=True, exist_ok=True)
                cwd = str(folder)
        params = StdioServerParameters(
            command=spec.command, args=args, env=dict(env) if env is not None else None, cwd=cwd
        )
        return params, options

    async def confirm(self, action: str, spec: ServerSpec) -> bool:
        details = f"Name: {spec.name}" if action == "remove" else spec.confirmation_text()
        question = (_URL_QUESTIONS.get(action) if spec.url else None) or _QUESTIONS[action]
        return await asyncio.to_thread(native_confirm.ask, f"{question}\n\n{details}")

    async def publish(self, spec: ServerSpec, session: Any, tools: list[tuple[str, Any]]) -> dict[str, Any]:
        agent, name = self.agent, spec.name
        # Policy first: the tools of a switched-off server must never be searchable, even briefly.
        self.registry.set_server_enabled(name, name not in agent._disabled_mcps())
        self.registry.retry_indexing()
        # Embedding is blocking network I/O; keep the event loop responsive.
        result = await asyncio.to_thread(
            self.registry.replace_server,
            name,
            tools,
            capability=SERVER_CAPABILITY_MAP.get(name, "general") if spec.builtin else name,
            exposed=spec.coding_agents,
        )

        registered = set(result.pop("names"))
        self._forget_tools(name)
        names = []
        for model_name, tool in tools:
            key = f"{name}__{model_name}"
            if key in registered:
                agent.tool_map[key] = (name, renamed(tool, model_name))
                names.append(model_name)
        agent.sessions[name] = session
        agent.failed_servers.pop(name, None)
        # Read again: the user may have used the switch while embedding ran.
        agent.set_mcp_enabled(name, name not in agent._disabled_mcps(), save=False)
        if not spec.builtin:
            self._add_capability(spec, names)
        return {**result, "tools": len(names)}

    async def unavailable(self, spec: ServerSpec, error: str) -> None:
        agent, name = self.agent, spec.name
        print(f"  [ERROR] MCP '{name}' is not running: {error}")
        agent.sessions.pop(name, None)
        agent.enabled_mcps.discard(name)
        agent.failed_servers[name] = error
        self._forget_tools(name)
        self.registry.set_server_available(name, False)
        if not spec.builtin:
            # Kept, so the Router can tell the user that it failed.
            self._add_capability(spec, [])

    async def retract(self, name: str) -> None:
        agent = self.agent
        agent.sessions.pop(name, None)
        agent.enabled_mcps.discard(name)
        agent.failed_servers.pop(name, None)
        self.installed.pop(name, None)
        self._forget_tools(name)
        await asyncio.to_thread(self.registry.remove_server, name)
        if name in agent._disabled_mcps():
            agent._save_mcp_policy(name, True)  # adding it again should not start switched off

    def _forget_tools(self, server: str) -> None:
        # In place: the execution gateway holds a reference to this dict.
        for key in [key for key, (owner, _) in self.agent.tool_map.items() if owner == server]:
            del self.agent.tool_map[key]

    def _add_capability(self, spec: ServerSpec, names: list[str]) -> None:
        # Nobody has to write a purpose: the name and the tool names say what it is.
        purpose = spec.description or f"Anything involving the user's {spec.name.replace('-', ' ')}"
        description = purpose.rstrip(".") + "."
        if names:
            # A short purpose alone is often too vague to route on.
            description += f" Tools include: {', '.join(names[:20])}."
        self.installed[spec.name] = {"description": description, "mcps": [spec.name]}


def create_hub(host: JarvisHubHost, builtins: dict, **connection_factories: Any) -> McpHub:
    reserved = {*builtins, *CAPABILITY_REGISTRY, *SERVER_CAPABILITY_MAP.values(), *_RESERVED_NAMES}
    return McpHub(
        host,
        ConfigStore(_config_file(), reserved=reserved),
        builtins,
        connect_timeout=float(os.environ.get("JARVIS_MCP_CONNECT_TIMEOUT", "90")),
        **connection_factories,
    )
