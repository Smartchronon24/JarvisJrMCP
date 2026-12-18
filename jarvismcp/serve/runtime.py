"""JarvisMCP without Jarvis: the hub, registry, retrieval, policy and execution, wired together.

It only reads the configuration. Adding and confirming servers is done by the dashboard
or the ``jarvismcp`` command, and this picks the changes up while it runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Any, Awaitable, Callable, Iterable, Literal, Mapping

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from qdrant_client import QdrantClient

from jarvismcp.access.execution import ExecutionResult, ToolExecutionGateway
from jarvismcp.access.gateway import GatewaySearchRequest, JarvisToolGateway
from jarvismcp.access.permissions import Permissions
from jarvismcp.access.policy import is_read_only
from jarvismcp.access.switches import Switches
from jarvismcp.catalog.models import ToolMetadata, guess_capability
from jarvismcp.catalog.registry import ToolRegistry
from jarvismcp.hub import ConfigStore, Endpoint, McpHub, ServerSpec, SpecError
from jarvismcp.hub.launch import user_server_params
from jarvismcp.retrieval.cache import CachedEmbedder
from jarvismcp.retrieval.discovery import HybridToolDiscovery
from jarvismcp.retrieval.semantic import coerce_embedder

logger = logging.getLogger("jarvismcp.serve")

MAX_APPROVAL_CHARS = 1500  # more wouldn't fit in the window, and nobody can approve what they can't see


@dataclass
class ServeConfig:
    config_file: Path
    # A JSON file {"disabled": [server, ...]}, such as the one the Jarvis dashboard writes.
    policy_file: Path | None = None
    builtins: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    reserved: frozenset[str] = frozenset()
    read_only_tools: Mapping[str, AbstractSet[str]] = field(default_factory=dict)
    # "refuse": only tools that just read run. "ask": the others wait for approve().
    writes: Literal["refuse", "ask"] = "refuse"
    approve: Callable[[str], Awaitable[bool]] | None = None
    audit: Callable[[dict[str, Any]], None] | None = None
    embedder: Any = None
    poll_seconds: float = 2.0
    retry_seconds: float = 60.0
    startup_wait: float = 50.0
    connect_timeout: float = 90.0
    # The user's choice per tool. See access/permissions.py.
    permissions_file: Path | None = None
    # Where embeddings of tool profiles are kept between sessions.
    cache_file: Path | None = None


class _SharedStore(ConfigStore):
    """Only servers shared with coding agents: the others aren't even started."""

    def load(self):
        specs, errors = super().load()
        return {name: spec for name, spec in specs.items() if spec.coding_agents}, errors


class _Host:
    def __init__(self, runtime: "Runtime") -> None:
        self.runtime = runtime

    def exclusive(self):
        return self.runtime.no_calls_running()

    def prepare(self, spec: ServerSpec) -> tuple[StdioServerParameters | Endpoint, dict[str, Any]]:
        if spec.url:
            return spec.endpoint, {}
        if not spec.builtin:
            return user_server_params(spec, self.runtime.config.config_file), {}
        if spec.cwd:
            Path(spec.cwd).mkdir(parents=True, exist_ok=True)
        env = dict(spec.env) if spec.env is not None else None
        return StdioServerParameters(command=spec.command, args=list(spec.args), env=env, cwd=spec.cwd), {}

    async def confirm(self, action: str, spec: ServerSpec) -> bool:
        # A harness can trigger a sync, so serving never approves a new program.
        return False

    async def publish(self, spec: ServerSpec, session: Any, tools: list[tuple[str, Any]]) -> dict[str, Any]:
        rt, name = self.runtime, spec.name
        rt.registry.set_server_enabled(name, rt.switches.is_on(name))
        rt.registry.retry_indexing()
        result = await asyncio.to_thread(
            rt.registry.replace_server,
            name,
            tools,
            capability=guess_capability(name) if spec.builtin else name,
            exposed=spec.coding_agents,
        )
        registered = set(result.pop("names"))
        rt.forget_tools(name)
        for model_name, tool in tools:
            key = f"{name}__{model_name}"
            if key in registered:
                rt.tool_map[key] = (name, tool)
        rt.sessions[name] = session
        return {**result, "tools": len(registered)}

    async def unavailable(self, spec: ServerSpec, error: str) -> None:
        self.runtime.sessions.pop(spec.name, None)
        self.runtime.forget_tools(spec.name)
        self.runtime.registry.set_server_available(spec.name, False)

    async def retract(self, name: str) -> None:
        self.runtime.sessions.pop(name, None)
        self.runtime.forget_tools(name)
        await asyncio.to_thread(self.runtime.registry.remove_server, name)


