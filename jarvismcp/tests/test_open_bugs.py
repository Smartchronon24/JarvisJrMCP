"""Bugs B1, B4 and B5 from the 2026-12-18 list: a hand edit that waits, and servers added mid-session."""

import json
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from jarvismcp.serve.server import announce_changes
from jarvismcp.tests.test_serve import PACKAGE_PARENT, setup, started, until  # noqa: F401


def edit_by_hand(setup, name="notes"):
    """Change a confirmed server's settings in the file, as someone editing it would."""
    document = json.loads(setup.config.read_text(encoding="utf-8"))
    document["mcpServers"][name]["description"] = "edited by hand"
    setup.config.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.asyncio
async def test_b5_an_unconfirmed_edit_does_not_hide_the_server_that_still_answers(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        edit_by_hand(setup)
        await runtime.hub.sync()  # while serving, the edit can't be confirmed
        entry = runtime.hub.servers()[0]
        assert entry["status"] == "connected" and entry["pending_edit"] is True
        assert not (await runtime.call("notes__list_notes", {})).is_error, "the old settings still answer"
        assert runtime.servers()[0]["status"] == "connected"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_a_server_never_confirmed_still_needs_confirmation(setup):
    document = {"mcpServers": {"byhand": setup.definition("byhand").to_config()}}
    setup.config.write_text(json.dumps(document), encoding="utf-8")
    runtime = await started(setup.runtime())
    try:
        entry = runtime.hub.servers()[0]
        assert entry["status"] == "needs_confirmation" and entry["pending_edit"] is False
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_b1_a_running_server_with_a_waiting_edit_still_follows_its_switch(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    try:
        assert "notes" in runtime.sessions
        edit_by_hand(setup)
        await runtime.hub.sync()
        assert "notes" in runtime.sessions and "notes" in runtime.hub._waiting
        setup.policy.write_text('{"disabled": ["notes"]}', encoding="utf-8")
        assert await until(lambda: "notes" not in runtime.sessions), "the process was left running"
        assert (await runtime.call("notes__list_notes", {})).is_error
        setup.policy.write_text('{"disabled": []}', encoding="utf-8")
        assert await until(lambda: "notes" in runtime.sessions)
        assert not (await runtime.call("notes__list_notes", {})).is_error
        assert "notes" in runtime.hub._waiting, "switching must not confirm the edit"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_b4_clients_are_told_when_a_server_is_added(setup):
    setup.store.save(setup.definition())
    runtime = await started(setup.runtime())
    told = []

    class Client:
        async def send_tool_list_changed(self):
            told.append(runtime.server_names())

    watcher = __import__("asyncio").create_task(announce_changes(runtime, {Client()}, seconds=0.05))
    try:
        await __import__("asyncio").sleep(0.3)
        assert told == [], "nothing changed yet"
        setup.store.save(setup.definition("second"))
        assert await until(lambda: told), "the client was not told"
        assert told[-1] == ["notes", "second"]
    finally:
        watcher.cancel()
        await runtime.close()


@pytest.mark.asyncio
async def test_b4_over_real_stdio_the_harness_is_told_and_sees_the_new_server(setup):
    setup.store.save(setup.definition())
    notified = []

    async def handler(message):
        if isinstance(message, types.ServerNotification) and isinstance(message.root, types.ToolListChangedNotification):
            notified.append(True)

    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "jarvismcp", "serve", "--config", str(setup.config)],
        cwd=str(setup.tmp),
        env={**os.environ, "PYTHONPATH": str(PACKAGE_PARENT), "OLLAMA_HOST": "http://127.0.0.1:9"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write, message_handler=handler) as session:
        hello = await session.initialize()
        assert hello.capabilities.tools.listChanged is True
        before = (await session.list_tools()).tools
        assert "notes" in next(tool for tool in before if tool.name == "find_tools").description
        setup.store.save(setup.definition("second"))
        assert await until(lambda: notified, seconds=20), "no list_changed notification arrived"
        after = (await session.list_tools()).tools
        assert "second" in next(tool for tool in after if tool.name == "find_tools").description
