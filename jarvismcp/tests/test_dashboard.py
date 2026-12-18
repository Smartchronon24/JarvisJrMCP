"""The dashboard over real server processes. No model, and no real harness settings."""

import asyncio
import json
import sys
import time

import pytest
from starlette.testclient import TestClient

from jarvismcp import native_confirm
from jarvismcp.calllog import CallLog
from jarvismcp.dashboard.app import Dashboard, Profile, create_app
from jarvismcp.dashboard.connect import Connector
from jarvismcp.hub import ConfigStore, parse_spec
from jarvismcp.serve.runtime import Runtime, ServeConfig

SERVER = '''
from mcp.server.fastmcp import FastMCP
server = FastMCP("fake", log_level="WARNING")

@server.tool()
def list_notes() -> str:
    "List the notes"
    return "none"

@server.tool()
def delete_note(name: str) -> str:
    "Delete a note"
    return "gone"

server.run()
'''


@pytest.fixture
def site(tmp_path, monkeypatch):
    asked, answer = [], [True]

    def ask(text, *args):
        asked.append(text)
        return answer[0]

    monkeypatch.setattr(native_confirm, "ask", ask)
    script = tmp_path / "fake.py"
    script.write_text(SERVER, encoding="utf-8")
    command = {"command": sys.executable, "args": [str(script)]}
    profile = Profile.standalone(tmp_path / "servers.json")
    profile.builtins, profile.reserved = {"exa": command}, frozenset({"exa"})
    connector = Connector(
        profile.serve_command, home=tmp_path / "home", appdata=tmp_path / "appdata", which=lambda program: program,
    )
    board = Dashboard(profile, connector=connector)
    with TestClient(create_app(board), base_url="http://127.0.0.1:8010") as client:
        client.board, client.command, client.asked, client.answer = board, command, asked, answer
        client.home, client.appdata = tmp_path / "home", tmp_path / "appdata"
        yield client


def until(check, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.2)
    return False


def servers(client):
    return {server["id"]: server for server in client.get("/api/state").json()["servers"]}


def ready(client, name="exa"):
    return until(lambda: servers(client).get(name, {}).get("status") == "ready")


def job_done(client):
    return until(lambda: not client.get("/api/mcp").json()["job"]["running"])


def test_page_is_served_and_locked_down(site):
    page = site.get("/")
    assert "JarvisMCP" in page.text and "default-src 'self'" in page.headers["content-security-policy"]
    assert site.get("/app.js").status_code == site.get("/style.css").status_code == 200
    assert site.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    body = {"server": "exa", "on": False}
    assert site.post("/api/switch", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    for path in ("/api/switch", "/api/permissions", "/api/connect", "/api/quota", "/api/mcp/sync"):
        assert site.post(path, content=json.dumps(body), headers={"content-type": "text/plain"}).status_code == 415


def test_tools_are_read_and_nothing_is_left_running(site):
    assert ready(site)
    tools = {tool["name"]: tool for tool in servers(site)["exa"]["tools"]}
    assert tools["list_notes"]["read"] and not tools["delete_note"]["read"]
    assert tools["delete_note"]["description"] == "Delete a note"
    assert site.board.hub._connections == {}


def test_switches(site):
    assert ready(site)
    assert site.post("/api/switch", json={"server": "exa", "on": False}).status_code == 200
    assert json.loads(site.board.switches.path.read_text(encoding="utf-8")) == {"disabled": ["exa"]}
    assert until(lambda: servers(site)["exa"]["status"] == "switched_off")
    site.post("/api/switch", json={"server": "exa", "on": True})
    assert ready(site)
    assert site.post("/api/switch", json={"server": "nope", "on": True}).status_code == 400


def test_permissions_for_several_tools_confirm_only_what_gives_more(site):
    assert ready(site)

    def choose(level, *tools):
        chosen = [{"server": "exa", "tool": tool} for tool in tools]
        return site.post("/api/permissions", json={"tools": chosen, "level": level})

    def levels():
        return {tool["name"]: tool["level"] for tool in servers(site)["exa"]["tools"]}

    both = ("list_notes", "delete_note")
    assert choose("block", *both).status_code == 200 and site.asked == []
    site.answer[0] = False
    assert choose("allow", *both).status_code == 403 and set(levels().values()) == {"block"}
    assert len(site.asked) == 1 and "exa__list_notes" in site.asked[0] and "exa__delete_note" in site.asked[0]
    site.answer[0] = True
    assert choose("allow", *both).status_code == 200 and set(levels().values()) == {"allow"}
    assert choose("ask", *both).status_code == 200 and len(site.asked) == 2
    assert choose("ask", "nothing").status_code == 404
    assert choose("everything", "list_notes").status_code == 400


def test_add_from_a_paste_then_remove(site):
    pasted = json.dumps({"mcpServers": {"notes": site.command}})
    found = site.post("/api/mcp-paste", json={"text": pasted}).json()["servers"]
    assert [server["name"] for server in found] == ["notes"]
    assert site.post("/api/mcp/add", json={"name": "notes", "config": found[0]["config"]}).status_code == 202
    assert job_done(site) and ready(site, "notes") and servers(site)["notes"]["shared"]
    assert any("Add this MCP server" in text for text in site.asked)
    assert site.post("/api/mcp/remove", json={"name": "notes"}).status_code == 202
    assert job_done(site) and "notes" not in servers(site)


def test_a_server_added_elsewhere_shows_up_without_sync(site):
    assert ready(site)
    store = ConfigStore(site.board.store.path)
    config = {**site.command, "coding_agents": True}
    store.save(parse_spec("outside", config))
    assert ready(site, "outside")


def test_connect_and_disconnect(site):
    path = site.home / ".copilot" / "mcp-config.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "keep": 1}), encoding="utf-8")

    def copilot():
        return next(row for row in site.get("/api/connect").json()["harnesses"] if row["id"] == "copilot")

    def change(action, ask=False):
        return site.post("/api/connect", json={"harness": "copilot", "action": action, "ask": ask})

    assert copilot()["state"] == "not_connected"
    site.answer[0] = False
    before = path.read_bytes()
    assert change("connect").status_code == 403 and path.read_bytes() == before
    site.answer[0] = True
    assert change("connect", ask=True).status_code == 200
    saved = json.loads(path.read_text(encoding="utf-8"))
    entry = saved["mcpServers"]["jarvismcp"]
    assert entry["type"] == "local" and entry["tools"] == ["*"] and entry["args"][-2:] == ["--writes", "ask"]
    assert saved["mcpServers"]["other"] == {"command": "x"} and saved["keep"] == 1
    assert path.with_name("mcp-config.json.jarvismcp-backup").read_bytes() == before
    assert copilot()["state"] == "connected" and copilot()["writes"] == "ask"
    assert change("disconnect").status_code == 200
    assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {"other": {"command": "x"}}, "keep": 1}


