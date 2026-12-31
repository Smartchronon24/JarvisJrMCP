"""Keep running MCP servers in step with what is configured."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncContextManager, Awaitable, Callable, Collection, Mapping, Protocol

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from jarvismcp.hub.connection import Connection, describe_error, name_tools
from jarvismcp.hub.remote import Endpoint
from jarvismcp.hub.spec import ServerSpec, SpecError, parse_spec
from jarvismcp.hub.store import ConfigStore

logger = logging.getLogger("jarvismcp.hub")


class HubHost(Protocol):
    """What the hub needs from the program using it."""

    def prepare(self, spec: ServerSpec) -> tuple[StdioServerParameters | Endpoint, dict[str, Any]]:
        """How to start or reach the server, and any extra ClientSession options.

        For a server with a url, return ``spec.endpoint``.
        """

    async def confirm(self, action: str, spec: ServerSpec) -> bool:
        """Ask the user. ``action`` is "add", "changed" or "remove"."""

    def exclusive(self) -> AsyncContextManager[None]:
        """Held while tools are swapped: the host should have no request in progress."""

    async def publish(self, spec: ServerSpec, session: Any, tools: list[tuple[str, Any]]) -> dict[str, Any]:
        """Make exactly these tools usable (index, route, execute). Returns report fields."""

    async def unavailable(self, spec: ServerSpec, error: str) -> None:
        """The server is configured but not running."""

    async def retract(self, name: str) -> None:
        """The server is no longer configured: forget it."""


class McpHub:
    def __init__(
        self,
        host: HubHost,
        store: ConfigStore,
        builtins: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        enabled: Callable[[str], bool] = lambda name: True,
        keep_running: bool = True,
        connect_timeout: float = 90.0,
        list_timeout: float = 20.0,
        transport: Callable[..., Any] = stdio_client,
        session_factory: Callable[..., Any] = ClientSession,
    ) -> None:
        self.host = host
        self.store = store
        self.connect_timeout = connect_timeout
        self.list_timeout = list_timeout
        self.config_error: str | None = None
        self.report: dict[str, dict[str, Any]] = {}  # progress of the latest operation
        self._enabled = enabled
        # False for a program that only manages servers: each runs just long enough to list its tools.
        self._keep_running = keep_running
        self._listed: set[str] = set()
        self._builtins = {
            name: ServerSpec.from_builtin(name, config) for name, config in (builtins or {}).items()
        }
        self._transport = transport
        self._session_factory = session_factory
        # Only trusted definitions ever get into _known, so restart can start any of them.
        self._known: dict[str, ServerSpec] = {}
        self._waiting: dict[str, ServerSpec] = {}  # configured, but not confirmed
        self._invalid: dict[str, str] = {}
        self._errors: dict[str, str] = {}
        self._connections: dict[str, Connection] = {}
        self._off: set[str] = set()  # configured and switched off, so not running
        self._lock = asyncio.Lock()  # one operation at a time
        self._auto: dict[str, asyncio.Task] = {}
        self._closed = False

    # -- state ---------------------------------------------------------------

    def servers(self) -> list[dict[str, Any]]:
        """Every configured server, safe to show: no setting values and no arguments."""
        result = []
        for name in dict.fromkeys([*self._known, *self._waiting, *self._invalid]):
            # What is running is the confirmed definition. A hand edit waits beside it.
            spec = self._known.get(name) or self._waiting.get(name)
            edited = name in self._waiting and name in self._known
            connection = self._connections.get(name)
            shadowing = name in self._invalid and name in self._builtins
            if name in self._invalid and not shadowing:
                status, error = "invalid", self._invalid[name]
            elif name in self._waiting and not edited:
                status, error = "needs_confirmation", "Press Sync tools to review and confirm it."
            elif name in self._off:
                status, error = "switched_off", None
            elif connection is not None and connection.alive:
                status, error = "connected", self._errors.get(name)
            elif name in self._listed:
                status, error = "ready", None
            else:
                status, error = "failed", self._errors.get(name)
            if shadowing and not error:
                error = f"An added entry also named '{name}' is ignored: a built-in has that name."
            result.append({
                "id": name,
                "builtin": bool(spec and spec.builtin),
                "description": spec.description if spec else "",
                "coding_agents": bool(spec and spec.coding_agents),
                "status": status,
                "error": error,
                # The old settings still run, so the status is theirs. This says there is an edit to review.
                "pending_edit": edited,
            })
        return result

    def _step(self, name: str, status: str, **fields: Any) -> None:
        self.report[name] = {**self.report.get(name, {}), "name": name, "status": status, **fields}

    def _read_config(self) -> tuple[dict[str, ServerSpec], dict[str, str]] | None:
        try:
            loaded = self.store.load()
        except SpecError as exc:
            self.config_error = str(exc)
            return None
        self.config_error = None
        return loaded

    # -- operations ----------------------------------------------------------

    async def start(self) -> tuple[list[str], list[str]]:
        """Start everything trusted. Never asks: unconfirmed servers wait for a sync."""
        async with self._lock:
            specs = list(self._builtins.values())
            loaded = self._read_config()
            if loaded is not None:
                users, self._invalid = loaded
                for name, spec in users.items():
                    if self.store.is_approved(spec):
                        specs.append(spec)
                    else:
                        self._waiting[name] = spec
            for spec in specs:
                self._known[spec.name] = spec
                await self._safely(spec, self._replace_if_on(spec))
            working = {*self._connections, *self._listed}
            connected = [spec.name for spec in specs if spec.name in working]
            failed = [spec.name for spec in specs if spec.name not in {*working, *self._off}]
            self.report = {}
            return connected, failed

    async def sync(self, *, restart: Collection[str] = ()) -> None:
        """Connect what is new, drop what is gone and re-read every server's tools.

        Servers in ``restart`` get a new process instead, as their code may have changed.
        """
        async with self._lock:
            self.report = {}
            specs = list(self._builtins.values())
            loaded = self._read_config()
            if loaded is None:
                # An unreadable file must not be taken for "remove everything".
                specs += [spec for spec in self._known.values() if not spec.builtin]
            else:
                users, self._invalid = loaded
                configured = {*self._builtins, *users, *self._invalid}
                for name in [name for name in self._known if name not in configured]:
                    await self._retract(name)
                for name in [name for name in self._waiting if name not in users]:
                    del self._waiting[name]
                for name, error in self._invalid.items():
                    self._step(name, "failed", error=error)
                specs += users.values()
            for spec in specs:
                self._step(spec.name, "queued")
            for spec in specs:
                await self._safely(spec, self._sync_one(spec, restart=spec.name in restart))

    async def _sync_one(self, spec: ServerSpec, *, restart: bool = False) -> None:
        name = spec.name
        # While the file is unreadable, only definitions that are already trusted get here.
        trusted = spec.builtin or self.config_error is not None or self.store.is_approved(spec)
        if not trusted:
            self._step(name, "confirm")
            if not await self.host.confirm("changed", spec):
                self._waiting[name] = spec
                running = self._known.get(name)
                if running is not None and self._enabled(name) == (name in self._off):
                    await self._replace_if_on(running)  # the old copy still follows its switch
                self._step(name, "cancelled")
                return
            self.store.approve(spec)
        self._waiting.pop(name, None)
        if not self._enabled(name):
            await self._park(spec)
            return
        self._off.discard(name)

        connection = self._connections.get(name)
        current = self._known.get(name)
        if connection is not None and not connection.alive:
            await self._drop(spec, "The server stopped.")
        elif not restart and connection is not None and current and current.fingerprint == spec.fingerprint:
            self._step(name, "connecting")
            try:
                tools = await connection.refresh(self.list_timeout)
            except Exception as exc:
                logger.warning("MCP %s stopped answering (%s); reconnecting.", name, describe_error(exc))
                await self._drop(spec, "The server stopped answering.")
            else:
                await self._publish(spec, connection, tools)
                return
        await self._replace(spec)

    async def add(self, name: str, config: Mapping[str, Any]) -> None:
        """Confirm, connect and only then save, so a typo leaves nothing behind."""
        async with self._lock:
            self.report = {}
            spec = self.validate_new(name, config)
            try:
                self._step(name, "confirm")
                if not await self.host.confirm("add", spec):
                    self._step(name, "cancelled")
                    return
                await self._replace(spec, new=True)
            except Exception as exc:
                # trusted: it was already saved, so it must show as failed, not vanish.
                await self._failed(spec, describe_error(exc), trusted=name in self._known)

    def validate_new(self, name: str, config: Mapping[str, Any]) -> ServerSpec:
        spec = parse_spec(name, config, reserved=self.store.reserved | set(self._builtins))
        if name in self._known or name in self.store:
            raise SpecError(f"An MCP named '{name}' already exists. Remove it first.")
        return spec

    def validate_update(self, name: str, config: Mapping[str, Any]) -> ServerSpec:
        if name in self._builtins or name not in self._known:
            raise SpecError(f"There is no confirmed MCP named '{name}' that can be changed.")
        return parse_spec(name, config, reserved=self.store.reserved | set(self._builtins))

    async def update(self, name: str, config: Mapping[str, Any]) -> None:
        """Change a server's settings: confirm, restart it, and go back to the old settings if that fails."""
        spec = self.validate_update(name, config)
        old = self._known[name]
        self.store.replace(spec)
        await self.sync(restart=[name])
        step = dict(self.report.get(name, {}))
        if step.get("status") == "ready":
            return
        self.store.save(old)  # the old settings, confirmed again
        self._waiting.pop(name, None)
        if step.get("status") != "cancelled":
            await self.sync(restart=[name])
        self.report = {name: {**step, "kept_old": True}}

    def check_removable(self, name: str) -> None:
        if name in self._builtins:
            raise SpecError("Built-in servers can't be removed. Switch them off in Settings instead.")
        if name not in {*self._known, *self._waiting, *self._invalid}:
            raise SpecError(f"There is no MCP named '{name}'.")

    async def remove(self, name: str) -> None:
        async with self._lock:
            self.report = {}
            self.check_removable(name)
            spec = self._known.get(name) or self._waiting.get(name) or ServerSpec(name, "")
            try:
                self._step(name, "confirm")
                if not await self.host.confirm("remove", spec):
                    self._step(name, "cancelled")
                    return
                self.store.delete(name)
                self._waiting.pop(name, None)
                self._invalid.pop(name, None)
                await self._retract(name)
            except Exception as exc:
                self._step(name, "failed", error=spec.redact(describe_error(exc)))

    def check_restartable(self, name: str) -> None:
        if name not in self._known:
            raise SpecError(f"There is no confirmed MCP named '{name}'.")

    async def restart(self, name: str) -> None:
        """For a server whose own code changed: re-listing can't see that."""
        async with self._lock:
            self.report = {}
            self.check_restartable(name)
            await self._safely(self._known[name], self._replace_if_on(self._known[name]))

    async def apply_switches(self) -> None:
        """Stop what was switched off and start what was switched on."""
        if all(self._enabled(name) != (name in self._off) for name in self._known):
            return
        async with self._lock:
            for name, spec in list(self._known.items()):
                # A hand edit waiting for confirmation doesn't stop the running copy following its switch.
                on = self._enabled(name)
                if on == (name in self._off):
                    await self._safely(spec, self._replace_if_on(spec))

    async def close(self) -> None:
        self._closed = True
        for task in self._auto.values():
            task.cancel()
        # Last started, first stopped.
        for connection in reversed(list(self._connections.values())):
            await connection.close()
        self._connections.clear()

    # -- building blocks -----------------------------------------------------

    async def _safely(self, spec: ServerSpec, operation: Awaitable[None]) -> None:
        """One bad server never stops the others."""
        try:
            await operation
        except Exception as exc:
            await self._failed(spec, describe_error(exc), trusted=spec.name in self._known)

    async def _failed(self, spec: ServerSpec, message: str, *, trusted: bool) -> None:
        name, error = spec.name, spec.redact(message)
        logger.warning("MCP %s failed: %s", name, error)
        self._errors[name] = error
        self._listed.discard(name)
        self._step(name, "failed", error=error)
        if trusted and name not in self._connections:
            self._known[name] = spec
            async with self.host.exclusive():
                await self.host.unavailable(spec, error)

    async def _replace_if_on(self, spec: ServerSpec) -> None:
        if not self._enabled(spec.name):
            await self._park(spec)
            return
        self._off.discard(spec.name)
        await self._replace(spec)

    async def _park(self, spec: ServerSpec) -> None:
        self._off.add(spec.name)
        self._listed.discard(spec.name)
        self._known[spec.name] = spec
        self._errors.pop(spec.name, None)
        await self._drop(spec, "Switched off.")
        self._step(spec.name, "switched_off")

    async def _replace(self, spec: ServerSpec, *, new: bool = False) -> None:
        """Start the new process, swap, then stop the old one.

        If the new one fails, the old one keeps working.
        """
        name = spec.name
        self._step(name, "connecting")
        try:
            params, options = self.host.prepare(spec)
            connection = Connection(
                params,
                session_options=options,
                capture_errors=not spec.builtin,
                on_tools_changed=lambda conn: self._tools_changed(name, conn),
                transport=self._transport,
                session_factory=self._session_factory,
            )
            await connection.open(self.connect_timeout)
        except Exception as exc:
            if new:
                self._step(name, "failed", error=spec.redact(describe_error(exc)))
            else:
                await self._failed(spec, describe_error(exc), trusted=True)
            return

        try:
            if new:
                self.store.save(spec)
                self._known[name] = spec
            await self._publish(spec, connection, connection.tools)
        finally:
            if self._connections.get(name) is not connection:
                await connection.close()

    async def _publish(self, spec: ServerSpec, connection: Connection, tools: list[Any]) -> None:
        name = spec.name
        self._step(name, "waiting")
        async with self.host.exclusive():
            if self._closed:
                raise RuntimeError("Shutting down.")
            self._step(name, "indexing", tools=len(tools))
            result = await self.host.publish(spec, connection.session, name_tools(name, tools))
            previous = self._connections.get(name)
            if self._keep_running:
                self._connections[name] = connection
            else:
                self._listed.add(name)  # whoever opened the connection closes it
            self._known[name] = spec
            self._errors.pop(name, None)
            if previous is not None and previous is not connection:
                await previous.close()
        self._step(name, "ready", **result)

    async def _drop(self, spec: ServerSpec, error: str) -> None:
        async with self.host.exclusive():
            connection = self._connections.pop(spec.name, None)
            await self.host.unavailable(spec, error)
            if connection is not None:
                await connection.close()

    async def _retract(self, name: str) -> None:
        self._step(name, "waiting")
        async with self.host.exclusive():
            connection = self._connections.pop(name, None)
            await self.host.retract(name)
            self._known.pop(name, None)
            self._errors.pop(name, None)
            self._off.discard(name)
            self._listed.discard(name)
            if connection is not None:
                await connection.close()
        self._step(name, "removed")

    # -- servers that announce tool changes ----------------------------------

    def _tools_changed(self, name: str, connection: Connection) -> None:
        if self._closed or name in self._auto:
            return  # a refresh is already due and will see this change
        self._auto[name] = asyncio.create_task(self._auto_refresh(name, connection))

    async def _auto_refresh(self, name: str, connection: Connection) -> None:
        try:
            await asyncio.sleep(0.5)  # servers often announce several changes at once
            async with self._lock:
                self._auto.pop(name, None)
                if self._connections.get(name) is connection:
                    tools = await connection.refresh(self.list_timeout)
                    await self._publish(self._known[name], connection, tools)
        except Exception as exc:
            logger.warning("Could not refresh the tools of MCP %s: %s", name, describe_error(exc))
        finally:
            if self._auto.get(name) is asyncio.current_task():
                del self._auto[name]
