"""HTTP API for adding, syncing, restarting and removing MCP servers.

A change can take minutes (a confirmation, a first npx download, a chat in progress),
so each POST starts a job and the page follows it with GET /api/mcp.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Callable

from starlette.responses import JSONResponse
from starlette.routing import Route

from jarvismcp.hub import SpecError, read_paste


class McpAdmin:
    def __init__(self, get_agent: Callable[[], Any], request_lock: asyncio.Lock, *, share_all: bool = False) -> None:
        self._share_all = share_all  # on the dashboard, adding is for the harnesses
        self._get_agent = get_agent
        self._request_lock = request_lock
        self._task: asyncio.Task | None = None
        self._job: dict[str, Any] | None = None
        self._job_number = 0
        self.publishing = False  # a chat that arrives now waits instead of being refused

    @asynccontextmanager
    async def exclusive(self):
        async with self._request_lock:
            self.publishing = True
            try:
                yield
            finally:
                self.publishing = False

    @property
    def _running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def stop(self) -> None:
        if self._running:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=10)

    def routes(self) -> list[Route]:
        return [
            Route("/api/mcp", self.status, methods=["GET"]),
            Route("/api/mcp-paste", self.paste, methods=["POST"]),
            Route("/api/mcp/{action}", self.start_job, methods=["POST"]),
        ]

    async def status(self, request):
        hub = getattr(self._get_agent(), "hub", None)
        if hub is None:
            return JSONResponse({"servers": [], "job": None, "config_error": None})
        job = None
        if self._job:
            report = list(hub.report.values()) if self._running else self._job.get("report", [])
            job = {**self._job, "running": self._running, "report": report}
        return JSONResponse({"servers": hub.servers(), "job": job, "config_error": hub.config_error})

    async def paste(self, request):
        """What was pasted, understood. Starts and saves nothing."""
        hub = getattr(self._get_agent(), "hub", None)
        if hub is None:
            return JSONResponse({"error": "Jarvis is still starting."}, status_code=503)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"error": "Send JSON."}, status_code=415)
        try:
            data = await request.json()
            servers = read_paste(data.get("text") if isinstance(data, dict) else None)
        except SpecError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except ValueError:
            return JSONResponse({"error": "That couldn't be read."}, status_code=400)
        for server in servers:
            if server["name"] in hub.store.reserved:
                server["name"] = f"{server['name'][:20]}-2"  # a built-in has that name
        return JSONResponse({"servers": servers}, headers={"Cache-Control": "no-store"})

    async def start_job(self, request):
        hub = getattr(self._get_agent(), "hub", None)
        if hub is None:
            return JSONResponse({"error": "Jarvis is still starting."}, status_code=503)
        # Browsers can't send JSON to another origin without asking first.
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"error": "Send JSON."}, status_code=415)
        try:
            data = await request.json()
        except ValueError:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        if not isinstance(data, dict):
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        if self._running:
            return JSONResponse({"error": "Another MCP change is still running."}, status_code=409)

        action, name = request.path_params["action"], data.get("name")
        if action != "sync" and not isinstance(name, str):
            return JSONResponse({"error": "name must be text"}, status_code=400)
        try:
            if action == "sync":
                work = hub.sync
            elif action == "add":
                config = data.get("config")
                if self._share_all and isinstance(config, dict):
                    config = {**config, "coding_agents": True}
                hub.validate_new(name, config)
                work = lambda: hub.add(name, config)
            elif action == "update":
                config = data.get("config")
                if self._share_all and isinstance(config, dict):
                    config = {**config, "coding_agents": True}
                hub.validate_update(name, config)
                work = lambda: hub.update(name, config)
            elif action == "remove":
                hub.check_removable(name)
                work = lambda: hub.remove(name)
            elif action == "restart":
                hub.check_restartable(name)
                work = lambda: hub.restart(name)
            else:
                return JSONResponse({"error": "Unknown action"}, status_code=404)
        except SpecError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        self._job_number += 1
        self._job = {"id": self._job_number, "action": action}
        hub.report = {}
        self._task = asyncio.create_task(self._run(hub, work, self._job))
        return JSONResponse({"id": self._job_number}, status_code=202)

    @staticmethod
    async def _run(hub, work, job: dict) -> None:
        try:
            await work()
            _tell_running_sessions(hub, job["action"])
        except Exception as exc:
            job["error"] = str(exc) or type(exc).__name__
        finally:
            job["report"] = list(hub.report.values())


def _tell_running_sessions(hub, action: str) -> None:
    """Harness sessions have their own processes. They restart what was synced or restarted here."""
    if action not in ("sync", "restart") or not hasattr(hub, "store"):
        return
    ready = [name for name, step in hub.report.items() if step.get("status") == "ready"]
    if action == "sync":
        # Built-ins are packages, so only a restart by name replaces one.
        builtins = {server["id"] for server in hub.servers() if server["builtin"]}
        ready = [name for name in ready if name not in builtins]
    hub.store.request_restart(ready)