class Runtime:
    def __init__(
        self,
        config: ServeConfig,
        *,
        transport: Callable[..., Any] = stdio_client,
        session_factory: Callable[..., Any] = ClientSession,
    ) -> None:
        if config.writes not in ("refuse", "ask"):
            raise ValueError('writes must be "refuse" or "ask"')
        if config.writes == "ask" and config.approve is None:
            raise ValueError('writes="ask" needs a way to ask')
        self.config = config
        # In memory always: Jarvis may be running, and a Qdrant folder allows one process.
        embedder = config.embedder
        if config.cache_file is not None:
            embedder = CachedEmbedder(coerce_embedder(embedder), config.cache_file)
        self.registry = ToolRegistry(embedder=embedder, qdrant_client=QdrantClient(":memory:"))
        # The harness's model writes the search, so its meaning isn't guessed again here.
        self.registry.set_discovery_strategy(HybridToolDiscovery(intent_rules=False))
        self.switches = Switches(config.policy_file)
        self.permissions = Permissions(config.permissions_file)
        self.sessions: dict[str, Any] = {}
        self.tool_map: dict[str, tuple[str, Any]] = {}
        self._store = _SharedStore(config.config_file, reserved={*config.reserved, *config.builtins})
        self.hub = McpHub(
            _Host(self), self._store, config.builtins, enabled=self.switches.is_on,
            connect_timeout=config.connect_timeout, transport=transport, session_factory=session_factory,
        )
        self.gateway = JarvisToolGateway(
            self.registry, ToolExecutionGateway(self.registry, self.sessions, self.tool_map)
        )
        self._gate = asyncio.Lock()
        self._calls = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._started = asyncio.Event()
        self._task: asyncio.Task | None = None

    # -- lifetime ------------------------------------------------------------

    def start(self) -> None:
        """Returns at once: a harness gives up if the handshake waits for every server."""
        self._task = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=10)
        await self.hub.close()

    def _changed_files(self) -> tuple:
        stamps = []
        for path in (self._store.path, self._store.approved_path):
            try:
                stat = path.stat()
                stamps.append((stat.st_mtime_ns, stat.st_size))
            except OSError:
                stamps.append(None)
        return tuple(stamps)

    async def _supervise(self) -> None:
        seen = self._changed_files()
        marks = self._store.restarts() or {}
        try:
            await self.hub.start()
        except Exception:
            logger.exception("Could not start the MCP servers.")
        finally:
            self._started.set()

        loop = asyncio.get_running_loop()
        retry_at = loop.time() + self.config.retry_seconds
        while True:
            await asyncio.sleep(self.config.poll_seconds)
            try:
                now, requested = self._changed_files(), self._store.restarts()
                restart: set[str] = set()
                if requested is not None:
                    restart = {name for name, mark in requested.items() if marks.get(name) != mark}
                    marks = requested
                if now != seen or restart:
                    seen = now
                    await self.hub.sync(restart=restart)
                self.apply_switches()
                await self.hub.apply_switches()
                if loop.time() >= retry_at:
                    retry_at = loop.time() + self.config.retry_seconds
                    # An app such as Obsidian may have been closed when this started.
                    for server in self.hub.servers():
                        if server["status"] == "failed":
                            await self.hub.restart(server["id"])
            except Exception:
                logger.exception("Could not update the MCP servers.")

    @asynccontextmanager
    async def no_calls_running(self):
        async with self._gate:
            await self._idle.wait()
            yield

    @asynccontextmanager
    async def _call_running(self):
        async with self._gate:
            self._calls += 1
            self._idle.clear()
        try:
            yield
        finally:
            self._calls -= 1
            if not self._calls:
                self._idle.set()

    async def wait_started(self) -> bool:
        try:
            await asyncio.wait_for(self._started.wait(), self.config.startup_wait)
        except TimeoutError:
            return False
        return True

    # -- catalog -------------------------------------------------------------

    def forget_tools(self, server: str) -> None:
        for key in [key for key, (owner, _) in self.tool_map.items() if owner == server]:
            del self.tool_map[key]

    def disabled(self) -> set[str]:
        try:
            configured: Iterable[str] = self._store.load()[0]
        except SpecError:
            configured = ()
        running = [server["id"] for server in self.hub.servers()]
        return self.switches.disabled({*self.config.builtins, *configured, *running})

    def apply_switches(self) -> set[str]:
        """Read again on every request, so the dashboard's switch acts immediately."""
        disabled = self.disabled()
        for server in self.registry.all_servers():
            self.registry.set_server_enabled(server, server not in disabled)
        return disabled

    def server_names(self) -> list[str]:
        """Known before anything has started."""
        try:
            shared: Iterable[str] = self._store.load()[0]
        except SpecError:
            shared = ()
        disabled = self.disabled()
        return [name for name in dict.fromkeys([*self.config.builtins, *shared]) if name not in disabled]

    def servers(self) -> list[dict[str, Any]]:
        disabled = self.apply_switches()
        known = {server["id"]: server for server in self.hub.servers()}
        result = []
        for name in dict.fromkeys([*self.server_names(), *known, *disabled]):
            if name not in known and name not in self.server_names():
                continue  # switched off and not shared
            server = known.get(name, {})
            status = server.get("status", "starting")
            if name in disabled:
                status = "switched_off"
            elif status == "switched_off":
                status = "starting"  # switched on a moment ago
            entry = {"name": name, "status": status, "tools": len(self.tools(name))}
            error = self.switches.error if status == "switched_off" else server.get("error")
            if error and status != "connected":
                entry["error"] = error.splitlines()[0][:200]
            result.append(entry)
        return result

    def tools(self, server: str) -> list[ToolMetadata]:
        found = self.registry.get_tools(servers=[server], enabled_only=True, available_only=True)
        return [meta for meta in found if meta.exposed and self.permissions.get(meta.name) != "block"]

    async def find(self, query: str, server: str | None = None) -> list[dict[str, Any]]:
        self.apply_switches()
        named = self.registry.get_tool(query.strip())
        request = GatewaySearchRequest(query=query, servers=(server,) if server else ())
        # Embedding is blocking network I/O.
        found = (await asyncio.to_thread(self.gateway.search, request)).tools
        found = [tool for tool in found if self.permissions.get(tool["name"]) != "block"]
        usable = named and named.enabled and named.available and named.exposed
        if usable and server in (None, named.server) and self.permissions.get(named.name) != "block":
            first = {"name": named.name, "description": named.description, "input_schema": named.input_schema}
            found = [first, *(tool for tool in found if tool["name"] != named.name)]
        return found

    # -- calling -------------------------------------------------------------

    def _identity(self, meta: ToolMetadata) -> tuple:
        session = self.sessions.get(meta.server)
        return meta.tool_name, meta.description, repr(meta.input_schema), id(session)

    async def call(self, name: str, arguments: dict[str, Any]) -> ExecutionResult:
        self.apply_switches()
        meta = self.registry.get_tool(name)
        approval = None
        if meta is None:
            result = _error("unknown_tool", f"There is no tool '{name}'. Use find_tools or list_tools for exact names.")
        elif not (meta.exposed and meta.enabled and meta.available):
            result = _error("unavailable_tool", f"'{name}' is switched off, not shared or not connected.")
        elif self.permissions.get(name) == "block":
            result = _blocked(name)
        else:
            refusal = None
            level = self.permissions.get(name)
            if level == "allow":
                approval = "allowed"
            elif level == "ask":
                approval, refusal = await self._approve(meta, arguments)
            elif is_read_only(meta.server, meta.tool_name, arguments, self.config.read_only_tools):
                approval = "auto"
            elif self.config.writes != "ask":
                approval, refusal = "denied", (
                    f"'{meta.name}' may change or send something, and this server only allows reading. "
                    "It was not run. Don't try to get around this: tell the user."
                )
            else:
                approval, refusal = await self._approve(meta, arguments)
            if refusal:
                result = _error("not_approved", refusal)
            else:
                try:
                    result = await self._execute(meta, name, arguments, approved=approval == "approved")
                except asyncio.CancelledError:
                    # The harness gave up. The tool may or may not have finished.
                    self._record(name, meta, arguments, approval, _error("interrupted", "The harness cancelled the call."))
                    raise
        self._record(name, meta, arguments, approval, result)
        return result

    async def _approve(self, meta: ToolMetadata, arguments: dict[str, Any]) -> tuple[str, str | None]:
        if self.config.approve is None:
            return "denied", f"'{meta.name}' needs the user's approval and there is no way to ask, so it was not run."
        shown = _visible(json.dumps(arguments, indent=1, ensure_ascii=False))
        if len(shown) > MAX_APPROVAL_CHARS:
            return "denied", "The arguments are too long to show for approval, so it was not run."
        before = self._identity(meta)
        text = f"A coding agent wants to run this tool.\n\n{_visible(meta.name)}\n\n{shown}\n\nAllow this one call?"
        if not await self.config.approve(text):
            return "denied", "The user declined or didn't answer, so it was not run. Don't retry it."
        current = self.registry.get_tool(meta.name)
        if current is None or self._identity(current) != before:
            return "denied", "The tool changed while waiting for approval, so it was not run."
        return "approved", None

    async def _execute(self, meta: ToolMetadata, name: str, arguments: dict, approved: bool) -> ExecutionResult:
        before = self._identity(meta)
        async with self._call_running():
            self.apply_switches()
            current = self.registry.get_tool(name)
            if current is None or (approved and self._identity(current) != before):
                return _error("not_approved", "The tool changed or went away, so it was not run.")
            if self.permissions.get(name) == "block":
                return _blocked(name)
            result = await self.gateway.execute(name, arguments)
        if result.status == "invalid_arguments":
            # The model can correct itself without another search.
            schema = json.dumps(current.input_schema, ensure_ascii=False)
            return _error("invalid_arguments", f"{result.content}\nIts input schema: {schema}")
        return result

    def _record(self, name, meta, arguments, approval, result: ExecutionResult) -> None:
        if self.config.audit is None:
            return
        if result.status == "not_approved":
            outcome = "rejected"
        elif result.status in ("unknown_tool", "unavailable_tool", "forbidden"):
            outcome = "blocked"
        else:
            outcome = "failed" if result.is_error else "succeeded"
        try:
            self.config.audit({
                "call_id": f"mcp-{uuid.uuid4().hex}",
                "server": meta.server if meta else None,
                "tool": meta.tool_name if meta else name,
                "arguments": arguments,
                "approval": approval,
                "outcome": outcome,
                "error_type": result.error_type if result.is_error else None,
                "detail": result.content,
                "result_chars": len(result.content),
                "duration_ms": (result.metadata or {}).get("duration_ms"),
            })
        except Exception:
            logger.exception("Could not record the tool call.")


def _error(status: str, message: str) -> ExecutionResult:
    return ExecutionResult.from_error(status=status, error_type=status, message=message, retryable=False)


def _blocked(name: str) -> ExecutionResult:
    return _error("forbidden", f"The user has blocked '{name}'. Don't try to get around this: tell the user.")


def _visible(text: str) -> str:
    """Show invisible and direction-changing characters instead of obeying them."""
    return "".join(char if char.isprintable() or char == "\n" else repr(char)[1:-1] for char in text)