@pytest.mark.parametrize("harness, section", [("copilot", "mcpServers"), ("opencode", "mcp"), ("vscode", "servers")])
def test_each_file_format_keeps_the_users_keys(tmp_path, harness, section):
    connector = Connector(["py", "run.py"], home=tmp_path, appdata=tmp_path / "appdata", which=lambda program: program)
    connector.connect(harness, ask=False)
    target = connector.harnesses[harness]
    saved = json.loads(target.path.read_text(encoding="utf-8"))
    entry = saved[section]["jarvismcp"]
    assert target.command_of(entry) == ["py", "run.py"]
    saved[section]["jarvismcp"]["env"] = {"KEY": "value"}
    target.path.write_text(json.dumps(saved), encoding="utf-8")
    connector.connect(harness, ask=True)
    entry = json.loads(target.path.read_text(encoding="utf-8"))[section]["jarvismcp"]
    assert entry["env"] == {"KEY": "value"} and target.command_of(entry)[-1] == "ask"


def test_a_file_with_comments_is_left_alone(tmp_path):
    connector = Connector(["py"], home=tmp_path, appdata=tmp_path, which=lambda program: None)
    path = connector.harnesses["vscode"].path
    path.parent.mkdir(parents=True)
    path.write_text('{\n  // mine\n  "servers": {}\n}', encoding="utf-8")
    before = path.read_bytes()
    row = next(row for row in connector.status() if row["id"] == "vscode")
    assert row["state"] == "unreadable"
    with pytest.raises(Exception, match="left alone"):
        connector.connect("vscode", ask=False)
    assert path.read_bytes() == before


def test_claude_code_is_changed_through_its_own_command(tmp_path):
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def run(command, **kwargs):
        calls.append(command[1:])
        return Done()

    connector = Connector(["py", "run.py"], home=tmp_path, appdata=tmp_path, which=lambda program: program, run=run)
    connector.connect("claude", ask=False)
    assert calls == [["mcp", "add", "--scope", "user", "jarvismcp", "--", "py", "run.py"]]
    entry = {"command": "py", "args": ["run.py"], "env": {"A": "1"}}
    (tmp_path / ".claude.json").write_text(json.dumps({"mcpServers": {"jarvismcp": entry}}), encoding="utf-8")
    calls.clear()
    connector.connect("claude", ask=True)
    assert calls == [
        ["mcp", "remove", "--scope", "user", "jarvismcp"],
        ["mcp", "add", "--scope", "user", "jarvismcp", "-e", "A=1", "--", "py", "run.py", "--writes", "ask"],
    ]
    calls.clear()
    connector.disconnect("claude")
    assert calls == [["mcp", "remove", "--scope", "user", "jarvismcp"]]


