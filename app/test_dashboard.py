"""The website without the chat, managing servers for harnesses. Real processes, no model."""

import json
import sys
import time

import pytest
from starlette.testclient import TestClient

from app import dashboard as dashboard_module
from app.mcp_adapter import JarvisHubHost
from jarvismcp.hub import ConfigStore

SERVER = '''
from mcp.server.fastmcp import FastMCP
server = FastMCP("fake", log_level="WARNING")

@server.tool()
def list_notes() -> str:
    "List the notes"
    return "none"

server.run()
'''


@pytest.fixture
def site(tmp_path, monkeypatch):
    async def yes(self, action, spec):
        return True

    monkeypatch.setattr(JarvisHubHost, "confirm", yes)
    monkeypatch.setattr(dashboard_module.whatsapp_bridge, "start", lambda: pytest.fail("no WhatsApp here"))
    script = tmp_path / "fake.py"
    script.write_text(SERVER, encoding="utf-8")
    command = {"command": sys.executable, "args": [str(script)]}
    board = dashboard_module.Dashboard(
        tmp_path / "servers.json", tmp_path / "switches.json", {"exa": command}, frozenset({"exa"})
    )
    with TestClient(dashboard_module.create_app(board), base_url="http://127.0.0.1:8010") as client:
        client.board, client.command = board, command
        yield client


def until(check, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.2)
    return False


def states(client):
    return {server["id"]: server["status"] for server in client.get("/api/mcp").json()["servers"]}


def job_done(client):
    return until(lambda: not client.get("/api/mcp").json()["job"]["running"])


def test_page_has_no_chat_and_the_api_has_no_agent_model_or_keys(site):
    page = site.get("/html/index.html").text
    assert 'data-mode="dashboard"' in page and "dashboard.js" in page and "chat.js" not in page
    for path in ("/", "/index.html", "/html", "/html/"):
        assert site.get(path, follow_redirects=False).headers["location"] == "/html/index.html"
    for path in ("/api/chat", "/api/settings/llm", "/api/settings/keys", "/api/jarvis/gateway/session", "/api/messages"):
        assert site.post(path, json={}).status_code in (404, 405)
    assert site.get("/api/usage/tools").status_code == 200


def test_servers_are_read_then_stopped(site):
    assert until(lambda: states(site).get("exa") == "ready")
    assert site.board.hub._connections == {}
    assert site.get("/api/status").json()["mcp_servers"] == [{"id": "exa", "connected": True, "tools": ["list_notes"]}]


def test_switching_writes_the_harness_file_and_stops_checking_it(site):
    assert until(lambda: states(site).get("exa") == "ready")
    reply = site.post("/api/settings/mcp", json={"server_name": "exa", "enabled": False})
    assert reply.json() == {"exa": False}
    assert json.loads(site.board.switches.path.read_text(encoding="utf-8")) == {"disabled": ["exa"]}
    assert until(lambda: states(site)["exa"] == "switched_off")
    assert site.post("/api/settings/mcp", json={"server_name": "exa", "enabled": True}).json() == {"exa": True}
    assert until(lambda: states(site)["exa"] == "ready")


def test_a_damaged_file_shows_everything_off_and_one_switch_repairs_it(site):
    site.board.switches.path.write_text("{ broken", encoding="utf-8")
    site.board.switches._last = None  # as after starting on a damaged file
    assert site.get("/api/settings/mcp").json() == {"exa": False}
    assert "can't be read" in site.get("/api/status").json()["switches"]["error"]
    assert site.post("/api/settings/mcp", json={"server_name": "exa", "enabled": True}).json() == {"exa": True}


def test_add_is_shared_sync_tells_sessions_and_remove_forgets(site):
    assert site.post("/api/mcp/add", json={"name": "notes", "config": site.command}).status_code == 202
    assert job_done(site) and states(site)["notes"] == "ready"
    store = ConfigStore(site.board.store.path)
    assert store.load()[0]["notes"].coding_agents and store.is_approved(store.load()[0]["notes"])

    assert site.post("/api/mcp/sync", json={}).status_code == 202
    assert job_done(site) and list(store.restarts()) == ["notes"], "a built-in is restarted only by name"
    assert site.post("/api/mcp/restart", json={"name": "exa"}).status_code == 202
    assert job_done(site) and set(store.restarts()) == {"notes", "exa"}

    site.post("/api/settings/mcp", json={"server_name": "notes", "enabled": False})
    assert site.post("/api/mcp/remove", json={"name": "notes"}).status_code == 202
    assert job_done(site) and "notes" not in states(site) and site.board.switches.is_on("notes")


def test_other_websites_cannot_use_it(site):
    body = {"server_name": "exa", "enabled": False}
    assert site.post("/api/settings/mcp", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert site.get("/api/usage/tools", headers={"host": "evil.example"}).status_code == 403
    assert site.post("/api/settings/mcp", content=json.dumps(body), headers={"content-type": "text/plain"}).status_code == 415
    assert site.post("/api/settings/mcp", json={"server_name": "nope", "enabled": True}).status_code == 404
    assert site.board.switches.is_on("exa")


def test_the_launcher_and_the_dashboard_use_the_same_files(monkeypatch):
    from app import harness_profile

    monkeypatch.delenv("JARVIS_MCP_POLICY", raising=False)
    assert harness_profile.switches_file() == harness_profile.ROOT / "data" / "mcp_policy_harness.json"
    monkeypatch.setenv("JARVIS_MCP_POLICY", "data/other.json")
    assert harness_profile.switches_file() == harness_profile.ROOT / "data" / "other.json"
