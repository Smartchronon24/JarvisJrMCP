"""The website without the chat, for managing what harnesses get through JarvisMCP.

``python main.py --dashboard`` runs it as a process of its own. It changes the same files
the launcher watches, so open harness sessions follow within seconds. It doesn't keep
MCP servers running: each is started only long enough to read its tools. No agent, no
model and no API key are involved.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any, Mapping

from mcp import StdioServerParameters
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from app import usage_api, whatsapp_bridge
from app.local_only import LocalOnlyMiddleware
from app.mcp_adapter import JarvisHubHost
from app.mcp_admin import McpAdmin
from jarvismcp.access.switches import Switches
from jarvismcp.hub import ConfigStore, McpHub, ServerSpec, SpecError
from jarvismcp.hub.launch import user_server_params

logger = logging.getLogger("jarvis.dashboard")

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend" / "src"
POLL_SECONDS = 1.0


class _Host:
    """What the hub needs here: start a server to read its tools, and remember their names."""

    def __init__(self, dashboard: "Dashboard") -> None:
        self.dashboard = dashboard
        self._jarvis = JarvisHubHost(None, None)  # for its Windows confirmation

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
        return await self._jarvis.confirm(action, spec)

    async def publish(self, spec: ServerSpec, session: Any, tools: list[tuple[str, Any]]) -> dict[str, Any]:
        names = [name for name, _ in tools]
        before = set(self.dashboard.tools.get(spec.name, ()))
        self.dashboard.tools[spec.name] = names
        return {"tools": len(names), "added": len(set(names) - before), "removed": len(before - set(names))}

    async def unavailable(self, spec: ServerSpec, error: str) -> None:
        self.dashboard.tools.pop(spec.name, None)

    async def retract(self, name: str) -> None:
        self.dashboard.tools.pop(name, None)
        switches = self.dashboard.switches
        if not switches.is_on(name) and not switches.error:
            switches.set(name, True, self.dashboard.names())  # adding it again should not start switched off


class Dashboard:
    def __init__(
        self,
        servers_file: Path,
        switches_file: Path,
        builtins: Mapping[str, Mapping[str, Any]],
        reserved: frozenset[str],
    ) -> None:
        self.builtins = builtins
        self.tools: dict[str, list[str]] = {}
        self.switches = Switches(switches_file)
        self.store = ConfigStore(servers_file, reserved=reserved)
        self.store.declare_reserved(reserved)
        self.hub = McpHub(_Host(self), self.store, builtins, enabled=self.switches.is_on, keep_running=False)
        self.admin = McpAdmin(lambda: self, asyncio.Lock(), share_all=True)
        self._task: asyncio.Task | None = None
        self._bridge: asyncio.Task | None = None

    # -- lifetime ------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._supervise())

    async def close(self) -> None:
        await self.admin.stop()
        for task in (self._task, self._bridge):
            if task is not None:
                task.cancel()
                await asyncio.wait({task}, timeout=10)
        await self.hub.close()

    async def _supervise(self) -> None:
        # In the background, so the page opens before every server has been checked.
        try:
            await self.hub.start()
        except Exception:
            logger.exception("Could not check the MCP servers.")
        while True:
            try:
                await self.hub.apply_switches()
                self._start_bridge()
            except Exception:
                logger.exception("Could not apply the switches.")
            await asyncio.sleep(POLL_SECONDS)

    def _start_bridge(self) -> None:
        # Harness sessions need it too, and something has to run it. Once per dashboard run.
        if self._bridge is None and "whatsapp" in self.builtins and self.switches.is_on("whatsapp"):
            self._bridge = asyncio.create_task(asyncio.to_thread(whatsapp_bridge.start))

    # -- state ---------------------------------------------------------------

    def names(self) -> list[str]:
        try:
            added = list(self.store.load()[0])
        except SpecError:
            added = []
        return list(dict.fromkeys([*self.builtins, *added, *(server["id"] for server in self.hub.servers())]))

    def policy(self) -> dict[str, bool]:
        names = self.names()
        off = self.switches.disabled(names)
        return {name: name not in off for name in names}

    # -- HTTP ----------------------------------------------------------------

    async def status(self, request):
        servers = self.hub.servers()
        ready = [server["id"] for server in servers if server["status"] == "ready"]
        self.switches.disabled(())  # reads the file, for the error below
        path = self.switches.path
        return JSONResponse({
            "connected_servers": ready,
            "mcp_servers": [{"id": name, "connected": True, "tools": self.tools.get(name, [])} for name in ready],
            "failed_servers": {server["id"]: server["error"] for server in servers if server["status"] == "failed"},
            "whatsapp_bridge": whatsapp_bridge.status() if self.switches.is_on("whatsapp") else None,
            "switches": {"file": str(path), "exists": path.exists(), "error": self.switches.error},
        })

    async def get_switches(self, request):
        return JSONResponse(self.policy())

    async def set_switch(self, request):
        # Browsers can't send JSON to another origin without asking first.
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"error": "Send JSON."}, status_code=415)
        try:
            data = await request.json()
            name, enabled = data["server_name"], data["enabled"]
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"error": "Send server_name and enabled."}, status_code=400)
        if not isinstance(enabled, bool):
            return JSONResponse({"error": "enabled must be a boolean"}, status_code=400)
        names = self.names()
        if name not in names:
            return JSONResponse({"error": f"Unknown server: {name}"}, status_code=404)
        try:
            self.switches.set(name, enabled, names)
        except OSError as exc:
            return JSONResponse({"error": f"Could not save the switch: {exc}"}, status_code=500)
        return JSONResponse(self.policy())


async def _page(request):
    """The same page, marked as the dashboard before any script runs."""
    html = (FRONTEND / "html" / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', '<html lang="en" data-mode="dashboard">', 1)
    html = html.replace("</head>", '    <link rel="stylesheet" href="../css/dashboard.css">\n</head>', 1)
    for script in ("chat.js", "activity.js", "workspace.js"):
        html = "\n".join(line for line in html.split("\n") if f'<script src="../js/{script}' not in line)
    html = html.replace("</body>", '    <script src="../js/dashboard.js"></script>\n</body>', 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


async def _to_page(request):
    return RedirectResponse(url="/html/index.html")


def create_app(dashboard: Dashboard) -> Starlette:
    @asynccontextmanager
    async def lifespan(app_):
        dashboard.start()
        yield
        await dashboard.close()

    routes = [
        *[Route(path, _to_page) for path in ("/", "/index.html", "/html", "/html/")],
        Route("/html/index.html", _page),
        Route("/api/status", dashboard.status, methods=["GET"]),
        Route("/api/settings/mcp", dashboard.get_switches, methods=["GET"]),
        Route("/api/settings/mcp", dashboard.set_switch, methods=["POST"]),
        *dashboard.admin.routes(),
        *usage_api.routes(),
        Mount("/", app=StaticFiles(directory=str(FRONTEND))),
    ]
    return Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(LocalOnlyMiddleware)])


def run(port: int) -> None:
    import socket

    import uvicorn

    from app import harness_profile

    # Checked first: otherwise every server is started before the port turns out to be taken.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise SystemExit(f"Port {port} is in use. Choose another with --port.") from None

    switches_file = harness_profile.switches_file()
    dashboard = Dashboard(
        harness_profile.servers_file(), switches_file, harness_profile.builtins(), harness_profile.reserved()
    )
    print(f"JarvisMCP dashboard: http://127.0.0.1:{port}  (Ctrl+C stops it)")
    print(f"Harness switches: {switches_file}")
    try:
        uvicorn.run(create_app(dashboard), host="127.0.0.1", port=port, log_level="warning")
    finally:
        whatsapp_bridge.stop()