def test_the_standalone_call_log_redacts_and_reaches_the_page(site, tmp_path):
    assert ready(site)
    log = site.board.profile.log
    assert isinstance(log, CallLog) and log.calls() == []
    log.record({
        "server": "exa", "tool": "list_notes", "arguments": {"api_key": "sk-secret", "q": "hi"},
        "approval": "auto", "outcome": "succeeded", "error_type": None, "detail": "none",
        "result_chars": 4, "duration_ms": 3,
    })
    (call,) = site.get("/api/usage").json()["calls"]
    assert call["tool"] == "list_notes" and "sk-secret" not in call["arguments"] and "hi" in call["arguments"]
    assert site.post("/api/quota", json={}).status_code == 404


def test_a_session_records_its_calls_and_follows_the_dashboard_switches(tmp_path):
    script = tmp_path / "fake.py"
    script.write_text(SERVER, encoding="utf-8")
    profile = Profile.standalone(tmp_path / "servers.json")
    config = ServeConfig(
        profile.config_file, policy_file=profile.switches_file, audit=profile.log.record,
        builtins={"exa": {"command": sys.executable, "args": [str(script)]}}, reserved=frozenset({"exa"}),
    )

    async def session():
        runtime = Runtime(config)
        runtime.start()
        try:
            assert await runtime.wait_started()
            await runtime.call("exa__list_notes", {})
        finally:
            await runtime.close()

    asyncio.run(session())
    assert [call["tool"] for call in profile.log.calls()] == ["list_notes"]


class _Claude:
    """Stands in for the claude command: it edits the settings file, and can be made to fail."""

    def __init__(self, path, fail_add=False):
        self.path, self.fail_add, self.commands = path, fail_add, []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        verb = command[command.index("mcp") + 1]
        failed = verb == "add" and self.fail_add
        if verb == "remove":
            self.path.write_text(json.dumps({"mcpServers": {}, "keep": 1}), encoding="utf-8")

        class Done:
            returncode, stdout, stderr = int(failed), "", "no" if failed else ""

        return Done()


def _claude_entry(tmp_path):
    entry = {"command": "old", "args": [], "env": {"URL": "http://x/?a=1&b=2"}}
    path = tmp_path / ".claude.json"
    path.write_text(json.dumps({"mcpServers": {"jarvismcp": entry}, "keep": 1}), encoding="utf-8")
    return entry, path


def test_a_failed_claude_add_puts_the_old_entry_back(tmp_path):
    entry, path = _claude_entry(tmp_path)
    connector = Connector(["py"], home=tmp_path, appdata=tmp_path, which=lambda p: p, run=_Claude(path, fail_add=True))
    with pytest.raises(Exception, match="could not add"):
        connector.connect("claude", ask=False)
    assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {"jarvismcp": entry}, "keep": 1}


def test_an_npm_shim_is_skipped_so_values_never_reach_cmd(tmp_path):
    _, path = _claude_entry(tmp_path)
    program = tmp_path / "npm" / "node_modules" / "tool" / "bin" / "claude.exe"
    program.parent.mkdir(parents=True)
    program.write_bytes(b"")
    shim = tmp_path / "npm" / "claude.CMD"
    shim.write_text('@ECHO off\n"%dp0%\\node_modules\\tool\\bin\\claude.exe"   %*\n', encoding="utf-8")
    claude = _Claude(path)
    connector = Connector(["py"], home=tmp_path, appdata=tmp_path, which=lambda p: str(shim), run=claude)
    connector.connect("claude", ask=False)
    assert [command[0] for command in claude.commands] == [str(program)] * 2
    assert "URL=http://x/?a=1&b=2" in claude.commands[1]


def test_an_unknown_batch_file_is_refused_before_anything_is_removed(tmp_path):
    _, path = _claude_entry(tmp_path)
    before = path.read_bytes()
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\n", encoding="utf-8")
    claude = _Claude(path)
    connector = Connector(["py"], home=tmp_path, appdata=tmp_path, which=lambda p: str(shim), run=claude)
    with pytest.raises(Exception, match="nothing was changed"):
        connector.connect("claude", ask=False)
    assert claude.commands == [] and path.read_bytes() == before


def test_vs_code_settings_are_found_on_each_system(tmp_path):
    from jarvismcp.dashboard.connect import _app_settings

    assert _app_settings(tmp_path, "darwin") == tmp_path / "Library" / "Application Support"
    assert _app_settings(tmp_path, "linux") == tmp_path / ".config"


