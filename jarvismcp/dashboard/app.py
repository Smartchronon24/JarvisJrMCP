"""The dashboard's web server. No model and no API key are involved.

It changes the same files harness sessions watch, so they follow within seconds. It doesn't
keep MCP servers running: each is started only long enough to read its tools.

A browser tool driven by a model can click this page. So whatever gives a harness more
(a new program, a looser permission, a new connection) is confirmed outside the browser.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import subprocess
import sys
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Any, Callable, Mapping

from mcp import StdioServerParameters
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from jarvismcp import __version__, gallery, native_confirm, presets
from jarvismcp.access.permissions import LEVELS, Permissions
from jarvismcp.access.policy import is_read_only
from jarvismcp.access.switches import Switches
from jarvismcp.calllog import CallLog
from jarvismcp.dashboard.admin import McpAdmin
from jarvismcp.dashboard import importing
from jarvismcp.dashboard.connect import ConnectError, Connector
from jarvismcp.dashboard.local import LocalOnlyMiddleware
from jarvismcp.hub import ConfigStore, McpHub, ServerSpec, SpecError
from jarvismcp.hub.launch import user_server_params

logger = logging.getLogger("jarvismcp.dashboard")

STATIC = Path(__file__).resolve().parent / "static"
POLL_SECONDS = 1.0
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
}
_QUESTIONS = {
    "add": "Add this MCP server to JarvisMCP?\n\nJarvisMCP and your harnesses will use it.",
    "changed": "Trust this new or edited MCP server?",
    "remove": "Remove this MCP server from JarvisMCP?\n\nIts saved settings will be deleted.",
}


@dataclass
class Profile:
    """What this dashboard manages."""

    config_file: Path
    switches_file: Path
    # The command a harness runs.
    serve_command: list[str]
    builtins: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    reserved: frozenset[str] = frozenset()
    read_only_tools: Mapping[str, AbstractSet[str]] = field(default_factory=dict)
    # calls(limit) -> rows. It may also offer quotas() and set_quota(provider, limit, period_start, used).
    log: Any = None
    # Called about once a second with the names that are on, for a host with helpers to start.
    tick: Callable[[set[str]], None] | None = None
    # What a server that is on should warn about, by name.
    warnings: Callable[[], Mapping[str, str]] | None = None

    @classmethod
    def standalone(cls, config_file: Path) -> "Profile":
        config_file = Path(config_file).resolve()
        return cls(
            config_file=config_file,
            switches_file=config_file.with_name(f"{config_file.stem}.switches.json"),
            serve_command=[sys.executable, "-m", "jarvismcp", "serve", "--config", str(config_file)],
            log=CallLog(CallLog.beside(config_file)),
        )


class _Host:
    def __init__(self, dashboard: "Dashboard") -> None:
        self.dashboard = dashboard

    def exclusive(self):
        return nullcontext()

    def prepare(self, spec: ServerSpec):
        if spec.url:
            return spec.endpoint, {}
        if not spec.builtin:
            return user_server_params(spec, self.dashboard.store.path), {}
        if spec.cwd:
            Path(spec.cwd).mkdir(parents=True, exist_ok=True)
        env = dict(spec.env) if spec.env is not None else None
        return StdioServerParameters(command=spec.command, args=list(spec.args), env=env, cwd=spec.cwd), {}

    async def confirm(self, action: str, spec: ServerSpec) -> bool:
        details = f"Name: {spec.name}" if action == "remove" else spec.confirmation_text()
        return await self.dashboard.ask(f"{_QUESTIONS[action]}\n\n{details}")

    async def publish(self, spec: ServerSpec, session: Any, tools: list[tuple[str, Any]]) -> dict[str, Any]:
        found = {name: (getattr(tool, "description", "") or "").strip() for name, tool in tools}
        before = set(self.dashboard.tools.get(spec.name, ()))
        self.dashboard.tools[spec.name] = found
        return {"tools": len(found), "added": len(set(found) - before), "removed": len(before - set(found))}

    async def unavailable(self, spec: ServerSpec, error: str) -> None:
        self.dashboard.tools.pop(spec.name, None)

    async def retract(self, name: str) -> None:
        self.dashboard.tools.pop(name, None)
        try:
            self.dashboard.permissions.forget_allowed(name)
        except OSError:
            logger.exception("Could not update the permissions of a removed server.")
        switches = self.dashboard.switches
        if not switches.is_on(name) and not switches.error:
            switches.set(name, True, self.dashboard.names())  # adding it again should not start switched off


def _error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request) -> dict[str, Any] | None:
    # Browsers can't send JSON to another origin without asking first.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return None
    try:
        data = await request.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class Dashboard:
    def __init__(self, profile: Profile, *, connector: Connector | None = None) -> None:
        self.profile = profile
        self.connector = connector or Connector(profile.serve_command)
        self.tools: dict[str, dict[str, str]] = {}
        self.switches = Switches(profile.switches_file)
        self.permissions = Permissions(Permissions.beside(profile.config_file))
        self.store = ConfigStore(profile.config_file, reserved=profile.reserved)
        if profile.reserved:
            self.store.declare_reserved(profile.reserved)
        self.hub = McpHub(_Host(self), self.store, profile.builtins, enabled=self.switches.is_on, keep_running=False)
        self.admin = McpAdmin(lambda: self, asyncio.Lock(), share_all=True)
        self._asking = asyncio.Lock()
        self._task: asyncio.Task | None = None

    async def ask(self, text: str) -> bool:
        async with self._asking:  # one window at a time
            return await asyncio.to_thread(native_confirm.ask, text)

    # -- lifetime ------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        await self.admin.stop()
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=10)
        await self.hub.close()

    def _stamps(self) -> tuple:
        stamps = []
        for path in (self.store.path, self.store.approved_path):
            try:
                stat = path.stat()
                stamps.append((stat.st_mtime_ns, stat.st_size))
            except OSError:
                stamps.append(None)
        return tuple(stamps)

    async def _supervise(self) -> None:
        # In the background, so the page opens before every server has been checked.
        seen = self._stamps()
        try:
            await self.hub.start()
        except Exception:
            logger.exception("Could not check the MCP servers.")
        while True:
            try:
                now = self._stamps()
                if now != seen and not self.admin._running:
                    seen = now
                    await self.hub.sync()  # something else added or removed a server
                await self.hub.apply_switches()
                if self.profile.tick is not None:
                    names = self.names()
                    self.profile.tick(set(names) - self.switches.disabled(names))
            except Exception:
                logger.exception("Could not update the MCP servers.")
            await asyncio.sleep(POLL_SECONDS)

    def names(self) -> list[str]:
        try:
            added = list(self.store.load()[0])
        except SpecError:
            added = []
        return list(dict.fromkeys([*self.profile.builtins, *added, *(server["id"] for server in self.hub.servers())]))

    def reads(self, server: str, tool: str) -> bool:
        return is_read_only(server, tool, {}, self.profile.read_only_tools)

    # -- servers and tools ---------------------------------------------------

    def state(self) -> dict[str, Any]:
        names = self.names()
        off = self.switches.disabled(names)
        known = {server["id"]: server for server in self.hub.servers()}
        warnings = self.profile.warnings() if self.profile.warnings else {}
        servers = []
        for name in names:
            server = known.get(name, {})
            status = "switched_off" if name in off else server.get("status", "checking")
            if status == "switched_off" and name not in off:
                status = "checking"
            tools = [
                {
                    "name": tool, "description": description[:400],
                    "read": self.reads(name, tool), "level": self.permissions.get(f"{name}__{tool}"),
                }
                for tool, description in self.tools.get(name, {}).items()
            ]
            servers.append({
                "id": name,
                "builtin": name in self.profile.builtins,
                "shared": name in self.profile.builtins or bool(server.get("coding_agents")),
                "on": name not in off,
                "status": status,
                "error": server.get("error") if status != "switched_off" else None,
                "warning": (
                    "You edited this server's settings by hand. The old settings are still running. "
                    "Press Sync and confirm to use the edit."
                    if server.get("pending_edit") else warnings.get(name) if name not in off else None
                ),
                "tools": tools,
            })
        errors = [self.switches.error, self.permissions.error, self.hub.config_error]
        return {
            "presets": self.presets(names),
            "gallery": gallery.listing(set(names)),
            "scoped": gallery.scoped(),
            "folders": gallery.folder_access(self._existing()),
            "keys": self.keys(),
            "about": {"version": __version__, "servers_file": str(self.profile.config_file), "platform": sys.platform},
            "home": str(Path.home()),
            "servers": servers,
            "errors": [error for error in errors if error],
            "can_confirm": sys.platform == "win32",
        }

    def presets(self, names: list[str]) -> list[dict[str, Any]]:
        """Servers that come with the package, leaving out any the host already provides."""
        found = []
        for name, preset in presets.PRESETS.items():
            if name in self.profile.builtins:
                continue
            added = name in names
            found.append({
                "name": name, **preset, "added": added, "problem": presets.unavailable(name),
                "bridge": presets.bridge_status(self.profile.config_file) if name == "whatsapp" and added else None,
            })
        return found

    async def set_up_preset(self, request):
        """``{"name", "values"}`` gives the entry to add. For WhatsApp, ``{"start": true, "silent"}``
        or ``{"stop": true}`` runs or stops the bridge."""
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        name, values = data.get("name"), data.get("values") or {}
        if name not in presets.PRESETS or name in self.profile.builtins or not isinstance(values, dict):
            return _error("There is no such built-in server.", 404)
        try:
            if data.get("stop") and name == "whatsapp":
                # Stopping gives nothing away, so it needs no confirmation.
                await asyncio.to_thread(presets.stop_bridge, self.profile.config_file)
                return JSONResponse(self.state())
            if not data.get("start"):
                return JSONResponse({"config": presets.server_config(name, values, self.profile.config_file)})
            if name != "whatsapp":
                return _error("Only WhatsApp has a bridge.")
            question = (
                "Start the WhatsApp bridge?\n\nIt connects to your WhatsApp account once you have "
                "scanned its code, and keeps running until you stop it. Messages are stored in\n"
                f"{presets.bridge_folder(self.profile.config_file)}"
            )
            if not await self.ask(question):
                return _error("Not confirmed, so nothing changed.", 403)
            await asyncio.to_thread(presets.start_bridge, self.profile.config_file, bool(data.get("silent", True)))
        except (ValueError, OSError) as exc:
            return _error(str(exc))
        return JSONResponse(self.state())

    def keys(self) -> list[dict[str, Any]]:
        """Added servers that hold a key or token the user may need to change."""
        added = self._existing()
        found = []
        for name in added:
            entry = gallery.BY_ID.get(name)
            fields = entry["fields"] if entry and "scope" not in entry else presets.PRESETS.get(name, {}).get("fields", [])
            if name in self.profile.builtins or not fields:
                continue
            title = entry["title"] if entry else presets.PRESETS[name]["title"]
            found.append({"server": name, "title": title, "fields": [{"id": f["id"], "label": f["label"]} for f in fields]})
        return found

    async def build_gallery_entry(self, request):
        """``{"id", "values"}`` gives the settings to add. Nothing is started or saved."""
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        try:
            config = gallery.entry_config(data.get("id"), data.get("values") or {})
        except ValueError as exc:
            return _error(str(exc))
        if problem := gallery.missing_program(gallery.BY_ID[data["id"]]):
            return _error(problem)
        name = gallery.server_name(data["id"], data.get("values") or {}, set(self.names()))
        return JSONResponse({"name": name, "config": config})

    def _existing(self) -> dict[str, dict[str, Any]]:
        try:
            specs = self.store.load()[0]
        except SpecError:
            return {}
        return {name: {"url": spec.url, "command": spec.command, "args": list(spec.args)} for name, spec in specs.items()}

    async def list_importable(self, request):
        """Servers already set up in the user's harnesses. Their settings are not included."""
        found = await asyncio.to_thread(importing.candidates, self.connector, self._existing())
        return JSONResponse({"servers": found})

    async def take_import(self, request):
        """``{"id"}`` gives the settings of one server found by the list above."""
        data = await _body(request)
        if data is None or not isinstance(data.get("id"), str):
            return _error("Send JSON with an id.", 415)
        item = await asyncio.to_thread(importing.one, self.connector, data["id"])
        if item is None:
            return _error("That server is no longer in its settings file.", 404)
        if item["name"] in self.profile.reserved:
            item["name"] = f"{item['name'][:20]}-2"  # a built-in has that name
        return JSONResponse(item)

    async def get_state(self, request):
        return JSONResponse(self.state())

    async def set_switch(self, request):
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        name, on = data.get("server"), data.get("on")
        names = self.names()
        if name not in names or not isinstance(on, bool):
            return _error("Send a known server and on.")
        try:
            self.switches.set(name, on, names)
        except OSError as exc:
            return _error(f"Could not save the switch: {exc}", 500)
        return JSONResponse(self.state())

    async def set_permissions(self, request):
        """``{"tools": [{"server", "tool"}], "level": "default|allow|ask|block"}``"""
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        level, chosen = data.get("level"), data.get("tools")
        if level not in (*LEVELS, "default") or not isinstance(chosen, list) or not chosen:
            return _error("Send tools and a level of default, allow, ask or block.")
        level = None if level == "default" else level

        def freedom(server: str, tool: str, choice: str | None) -> int:
            if choice is None:
                return 2 if self.reads(server, tool) else 1
            return {"block": 0, "ask": 1, "allow": 2}[choice]

        changes, looser = [], []
        for item in chosen:
            server, tool = (item.get("server"), item.get("tool")) if isinstance(item, dict) else (None, None)
            if not isinstance(server, str) or not isinstance(tool, str) or tool not in self.tools.get(server, {}):
                return _error(f"Unknown tool: {server} {tool}", 404)
            name = f"{server}__{tool}"
            current = self.permissions.get(name)
            if level == current:
                continue
            changes.append(name)
            if level == "allow" or freedom(server, tool, level) > freedom(server, tool, current):
                looser.append(name)
        if looser:
            gives = {"allow": "run without asking", "ask": "run after you approve each call"}.get(
                level, "follow the default again")
            listed = "\n".join(looser[:15]) + (f"\nand {len(looser) - 15} more" if len(looser) > 15 else "")
            if not await self.ask(f"Give harnesses more freedom with {len(looser)} tool(s)?\n\n{listed}\n\nThey will {gives}."):
                return _error("Not confirmed, so nothing changed.", 403)
        try:
            for name in changes:
                self.permissions.set(name, level)
        except OSError as exc:
            return _error(f"Could not save the permission: {exc}", 500)
        return JSONResponse(self.state())

    # -- usage ---------------------------------------------------------------

    async def get_usage(self, request):
        log = self.profile.log
        calls = await asyncio.to_thread(log.calls, 500) if log else []
        quotas = await asyncio.to_thread(log.quotas) if hasattr(log, "quotas") else []
        return JSONResponse({"calls": calls, "quotas": quotas})

    async def set_quota(self, request):
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        if not hasattr(self.profile.log, "set_quota"):
            return _error("This setup doesn't track quotas.", 404)
        provider, limit, start, used = (data.get(key) for key in ("provider", "limit", "period_start", "used"))
        known = [quota["provider"] for quota in self.profile.log.quotas()]
        if provider not in known or not all(isinstance(n, int) and n >= 0 for n in (limit, used)):
            return _error("Send a known provider, and limit and used as whole numbers.")
        await asyncio.to_thread(self.profile.log.set_quota, provider, limit, str(start or "") or None, used)
        return await self.get_usage(request)

    # -- harnesses -----------------------------------------------------------

    async def get_connections(self, request):
        ask = request.query_params.get("ask") == "1"
        rows = await asyncio.to_thread(self.connector.status)
        return JSONResponse({"harnesses": rows, "snippet": self.connector.snippet(ask)})

    async def change_connection(self, request):
        data = await _body(request)
        if data is None:
            return _error("Send JSON.", 415)
        harness, action, ask = data.get("harness"), data.get("action"), bool(data.get("ask"))
        if action not in ("connect", "disconnect") or not isinstance(harness, str):
            return _error("Send a harness, and connect or disconnect.")
        try:
            question = self.connector.describe(harness, action, ask)
            if not await self.ask(question):
                return _error("Not confirmed, so nothing changed.", 403)
            if action == "connect":
                await asyncio.to_thread(self.connector.connect, harness, ask)
            else:
                await asyncio.to_thread(self.connector.disconnect, harness)
        except (ConnectError, OSError, subprocess.SubprocessError) as exc:
            return _error(str(exc))
        return await self.get_connections(request)


