"""Adding, syncing and removing MCP servers while Jarvis runs.

The servers are real stdio processes. Only the embedder and the user's answer to the
confirmation window are faked.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import StdioServerParameters

from jarvismcp.hub import ConfigStore, McpHub, SpecError, parse_spec

ROOT = Path(__file__).resolve().parent.parent

SERVER = r'''
import json, os, sys
import anyio
from mcp import types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server

catalog = sys.argv[1]
if os.environ.get("HANG"):
    anyio.run(anyio.sleep_forever)
if os.environ.get("FAIL"):
    sys.exit("bad key " + os.environ["FAIL"])
server = Server("fake")

async def list_tools(request):
    names = json.load(open(catalog))
    start = int((request.params.cursor if request and request.params else None) or 0)
    tools = [types.Tool(name=n, description=f"Handles {n}", inputSchema={"type": "object", "properties": {}})
             for n in names[start:start + 2]]
    more = str(start + 2) if start + 2 < len(names) else None
    return types.ServerResult(types.ListToolsResult(tools=tools, nextCursor=more))

server.request_handlers[types.ListToolsRequest] = list_tools

@server.call_tool(validate_input=False)
async def call_tool(name, arguments):
    if name == "die":
        os._exit(3)
    if name == "env":
        return [types.TextContent(type="text", text=",".join(os.environ))]
    if name == "announce":
        await server.request_context.session.send_tool_list_changed()
    return [types.TextContent(type="text", text=f"ran {name}")]

async def main():
    async with stdio_server() as (read, write):
        options = server.create_initialization_options(NotificationOptions(tools_changed=True))
        await server.run(read, write, options)

anyio.run(main)
'''


class FakeHost:
    def __init__(self) -> None:
        self.answer = True
        self.asked: list[str] = []
        self.sessions: dict = {}
        self.tools: dict = {}
        self.down: dict = {}

    def prepare(self, spec):
        env = {**os.environ, **(spec.env or {})}
        return StdioServerParameters(command=spec.command, args=list(spec.args), env=env), {}

    async def confirm(self, action, spec):
        self.asked.append(action)
        return self.answer

    def exclusive(self):
        return nullcontext()

    async def publish(self, spec, session, tools):
        self.sessions[spec.name] = session
        self.tools[spec.name] = [name for name, _ in tools]
        self.down.pop(spec.name, None)
        return {"tools": len(tools)}

    async def unavailable(self, spec, error):
        self.sessions.pop(spec.name, None)
        self.down[spec.name] = error

    async def retract(self, name):
        self.sessions.pop(name, None)
        self.tools.pop(name, None)


@pytest.fixture
def fake_server(tmp_path):
    script, catalog = tmp_path / "server.py", tmp_path / "catalog.json"
    script.write_text(SERVER, encoding="utf-8")

    def set_tools(*names):
        catalog.write_text(json.dumps(names), encoding="utf-8")

    def config(**fields):
        return {"command": sys.executable, "args": [str(script), str(catalog)],
                "description": "Widget warehouse stock", **fields}

    set_tools("list_widgets", "count_widgets", "pack_widget", "die", "announce")
    return SimpleNamespace(set_tools=set_tools, config=config, file=tmp_path / "servers.json")


def make_hub(fake_server, host, timeout=20.0):
    return McpHub(host, ConfigStore(fake_server.file), connect_timeout=timeout)


def write_config(fake_server, **servers):
    fake_server.file.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


# -- jarvismcp.hub ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_add_reads_every_page_and_is_usable_at_once(fake_server):
    fake_server.set_tools("a", "b", "c", "dotted.name", "e")
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        assert hub.report["widgets"]["status"] == "ready"
        names = host.tools["widgets"]
        assert len(names) == 5 and "dotted.name" not in names  # model APIs reject the dot
        result = await host.sessions["widgets"].call_tool("dotted.name", {})
        assert result.content[0].text == "ran dotted.name"
        assert "widgets" in hub.store
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_failed_or_declined_add_leaves_nothing(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host, timeout=3.0)
    await hub.start()
    try:
        host.answer = False
        await hub.add("declined", fake_server.config())
        assert hub.report["declined"]["status"] == "cancelled"

        host.answer = True
        await hub.add("typo", fake_server.config(command="no-such-program-here"))
        assert hub.report["typo"]["status"] == "failed"

        await hub.add("hung", fake_server.config(env={"HANG": "1"}))
        assert "No answer within 3 seconds" in hub.report["hung"]["error"]

        await hub.add("secret", fake_server.config(env={"FAIL": "hunter2-value"}))
        assert "bad key [hidden]" in hub.report["secret"]["error"]

        assert hub.servers() == [] and not fake_server.file.exists()
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_hand_edits_never_run_without_confirmation(fake_server):
    write_config(fake_server, widgets=fake_server.config())
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        assert not host.sessions and not host.asked
        assert hub.servers()[0]["status"] == "needs_confirmation"
        with pytest.raises(SpecError):
            hub.check_restartable("widgets")

        host.answer = False
        await hub.sync()
        assert not host.sessions

        host.answer = True
        await hub.sync()
        assert "widgets" in host.sessions
        original = host.sessions["widgets"]

        write_config(fake_server, widgets=fake_server.config(description="Something else"))
        host.answer = False
        await hub.sync()
        assert host.sessions["widgets"] is original
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_confirmed_servers_start_again_without_asking(fake_server):
    hub = make_hub(fake_server, FakeHost())
    await hub.start()
    await hub.add("widgets", fake_server.config())
    await hub.close()

    host = FakeHost()
    hub = make_hub(fake_server, host)
    try:
        assert await hub.start() == (["widgets"], [])
        assert host.asked == []
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_sync_follows_the_server_and_the_file(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        fake_server.set_tools("list_widgets", "new_tool")
        await hub.sync()
        assert host.tools["widgets"] == ["list_widgets", "new_tool"]

        good = fake_server.file.read_text(encoding="utf-8")
        fake_server.file.write_text("{broken", encoding="utf-8")
        await hub.sync()
        assert "widgets" in host.sessions and hub.config_error  # a typo is not "remove everything"

        fake_server.file.write_text(good, encoding="utf-8")
        write_config(fake_server)
        await hub.sync()
        assert "widgets" not in host.sessions and hub.servers() == []
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_failed_replacement_keeps_the_working_process(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        original = host.sessions["widgets"]
        write_config(fake_server, widgets=fake_server.config(env={"FAIL": "nope-nope"}))
        await hub.sync()
        assert hub.report["widgets"]["status"] == "failed"
        assert host.sessions["widgets"] is original
        assert (await original.call_tool("list_widgets", {})).content[0].text == "ran list_widgets"
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_sync_revives_a_crashed_server(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host)
    hub.list_timeout = 3.0
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        dead = host.sessions["widgets"]
        with pytest.raises(Exception):
            await asyncio.wait_for(dead.call_tool("die", {}), 3)
        await hub.sync()
        assert hub.report["widgets"]["status"] == "ready"
        assert host.sessions["widgets"] is not dead
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_server_announcing_new_tools_is_refreshed(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        fake_server.set_tools("announce", "appeared")
        await host.sessions["widgets"].call_tool("announce", {})
        for _ in range(100):
            if "appeared" in host.tools["widgets"]:
                break
            await asyncio.sleep(0.1)
        assert host.tools["widgets"] == ["announce", "appeared"]
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_restart_and_remove(fake_server):
    host = FakeHost()
    hub = make_hub(fake_server, host)
    await hub.start()
    try:
        await hub.add("widgets", fake_server.config())
        first = host.sessions["widgets"]
        await hub.restart("widgets")
        assert host.sessions["widgets"] is not first

        await hub.remove("widgets")
        assert "widgets" not in host.sessions and "widgets" not in hub.store
    finally:
        await hub.close()


@pytest.mark.parametrize("change", [
    {"env": {"NODE_OPTIONS": "--require evil"}},
    {"env": {"Path": "C:/evil"}},
    {"command": "../relative/program"},
    {"args": ["a\nb"]},
    {"url": "https://example.com/mcp"},  # both a url and a command
    {"description": "x" * 301},
    {"coding_agents": "yes"},
])
def test_unsafe_or_unusable_definitions_are_rejected(change):
    with pytest.raises(SpecError):
        parse_spec("widgets", {"command": "npx", "description": "Widgets", **change})


def test_confirmation_shows_the_command_and_hides_secrets():
    spec = parse_spec("widgets", {"command": "npx", "args": ["-y", "pkg"], "description": "Widgets",
                                  "env": {"API_KEY": "sekret-value", "REGION": "eu"}})
    text = spec.confirmation_text()
    assert '"pkg"' in text and '"eu"' in text and "sekret-value" not in text


def test_hub_does_not_depend_on_jarvis():
    """Modularity: the package must stay liftable into another harness."""
    code = ("import sys, jarvismcp.hub; "
            "print([m for m in sys.modules if m.split('.')[0] in ('app', 'config', 'litellm', 'qdrant_client')])")
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                            capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


# -- inside Jarvis ----------------------------------------------------------

def _vector(text):
    return [1.0, float("widget" in text.lower()), float(len(text) % 7), 0.5]


@pytest.fixture
def jarvis(fake_server, monkeypatch):
    from jarvismcp import native_confirm
    from app.agents import ollama_agent
    from app.tools import ToolRegistry

    registry = ToolRegistry(embedder=_vector)
    monkeypatch.setattr(ollama_agent, "tool_registry", registry)
    monkeypatch.setattr(ollama_agent, "MCP_SERVERS", {})
    monkeypatch.setattr(native_confirm, "ask", lambda text: True)
    return SimpleNamespace(agent=ollama_agent.JarvisAgent(), registry=registry)


@pytest.mark.asyncio
async def test_added_server_reaches_router_search_and_execution(fake_server, jarvis):
    from app.agents.multi_agent import Router, validate_decision

    agent, registry = jarvis.agent, jarvis.registry
    await agent.connect_servers()
    try:
        await agent.hub.add("widgets", fake_server.config())
        assert agent.hub.report["widgets"]["indexed"] == 5

        capabilities = agent.hub_host.capabilities()
        assert "- widgets: Widget warehouse stock." in Router(capabilities=capabilities)._build_system_prompt()
        decision = validate_decision({"action": "delegate", "capabilities": ["widgets"]}, capabilities=capabilities)
        assert decision["capabilities"] == ["widgets"]
        assert len(agent.resolve_capability_tools(["widgets"])[1]) == 5
        found = registry.search_tools_by_group("count widgets", [["widgets"]], enabled_only=True, available_only=True)
        assert "widgets__count_widgets" in str(found)
        assert "ran count_widgets" in str(await agent.execute_tool("widgets__count_widgets", {}))

        await agent.hub.remove("widgets")
        assert "widgets" not in agent.hub_host.capabilities()
        assert not registry.get_tools() and not agent.tool_map
    finally:
        await agent.shutdown()


@pytest.mark.asyncio
async def test_added_server_gets_none_of_jarvis_secrets(fake_server, jarvis, monkeypatch):
    monkeypatch.setenv("UBER_CLIENT_SECRET", "not-for-plugins")
    fake_server.set_tools("env")
    await jarvis.agent.connect_servers()
    try:
        await jarvis.agent.hub.add("widgets", fake_server.config(env={"OWN_KEY": "its-own"}))
        names = str(await jarvis.agent.execute_tool("widgets__env", {}))
        assert "OWN_KEY" in names and "UBER_CLIENT_SECRET" not in names
    finally:
        await jarvis.agent.shutdown()


@pytest.mark.asyncio
async def test_switched_off_server_stays_off_through_sync(fake_server, jarvis):
    await jarvis.agent.connect_servers()
    try:
        await jarvis.agent.hub.add("widgets", fake_server.config())
        jarvis.agent.set_mcp_enabled("widgets", False)
        fake_server.set_tools("list_widgets", "brand_new")
        await jarvis.agent.hub.sync()
        await jarvis.agent.hub.restart("widgets")
        assert [meta.enabled for meta in jarvis.registry.get_tools()] == [False, False]
        assert "widgets" not in jarvis.agent.enabled_mcps
    finally:
        await jarvis.agent.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
async def test_coding_agents_see_a_new_server_only_when_shared(fake_server, jarvis, shared):
    from jarvismcp.access.execution import ToolExecutionGateway
    from jarvismcp.access.gateway import GatewaySearchRequest, JarvisToolGateway

    agent, registry = jarvis.agent, jarvis.registry
    await agent.connect_servers()
    try:
        await agent.hub.add("widgets", fake_server.config(coding_agents=shared))
        gateway = JarvisToolGateway(registry, ToolExecutionGateway(registry, agent.sessions, agent.tool_map))
        assert bool(gateway.search(GatewaySearchRequest(query="count widgets")).tools) is shared
        result = await gateway.execute("widgets__count_widgets", {})
        assert result.status == ("success" if shared else "forbidden")
    finally:
        await agent.shutdown()


def test_registry_embeds_only_what_changed():
    from app.tools import ToolRegistry

    embedded: list[str] = []
    registry = ToolRegistry(embedder=lambda text: embedded.append(text) or _vector(text))

    def tool(name, description="Widget things"):
        return name, SimpleNamespace(name=name, description=description, inputSchema={"type": "object"})

    registry.replace_server("widgets", [tool("a"), tool("b"), tool("c")])
    embedded.clear()
    result = registry.replace_server("widgets", [tool("a"), tool("b", "Now different"), tool("d")])
    assert (result["added"], result["changed"], result["removed"], result["indexed"]) == (1, 1, 1, 3)
    assert len(embedded) == 2


def test_chat_without_approval_card_would_refuse(jarvis):
    jarvis.agent.tool_approval_mode = "manual"
    assert jarvis.agent._needs_approval("widgets__count_widgets", {})
    jarvis.agent.tool_approval_mode = "auto"
    assert not jarvis.agent._needs_approval("widgets__count_widgets", {})


@pytest.mark.asyncio
async def test_admin_api_validates_and_runs_one_job_at_a_time():
    import httpx
    from starlette.applications import Starlette

    from app.mcp_admin import McpAdmin

    release = asyncio.Event()

    class Hub:
        report: dict = {}
        config_error = None

        async def sync(self):
            await release.wait()

        def validate_new(self, name, config):
            raise SpecError("bad definition")

        def servers(self):
            return []

    admin = McpAdmin(lambda: SimpleNamespace(hub=Hub()), asyncio.Lock())
    transport = httpx.ASGITransport(app=Starlette(routes=admin.routes()))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.post("/api/mcp/sync", content="{}")).status_code == 415
        assert (await client.post("/api/mcp/add", json={"name": "x", "config": {}})).status_code == 400
        assert (await client.post("/api/mcp/sync", json={})).status_code == 202
        assert (await client.post("/api/mcp/sync", json={})).status_code == 409
        release.set()
        await asyncio.sleep(0.05)
        assert (await client.get("/api/mcp")).json()["job"]["running"] is False
