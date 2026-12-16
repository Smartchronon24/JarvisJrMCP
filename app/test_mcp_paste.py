"""Add MCP from a paste, and servers with a url instead of a command."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from contextlib import nullcontext

import pytest

from jarvismcp.hub import ConfigStore, McpHub, SpecError, parse_spec, read_paste

URL = "https://127.0.0.1:27124/mcp/"
AUTH = {"Authorization": "Bearer abc123secret"}
OBSIDIAN = {"mcpServers": {"obsidian": {"type": "http", "url": URL, "headers": AUTH}}}
INNER = OBSIDIAN["mcpServers"]


@pytest.mark.parametrize("text", [
    json.dumps(OBSIDIAN, indent=2),  # what the plugin's settings page shows
    json.dumps(INNER),
    json.dumps(INNER)[1:-1] + ",",  # only the inner lines were copied
    "```json\n" + json.dumps(OBSIDIAN) + "\n```",
    "Add this to your config:\n" + json.dumps(OBSIDIAN),
    json.dumps({"servers": INNER, "inputs": []}),
    json.dumps({"mcp": {"servers": INNER}}),
    json.dumps({"mcpServers": {"obsidian": {"serverUrl": URL, "headers": AUTH}}}),
    json.dumps({"mcpServers": {"obsidian": {"httpUrl": URL, "headers": AUTH}}}),
    json.dumps({"mcp": {"obsidian": {"type": "remote", "url": URL, "headers": AUTH}}}),
    '{"obsidian": {"url": "%s", // the endpoint\n "headers": {"Authorization": "Bearer abc123secret",},},}' % URL,
    json.dumps({"mcpServers": {"obsidian": {"command": "npx", "args": [
        "mcp-remote@latest", URL, "--header", "Authorization: Bearer abc123secret"]}}}),
    f'claude mcp add --transport http obsidian {URL} \\\n  --header "Authorization: Bearer abc123secret"',
])
def test_obsidian_however_it_is_copied(text):
    [server] = read_paste(text)
    assert server["name"] == "obsidian" and not server["placeholders"] and not server["problem"]
    spec = parse_spec("obsidian", server["config"])
    assert (spec.url, spec.transport, dict(spec.headers), spec.command) == (URL, "http", AUTH, "")


@pytest.mark.parametrize("text,name,command,args", [
    ("uvx mcp-server-time", "time", "uvx", ["mcp-server-time"]),
    ("npx -y @modelcontextprotocol/server-github", "github", "npx", ["-y", "@modelcontextprotocol/server-github"]),
    ('{"command": "npx -y some-mcp"}', "some", "npx", ["-y", "some-mcp"]),
    ('{"notes": {"command": ["uvx", "notes-mcp"], "type": "local"}}', "notes", "uvx", ["notes-mcp"]),
    (r'{"tool": {"command": "C:\tools\new.exe"}}', "tool", "C:\\tools\\new.exe", []),
])
def test_commands(text, name, command, args):
    [server] = read_paste(text)
    assert (server["name"], server["config"]["command"], server["config"]["args"]) == (name, command, args)


def test_settings_before_a_command():
    assert read_paste("REGION=eu uvx thing-mcp")[0]["config"]["env"] == {"REGION": "eu"}


@pytest.mark.parametrize("text,name,kind", [
    ("https://mcp.notion.com/mcp", "notion", "http"),
    ("https://example.com/sse", "example", "sse"),
    (URL, "my-mcp", "http"),
])
def test_addresses(text, name, kind):
    [server] = read_paste(text)
    assert (server["name"], server["config"]["type"]) == (name, kind)


@pytest.mark.parametrize("config,blank", [
    ({"url": URL, "headers": {"Authorization": "Bearer <your-api-key>"}}, "<your-api-key>"),
    ({"url": URL, "headers": {"X-Key": ""}}, "<X-Key>"),
    ({"command": "npx", "env": {"API_KEY": ""}}, "<API_KEY>"),
    ({"command": "npx", "env": {"TOKEN": "${input:token}"}}, "${input:token}"),
    ({"command": "npx", "env": {"K": "YOUR_API_KEY"}}, "YOUR_API_KEY"),
    ({"command": "npx", "args": ["/path/to/vault"]}, "/path/to/vault"),
])
def test_blanks_are_asked_for(config, blank):
    assert read_paste(json.dumps({"thing": config}))[0]["placeholders"] == [blank]


def test_an_address_is_not_mistaken_for_a_blank():
    assert not read_paste("https://example.com/path/to/mcp")[0]["placeholders"]


def test_several_servers_are_all_offered():
    text = json.dumps({"mcpServers": {"one": {"url": URL}, "two": {"command": "npx"}}})
    assert [server["name"] for server in read_paste(text)] == ["one", "two"]


def test_sharing_is_never_taken_from_a_paste():
    pasted = {"thing": {"url": URL, "coding_agents": True}}
    assert "coding_agents" not in read_paste(json.dumps(pasted))[0]["config"]


def test_browser_sign_in_keeps_mcp_remote():
    assert read_paste("npx -y mcp-remote https://mcp.notion.com/mcp")[0]["config"]["command"] == "npx"


def test_missing_program_is_explained():
    assert "wasn't found" in read_paste("no-such-program-here --flag")[0]["problem"]


@pytest.mark.parametrize("text", ["", '{"mcpServers": {"a": {"url": "x"', '{"theme": "dark"}', "line one\nline two"])
def test_unusable_pastes_are_explained(text):
    with pytest.raises(SpecError):
        read_paste(text)


@pytest.mark.parametrize("change", [
    {"url": "file:///etc/passwd"},
    {"url": "https://user:password@example.com/mcp"},
    {"url": "https://example.com:99999/mcp"},
    {"headers": {"Host": "elsewhere"}},
    {"headers": {"X-Key": "a\r\nInjected: yes"}},
    {"type": "websocket"},
])
def test_unsafe_addresses_are_rejected(change):
    with pytest.raises(SpecError):
        parse_spec("thing", {"url": URL, **change})


def test_confirmation_and_errors_hide_the_key():
    spec = parse_spec("thing", {"url": URL + "?token=querysecret", "headers": AUTH})
    text = spec.confirmation_text()
    assert "127.0.0.1:27124" in text and "querysecret" not in text and "abc123secret" not in text
    redacted = spec.redact(f"failed at {spec.url} with abc123secret")
    assert "querysecret" not in redacted and "abc123secret" not in redacted
    assert "querysecret" not in repr(spec) and "abc123secret" not in repr(spec.endpoint)


# -- a real server over HTTP(S), behaving like Obsidian's plugin -------------

SERVER = r'''
import sys
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse, RedirectResponse

port, key, cert, private = sys.argv[1:5]
mcp = FastMCP("notes", streamable_http_path="/mcp/")

@mcp.tool()
def vault_list() -> str:
    """List notes in the vault"""
    return "Plans.md"

inner = mcp.streamable_http_app()

async def app(scope, receive, send):
    if scope["type"] == "http":
        if scope["path"] == "/away":
            return await RedirectResponse("http://localhost:9/mcp", 307)(scope, receive, send)
        if dict(scope["headers"]).get(b"authorization") != f"Bearer {key}".encode():
            return await JSONResponse({"message": "Authorization required"}, 401)(scope, receive, send)
    await inner(scope, receive, send)

tls = {"ssl_certfile": cert, "ssl_keyfile": private} if cert != "-" else {}
uvicorn.run(app, host="127.0.0.1", port=int(port), log_level="critical", **tls)
'''


def _self_signed(folder):
    try:
        import datetime

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        pytest.skip("cryptography is needed to make a test certificate")
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test app")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2)).sign(private, hashes.SHA256())
    )
    cert_file, key_file = folder / "cert.pem", folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    return str(cert_file), str(key_file)


class App:
    def __init__(self, folder, tls):
        self.script = folder / "app.py"
        self.script.write_text(SERVER, encoding="utf-8")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.files = _self_signed(folder) if tls else ("-", "-")
        self.base = f"{'https' if tls else 'http'}://127.0.0.1:{self.port}"
        self.process = None

    def start(self):
        self.process = subprocess.Popen(
            [sys.executable, str(self.script), str(self.port), "right-key", *self.files]
        )
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("the test app did not start")

    def stop(self):
        if self.process:
            self.process.kill()
            self.process.wait()

    def config(self, key="right-key", path="/mcp/"):
        return {"url": self.base + path, "headers": {"Authorization": f"Bearer {key}"}}


class Host:
    def __init__(self):
        self.sessions, self.tools = {}, {}

    def prepare(self, spec):
        return spec.endpoint, {}

    async def confirm(self, action, spec):
        return True

    def exclusive(self):
        return nullcontext()

    async def publish(self, spec, session, tools):
        self.sessions[spec.name] = session
        self.tools[spec.name] = [name for name, _ in tools]
        return {"tools": len(tools)}

    async def unavailable(self, spec, error):
        self.sessions.pop(spec.name, None)

    async def retract(self, name):
        self.sessions.pop(name, None)


@pytest.fixture(params=[False, True], ids=["http", "https-self-signed"])
def app(tmp_path, request):
    running = App(tmp_path, request.param)
    running.start()
    yield running
    running.stop()


@pytest.mark.asyncio
async def test_url_server_works_and_survives_the_app_restarting(app, tmp_path):
    host = Host()
    hub = McpHub(host, ConfigStore(tmp_path / "servers.json"), connect_timeout=15)
    await hub.start()
    try:
        await hub.add("notes", app.config(path="/mcp"))  # redirects to /mcp/
        assert hub.report["notes"]["status"] == "ready", hub.report
        assert host.tools["notes"] == ["vault_list"]
        session = host.sessions["notes"]
        assert (await session.call_tool("vault_list", {})).content[0].text == "Plans.md"

        app.stop()
        with pytest.raises(Exception, match="Couldn't connect"):
            await session.call_tool("vault_list", {})

        app.start()  # it has forgotten the session
        assert (await session.call_tool("vault_list", {})).content[0].text == "Plans.md"
    finally:
        await hub.close()

    again = Host()
    hub = McpHub(again, ConfigStore(tmp_path / "servers.json"), connect_timeout=15)
    try:
        assert await hub.start() == (["notes"], [])  # saved, and confirmed
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_mistakes_fail_at_once_with_a_reason(app, tmp_path):
    hub = McpHub(Host(), ConfigStore(tmp_path / "servers.json"), connect_timeout=60)
    await hub.start()
    try:
        for config, reason in (
            (app.config(key="wrong-key"), "refused the key"),
            (app.config(path="/nothing"), "no MCP server at that path"),
            (app.config(path="/away"), "redirected to another address"),
        ):
            began = time.monotonic()
            await hub.add("notes", config)
            assert reason in hub.report["notes"]["error"], hub.report
            assert time.monotonic() - began < 15
        assert hub.servers() == []
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_router_learns_a_server_nobody_described():
    from app.agents.multi_agent import Router
    from app.mcp_adapter import JarvisHubHost

    host = JarvisHubHost(agent=None, registry=None)
    host._add_capability(parse_spec("obsidian", {"url": URL}), ["vault_list", "search_simple"])
    prompt = Router(capabilities=host.capabilities())._build_system_prompt()
    assert "- obsidian: Anything involving the user's obsidian. Tools include: vault_list, search_simple." in prompt