def _file(name: str):
    async def serve(request):
        return FileResponse(STATIC / name, headers=_HEADERS)

    return serve


async def _no_icon(request):
    return Response(status_code=204)


def create_app(dashboard: Dashboard) -> Starlette:
    @asynccontextmanager
    async def lifespan(app_):
        dashboard.start()
        yield
        await dashboard.close()

    routes = [
        Route("/", _file("index.html")),
        Route("/app.js", _file("app.js")),
        Route("/style.css", _file("style.css")),
        Route("/theme.js", _file("theme.js")),
        Route("/favicon.ico", _no_icon),
        Route("/api/state", dashboard.get_state, methods=["GET"]),
        Route("/api/switch", dashboard.set_switch, methods=["POST"]),
        Route("/api/permissions", dashboard.set_permissions, methods=["POST"]),
        Route("/api/preset", dashboard.set_up_preset, methods=["POST"]),
        Route("/api/gallery", dashboard.build_gallery_entry, methods=["POST"]),
        Route("/api/import", dashboard.list_importable, methods=["GET"]),
        Route("/api/import", dashboard.take_import, methods=["POST"]),
        Route("/api/usage", dashboard.get_usage, methods=["GET"]),
        Route("/api/quota", dashboard.set_quota, methods=["POST"]),
        Route("/api/connect", dashboard.get_connections, methods=["GET"]),
        Route("/api/connect", dashboard.change_connection, methods=["POST"]),
        *dashboard.admin.routes(),
    ]
    return Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(LocalOnlyMiddleware)])


def run(profile: Profile, port: int) -> None:
    import uvicorn

    # Checked first: otherwise every server is started before the port turns out to be taken.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} is in use. Choose another with --port.") from None
    print(f"JarvisMCP dashboard: http://127.0.0.1:{port}  (Ctrl+C stops it)")
    print(f"Servers file: {profile.config_file}")
    uvicorn.run(create_app(Dashboard(profile)), host="127.0.0.1", port=port, log_level="warning")
