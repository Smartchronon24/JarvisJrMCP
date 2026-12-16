"""One running MCP server."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import re
import tempfile
from typing import Any, Callable

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from jarvismcp.hub.remote import Endpoint, open_remote

MAX_PAGES = 200
MAX_TOOL_NAME_CHARS = 64  # the limit of OpenAI-compatible APIs, for "server__tool"


def describe_error(exc: BaseException) -> str:
    """The useful message inside anyio's exception groups."""
    while isinstance(getattr(exc, "exceptions", None), (tuple, list)) and exc.exceptions:
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


async def list_all_tools(session: Any) -> list[Any]:
    """``tools/list`` is paginated: follow the cursor to the end."""
    tools: list[Any] = []
    cursor = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        result = await (session.list_tools(cursor=cursor) if cursor else session.list_tools())
        tools.extend(result.tools)
        cursor = getattr(result, "nextCursor", None)
        if not isinstance(cursor, str) or not cursor:
            return tools
        if cursor in seen:
            break
        seen.add(cursor)
    raise RuntimeError("The server's tool list never ends.")


def name_tools(server: str, tools: list[Any]) -> list[tuple[str, Any]]:
    """Pair each tool with a name that model APIs accept.

    MCP allows dots and long names, and model APIs reject the whole request for one
    such name. The tool object keeps its real name, which is what gets called.
    """
    room = MAX_TOOL_NAME_CHARS - len(server) - 2
    named: dict[str, Any] = {}
    for tool in tools:
        real = getattr(tool, "name", None)
        if not isinstance(real, str) or not real.strip():
            continue
        name = real
        if len(real) > room or not re.fullmatch(r"[A-Za-z0-9_-]+", real):
            digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:8]
            name = f"{re.sub(r'[^A-Za-z0-9_-]', '_', real)[:room - 9]}_{digest}"
        named.setdefault(name, tool)
    return list(named.items())


def renamed(tool: Any, name: str) -> Any:
    """``tool`` as the model should see it."""
    if tool.name == name:
        return tool
    alias = copy.copy(tool)
    alias.name = name
    return alias


class Connection:
    """Owns a server's process or HTTP connection, and its session, in a task of its own.

    anyio requires the task that opened the stdio client to be the one that closes it.
    With one task per server, any request can open or close any server, and one
    server failing cannot cancel another or the caller.
    """

    def __init__(
        self,
        params: StdioServerParameters | Endpoint,
        *,
        session_options: dict[str, Any] | None = None,
        capture_errors: bool = False,
        on_tools_changed: Callable[["Connection"], None] | None = None,
        transport: Callable[..., Any] = stdio_client,
        session_factory: Callable[..., Any] = ClientSession,
    ) -> None:
        self.params = params
        self.session: Any = None
        self.tools: list[Any] = []
        self._options = dict(session_options or {})
        self._remote = isinstance(params, Endpoint)
        self._capture_errors = capture_errors and not self._remote  # only a process has stderr
        self._on_tools_changed = on_tools_changed
        self._transport = open_remote if self._remote else transport
        self._session_factory = session_factory
        self._stop: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

    @property
    def alive(self) -> bool:
        return self._task is not None and not self._task.done() and self.session is not None

    async def _on_message(self, message: Any) -> None:
        if (
            self._on_tools_changed is not None
            and isinstance(message, types.ServerNotification)
            and isinstance(message.root, types.ToolListChangedNotification)
        ):
            self._on_tools_changed(self)  # must not await: this runs in the receive loop
        await anyio.lowlevel.checkpoint()

    async def open(self, timeout: float) -> None:
        self._stop = asyncio.Event()
        ready = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(ready, timeout))
        try:
            await asyncio.shield(ready)
        except asyncio.CancelledError:
            self._task.cancel()
            raise

    async def _run(self, ready: asyncio.Future, timeout: float) -> None:
        errors = tempfile.TemporaryFile() if self._capture_errors else None
        failure = "The server stopped."
        timed_out = False
        try:
            transport_options = {"errlog": errors} if errors else {}
            async with self._transport(self.params, **transport_options) as (read, write):
                options = dict(self._options)
                if self._on_tools_changed is not None:
                    options["message_handler"] = self._on_message
                async with self._session_factory(read, write, **options) as session:
                    try:
                        # Timed out here rather than by cancelling the task, so the stdio
                        # client still runs its shutdown and kills the whole process tree.
                        with anyio.fail_after(timeout):
                            await session.initialize()
                            self.tools = await list_all_tools(session)
                    except TimeoutError:
                        timed_out = True
                        raise
                    self.session = session
                    if not ready.done():
                        ready.set_result(None)
                    await self._stop.wait()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            failure = f"No answer within {timeout:g} seconds." if timed_out else describe_error(exc)
        finally:
            self.session = None
            if errors is not None:
                if not ready.done():
                    errors.seek(0, 2)
                    errors.seek(max(0, errors.tell() - 1500))
                    tail = errors.read().decode("utf-8", errors="replace").strip()
                    if tail:
                        failure = f"{failure}\n{tail}"
                errors.close()
            if not ready.done():
                ready.set_exception(RuntimeError(failure))

    async def refresh(self, timeout: float) -> list[Any]:
        if not self.alive:
            raise RuntimeError("The server is not running.")
        self.tools = await asyncio.wait_for(list_all_tools(self.session), timeout)
        return self.tools

    async def close(self, timeout: float = 15.0) -> None:
        task = self._task
        if task is None or task.done():
            return
        self._stop.set()
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            task.cancel()
            await asyncio.wait({task}, timeout=timeout)