@pytest.mark.parametrize("words", [
    ["npx", "-y", "@scope/server", "--name", "kept"],
    ["--", "npx", "-y", "@scope/server", "--name", "kept"],
])
def test_add_takes_a_command_with_options(tmp_path, monkeypatch, words):
    from jarvismcp import cli
    from jarvismcp.hub import McpHub

    added = {}

    async def add(self, name, config):
        added.update(config)

    monkeypatch.setattr(McpHub, "add", add)
    cli.main(["add", "--config", str(tmp_path / "servers.json"), *words])
    assert added["command"] == "npx" and added["args"] == ["-y", "@scope/server", "--name", "kept"]


def test_add_keeps_an_argument_with_spaces_whole():
    from jarvismcp.cli import _command_line
    from jarvismcp.hub import read_paste

    words = ["python", "C:\\My Files\\server.py", "--label", "two words"]
    config = read_paste(_command_line(words))[0]["config"]
    assert [config["command"], *config["args"]] == words


def test_obsidian_is_set_up_from_its_key_alone(site):
    assert ready(site)
    offered = {preset["name"]: preset for preset in site.get("/api/state").json()["presets"]}
    assert set(offered) == {"obsidian", "whatsapp"} and not offered["obsidian"]["added"]
    reply = site.post("/api/preset", json={"name": "obsidian", "values": {"key": "Bearer abc123"}})
    config = reply.json()["config"]
    assert config["url"] == "https://127.0.0.1:27124/mcp/" and config["headers"] == {"Authorization": "Bearer abc123"}
    assert site.post("/api/preset", json={"name": "obsidian", "values": {}}).status_code == 400
    assert site.post("/api/preset", json={"name": "nope"}).status_code == 404


def test_whatsapp_keeps_its_data_beside_the_servers_file(tmp_path, monkeypatch):
    from jarvismcp import presets

    monkeypatch.setattr(presets, "unavailable", lambda name: None)
    config = presets.server_config("whatsapp", {}, tmp_path / "servers.json")
    assert config["command"] == sys.executable and config["args"][0].endswith("main.py")
    assert config["env"]["WHATSAPP_DB_PATH"].startswith(str((tmp_path / "whatsapp").resolve()))


def test_the_bridge_starts_only_after_a_yes(site, monkeypatch):
    from jarvismcp import presets

    started = []
    monkeypatch.setattr(presets, "start_bridge", lambda config, silent: started.append((config, silent)))
    site.answer[0] = False
    assert site.post("/api/preset", json={"name": "whatsapp", "start": True}).status_code == 403
    site.answer[0] = True
    assert site.post("/api/preset", json={"name": "whatsapp", "start": True}).status_code == 200
    assert started == [(site.board.profile.config_file, True)]


def test_the_included_whatsapp_server_matches_its_source():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = root / "whatsapp-mcp" / "whatsapp-mcp-server"
    if not source.is_dir():
        pytest.skip("the package on its own")
    for copy in (root / "jarvismcp" / "vendor" / "whatsapp").glob("*.py"):
        assert copy.read_bytes() == (source / copy.name).read_bytes(), copy.name


@pytest.mark.skipif(sys.platform != "win32", reason="the bridge is for Windows")
def test_the_bridge_shows_its_code_and_stops(tmp_path, monkeypatch):
    import subprocess

    from jarvismcp import presets

    monkeypatch.setattr(presets, "bridge_running", lambda: False)
    config = tmp_path / "servers.json"
    folder = presets.bridge_folder(config)
    folder.mkdir()
    assert presets.bridge_status(config)["state"] == "stopped"
    stand_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (folder / "bridge.pid").write_text(f"{stand_in.pid}\nwhatsapp-bridge.exe\n", encoding="utf-8")
        assert presets.bridge_status(config)["state"] == "stopped", "another program's number is not ours"
    finally:
        stand_in.kill()
    ping = subprocess.Popen(["ping", "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL)
    (folder / "bridge.pid").write_text(f"{ping.pid}\nping.exe\n", encoding="utf-8")
    (folder / "bridge.log").write_text(
        "x\nScan this QR code with your WhatsApp app:\n\u2588\u2580 \u2584\n\nWaiting for QR code scan...\n", encoding="utf-8"
    )
    status = presets.bridge_status(config)
    assert (status["state"], status["can_stop"]) == ("scan", True) and status["qr"] == "\u2588\u2580 \u2584"
    presets.stop_bridge(config)
    assert ping.wait(timeout=10) is not None and presets.bridge_status(config)["state"] == "stopped"
