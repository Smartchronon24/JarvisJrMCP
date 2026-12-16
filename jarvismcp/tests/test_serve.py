"""JarvisMCP as a harness sees it: real processes, real MCP, no Ollama and no model."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from jarvismcp import cli
from jarvismcp.hub import ConfigStore, parse_spec
from jarvismcp.serve.runtime import Runtime, ServeConfig
from jarvismcp.serve.server import ToolFailed, _dispatch, _tools

PACKAGE_PARENT = Path(__file__).resolve().parent.parent.parent

FAKE_SERVER = '''
import sys
from mcp.server.fastmcp import FastMCP
log, count = sys.argv[1], int(sys.argv[2])
server = FastMCP("fake", log_level="WARNING")

@server.tool()
def list_notes(folder: str = "") -> str:
    "List the notes in the vault"
    return "note-one, note-two"

@server.tool()
def get_big() -> str:
    "Get a very large document"
    return "x" * 60000

@server.tool()
def delete_note(name: str) -> str:
    "Delete a note"
    with open(log, "a", encoding="utf-8") as file:
        file.write(name + "\\n")
    return "deleted"

for number in range(count):
    server.add_tool(lambda: "ok", name=f"get_thing_{number}", description=f"Get thing number {number}")
server.run()
'''


def vector(text):
    lowered = text.lower()
    return [1.0, float("note" in lowered), float("thing" in lowered), float("delete" in lowered)]


@pytest.fixture
def setup(tmp_path):
    script, log, config = tmp_path / "fake.py", tmp_path / "ran.log", tmp_path / "servers.json"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    store = ConfigStore(config)

    def definition(name="notes", *, shared=True, extra=0):
        return parse_spec(name, {
            "command": sys.executable,
            "args": [str(script), str(log), str(extra)],
            "coding_agents": shared,
        })

    def runtime(**options):
        options.setdefault("policy_file", tmp_path / "policy.json")
        options.setdefault("poll_seconds", 0.05)
        return Runtime(ServeConfig(config, embedder=vector, **options))

    def ran():
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    return type("Setup", (), dict(
        store=store, config=config, policy=tmp_path / "policy.json", tmp=tmp_path,
        definition=staticmethod(definition), runtime=staticmethod(runtime), ran=staticmethod(ran),
    ))


async def started(runtime):
    runtime.start()
    assert await runtime.wait_started()
    return runtime


async def until(condition, seconds=30):
    for _ in range(int(seconds / 0.05)):
        if condition():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_list_find_and_call(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        assert json.loads(await _dispatch(runtime, "list_tools", {}))["servers"] == [
            {"name": "notes", "status": "connected", "tools": 3}
        ]
        listed = await _dispatch(runtime, "list_tools", {"server": "Notes"})
        assert all(name in listed for name in ("notes__list_notes", "notes__get_big", "notes__delete_note"))
        found = json.loads(await _dispatch(runtime, "find_tools", {"query": "show my notes"}))["tools"]
        assert "notes__list_notes" in [tool["name"] for tool in found]
        assert all(tool["input_schema"] for tool in found)
        assert await _dispatch(runtime, "call_tool", {"name": "notes__list_notes"}) == "note-one, note-two"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_exact_name_is_found_first(setup):
    setup.store.save(setup.definition(extra=30))
    runtime = await started(setup.runtime())
    try:
        assert (await runtime.find("notes__get_thing_17"))[0]["name"] == "notes__get_thing_17"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_still_three_tools_with_hundreds_behind_them(setup):
    setup.store.save(setup.definition(extra=600))
    runtime = await started(setup.runtime())
    try:
        assert len(runtime.tools("notes")) == 603
        assert len(runtime.registry.semantic_index.indexed_tool_names) == 603
        exposed = _tools(runtime)
        assert [tool.name for tool in exposed] == ["list_tools", "find_tools", "call_tool"]
        assert sum(len(tool.model_dump_json()) for tool in exposed) < 3000
    finally:
        await runtime.close()


def test_indexing_is_sent_in_batches():
    from jarvismcp.catalog.models import ToolMetadata
    from jarvismcp.catalog.registry import ToolRegistry
    from jarvismcp.retrieval.semantic import EMBEDDING_BATCH_SIZE, ToolEmbedder

    sizes = []

    class Recording(ToolEmbedder):
        def embed_documents(self, texts):
            sizes.append(len(texts))
            return [[1.0, 2.0] for _ in texts]

        def embed_query(self, text):
            return [1.0, 2.0]

    registry = ToolRegistry(embedder=Recording())
    registry.register_tools([ToolMetadata(f"s__t{n}", "s", f"t{n}", "general", "", {}) for n in range(600)])
    assert sum(sizes) == 600 and max(sizes) <= EMBEDDING_BATCH_SIZE
    assert len(registry.semantic_index.indexed_tool_names) == 600


@pytest.mark.asyncio
async def test_writes_are_refused_by_default(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        with pytest.raises(ToolFailed, match="only allows reading"):
            await _dispatch(runtime, "call_tool", {"name": "notes__delete_note", "arguments": {"name": "a"}})
        assert setup.ran() == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, expected", [(True, ["a"]), (False, [])])
async def test_ask_runs_a_write_only_after_yes(setup, answer, expected):
    setup.store.save(setup.definition())
    asked = []

    async def approve(text):
        asked.append(text)
        return answer

    runtime = await started(setup.runtime(writes="ask", approve=approve))
    try:
        result = await runtime.call("notes__delete_note", {"name": "a"})
        assert result.is_error is not answer
        assert setup.ran() == expected
        assert "notes__delete_note" in asked[0] and '"a"' in asked[0]
        await runtime.call("notes__list_notes", {})
        assert len(asked) == 1, "reading doesn't ask"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_hidden_characters_are_shown_and_oversized_calls_refused(setup):
    setup.store.save(setup.definition())
    asked = []

    async def approve(text):
        asked.append(text)
        return False

    runtime = await started(setup.runtime(writes="ask", approve=approve))
    try:
        await runtime.call("notes__delete_note", {"name": "safe‮gnp.exe"})
        assert "‮" not in asked[0] and "\\u202e" in asked[0]
        result = await runtime.call("notes__delete_note", {"name": "x" * 2000})
        assert result.status == "not_approved" and len(asked) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_switching_off_while_waiting_for_approval_stops_the_call(setup):
    setup.store.save(setup.definition())

    async def approve(text):
        setup.policy.write_text('{"disabled": ["notes"]}', encoding="utf-8")
        return True

    runtime = await started(setup.runtime(writes="ask", approve=approve))
    try:
        assert (await runtime.call("notes__delete_note", {"name": "a"})).is_error
        assert setup.ran() == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unshared_and_unconfirmed_servers_never_start(setup):
    setup.store.save(setup.definition("private", shared=False))
    document = json.loads(setup.config.read_text(encoding="utf-8"))
    document["mcpServers"]["byhand"] = setup.definition("byhand").to_config()
    setup.config.write_text(json.dumps(document), encoding="utf-8")
    runtime = await started(setup.runtime())
    try:
        assert runtime.sessions == {}
        assert [(s["name"], s["status"]) for s in runtime.servers()] == [("byhand", "needs_confirmation")]
        await runtime.hub.sync()  # a sync while serving can't approve it either
        assert runtime.sessions == {} and not runtime._store.is_approved(setup.definition("byhand"))
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_switched_off_server_is_hidden_and_refused(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        setup.policy.write_text('{"disabled": ["notes"]}', encoding="utf-8")
        assert await runtime.find("show my notes") == []
        assert (await runtime.call("notes__list_notes", {})).is_error
        setup.policy.write_text("{ half written", encoding="utf-8")
        assert (await runtime.call("notes__list_notes", {})).is_error, "damage must not switch it on"
        setup.policy.write_text('{"disabled": []}', encoding="utf-8")
        assert await until(lambda: "notes" in runtime.sessions and runtime.tools("notes"))
        assert not (await runtime.call("notes__list_notes", {})).is_error
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_add_update_and_remove_without_restarting(setup):
    runtime = await started(setup.runtime())
    try:
        assert runtime.servers() == []
        setup.store.save(setup.definition())
        assert await until(lambda: len(runtime.tools("notes")) == 3)
        setup.store.save(setup.definition(extra=2))
        assert await until(lambda: len(runtime.tools("notes")) == 5)
        setup.store.delete("notes")
        assert await until(lambda: not runtime.tools("notes") and not runtime.sessions)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_a_server_that_was_down_is_retried(setup):
    script = setup.tmp / "later.py"
    setup.store.save(parse_spec("later", {
        "command": sys.executable, "args": [str(script), str(setup.tmp / "log"), "0"], "coding_agents": True,
    }))
    runtime = await started(setup.runtime(retry_seconds=0.2))
    try:
        assert runtime.servers()[0]["status"] == "failed"
        script.write_text(FAKE_SERVER, encoding="utf-8")
        assert await until(lambda: len(runtime.tools("later")) == 3)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_bad_calls_tell_the_model_how_to_recover(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        with pytest.raises(ToolFailed, match="find_tools"):
            await _dispatch(runtime, "call_tool", {"name": "notes__invented"})
        with pytest.raises(ToolFailed, match="input schema"):
            await _dispatch(runtime, "call_tool", {"name": "notes__list_notes", "arguments": {"wrong": 1}})
        with pytest.raises(ToolFailed, match="Servers: notes"):
            await _dispatch(runtime, "list_tools", {"server": "nope"})
        assert "left out" in await _dispatch(runtime, "call_tool", {"name": "notes__get_big"})
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_every_call_is_audited_once(setup):
    setup.store.save(setup.definition())
    records = []
    runtime = await started(setup.runtime(audit=records.append))
    try:
        await runtime.call("notes__list_notes", {})
        await runtime.call("notes__delete_note", {"name": "a"})
        await runtime.call("notes__invented", {})
        assert [record["outcome"] for record in records] == ["succeeded", "rejected", "blocked"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_over_real_stdio(setup):
    setup.store.save(setup.definition())
    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "jarvismcp", "serve", "--config", str(setup.config)],
        cwd=str(setup.tmp),
        env={**os.environ, "PYTHONPATH": str(PACKAGE_PARENT), "OLLAMA_HOST": "http://127.0.0.1:9"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        hello = await session.initialize()
        assert hello.serverInfo.name == "jarvismcp" and "notes" in hello.instructions
        assert len((await session.list_tools()).tools) == 3
        result = await session.call_tool("find_tools", {"query": "list notes"})
        assert "notes__list_notes" in result.content[0].text, "keyword search works without Ollama"
        result = await session.call_tool("call_tool", {"name": "notes__list_notes"})
        assert result.content[0].text == "note-one, note-two"
        assert (await session.call_tool("call_tool", {"name": "notes__delete_note"})).isError


def test_cli_add_shares_confirms_and_remove_forgets(setup, monkeypatch, capsys):
    monkeypatch.setattr(cli.native_confirm, "ask", lambda text, *a: True)
    spec = setup.definition()
    pasted = json.dumps({"mcpServers": {"notes": {"command": spec.command, "args": list(spec.args)}}})
    assert cli.main(["add", "--config", str(setup.config), pasted]) == 0
    saved = setup.store.load()[0]["notes"]
    assert saved.coding_agents and setup.store.is_approved(saved)
    assert cli.main(["list", "--config", str(setup.config)]) == 0
    assert "notes: ready" in capsys.readouterr().out
    assert cli.main(["remove", "--config", str(setup.config), "notes"]) == 0
    assert setup.store.load()[0] == {}


def test_cli_add_saves_nothing_when_declined(setup, monkeypatch):
    monkeypatch.setattr(cli.native_confirm, "ask", lambda text, *a: False)
    spec = setup.definition()
    pasted = json.dumps({"notes": {"command": spec.command, "args": list(spec.args)}})
    assert cli.main(["add", "--config", str(setup.config), pasted]) == 1
    assert setup.store.load()[0] == {}


# -- switches, sync and names ------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [b"{ half written", b"", b'{"disabled": "notes"}', b"[]", b'{"disable": ["notes"]}'])
async def test_a_damaged_switch_file_switches_everything_off(setup, damaged):
    setup.store.save(setup.definition())
    setup.policy.write_bytes(damaged)
    runtime = await started(setup.runtime())
    try:
        assert runtime.sessions == {}, "it must not even start"
        shown = runtime.servers()[0]
        assert shown["status"] == "switched_off" and "switch" in shown["error"].lower()
        setup.policy.write_text('{"disabled": []}', encoding="utf-8")
        assert await until(lambda: len(runtime.tools("notes")) == 3)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
async def test_switch_files_saved_by_windows_editors_are_understood(setup, encoding):
    setup.store.save(setup.definition("notes"))
    setup.store.save(setup.definition("other"))
    setup.policy.write_text('{"disabled": ["notes"]}', encoding=encoding)
    runtime = await started(setup.runtime())
    try:
        assert list(runtime.sessions) == ["other"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_a_switched_off_server_has_no_process(setup):
    setup.store.save(setup.definition())
    setup.policy.write_text('{"disabled": ["notes"]}', encoding="utf-8")
    runtime = await started(setup.runtime())
    try:
        assert not runtime.hub._connections
        setup.policy.write_text('{"disabled": []}', encoding="utf-8")
        assert await until(lambda: len(runtime.tools("notes")) == 3)
        connection = runtime.hub._connections["notes"]
        setup.policy.write_text('{"disabled": ["notes"]}', encoding="utf-8")
        assert await until(lambda: not connection.alive and not runtime.hub._connections)
        assert runtime.servers() == [{"name": "notes", "status": "switched_off", "tools": 0}]
        await runtime.hub.sync()
        await runtime.hub.restart("notes")
        assert not runtime.hub._connections, "neither sync nor restart starts it"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_cli_sync_reaches_a_running_session_and_embeds_only_what_changed(setup, monkeypatch, capsys):
    from jarvismcp.retrieval.semantic import ToolEmbedder

    class Recording(ToolEmbedder):
        documents = []

        def embed_documents(self, texts):
            self.documents.extend(texts)
            return [vector(text) for text in texts]

        def embed_query(self, text):
            return vector(text)

    monkeypatch.setattr(cli.native_confirm, "ask", lambda *a: True)
    script = setup.tmp / "edited.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    setup.store.save(parse_spec("edited", {
        "command": sys.executable, "args": [str(script), str(setup.tmp / "log"), "0"], "coding_agents": True,
    }))
    embedder = Recording()
    runtime = await started(Runtime(ServeConfig(setup.config, embedder=embedder, poll_seconds=0.05)))
    try:
        assert len(embedder.documents) == 3
        edited = FAKE_SERVER.replace("server.run()", '''
@server.tool()
def get_weather() -> str:
    "Get the weather"
    return "sunny"

server.run()''')
        script.write_text(edited, encoding="utf-8")
        assert await asyncio.to_thread(cli.main, ["sync", "--config", str(setup.config)]) == 0
        assert await until(lambda: len(runtime.tools("edited")) == 4)
        assert len(embedder.documents) == 4, "only the new tool was embedded"
        assert "running sessions" in capsys.readouterr().out.lower()

        # Only the body changed: the tool list alone can't show this.
        script.write_text(edited.replace('"sunny"', '"rain"'), encoding="utf-8")
        before = runtime.sessions["edited"]
        assert await asyncio.to_thread(cli.main, ["sync", "--config", str(setup.config)]) == 0
        assert await until(lambda: runtime.sessions["edited"] is not before)
        assert (await runtime.call("edited__get_weather", {})).content == "rain"
        assert len(embedder.documents) == 4
    finally:
        await runtime.close()


def test_cli_refuses_the_name_of_a_builtin(setup, monkeypatch, capsys):
    ConfigStore(setup.config).declare_reserved({"exa"})
    monkeypatch.setattr(cli.native_confirm, "ask", lambda *a: pytest.fail("must refuse before asking"))
    spec = setup.definition()
    pasted = json.dumps({"exa": {"command": spec.command, "args": list(spec.args)}})
    assert cli.main(["add", "--config", str(setup.config), pasted]) == 1
    assert "exa" not in ConfigStore(setup.config).load()[0]
    assert "exa: failed" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_an_entry_cannot_shadow_a_builtin(setup):
    setup.store.save(setup.definition("exa"))
    spec = setup.definition()
    runtime = await started(setup.runtime(builtins={"exa": {"command": spec.command, "args": list(spec.args)}}))
    try:
        assert runtime.servers()[0]["status"] == "connected"
        assert "exa__list_notes" in await _dispatch(runtime, "list_tools", {"server": "exa"})
    finally:
        await runtime.close()


def test_harness_search_has_no_intent_rules(setup, monkeypatch):
    from jarvismcp.catalog.models import ToolMetadata
    from jarvismcp.retrieval import discovery

    runtime = setup.runtime()
    runtime.registry.register_tools([ToolMetadata("chat__send_message", "chat", "send_message", "chat", "Send a message", {})])
    monkeypatch.setattr(discovery, "_analyze_query_intents", lambda query: pytest.fail("intent rules ran"))
    assert [tool["name"] for tool in asyncio.run(runtime.find("send"))] == ["chat__send_message"]
