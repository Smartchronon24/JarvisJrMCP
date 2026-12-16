"""Coding agents have no approval card, so through the gateway they may only read."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.gateway_policy import coding_agent_policy, is_read_only
from app.tools import ToolMetadata, ToolRegistry
from jarvismcp.access.gateway import JarvisToolGateway


@pytest.mark.parametrize("server,tool", [
    ("whatsapp", "send_message"), ("whatsapp", "mark_messages_read"), ("whatsapp", "download_media"),
    ("filesystem", "write_file"), ("memory", "delete_entities"), ("terminal", "type"),
    ("playwright", "browser_run_code_unsafe"), ("playwright", "browser_tabs"),
    ("firecrawl", "firecrawl_monitor_delete"), ("exa", "agent_run"),
    ("whatsapp", "a_tool_added_by_an_update"),
    ("kubernetes", "pods_delete"), ("kubernetes", "helm_uninstall"), ("kubernetes", "pods_exec"),
    ("github", "createIssue"), ("github", "get_or_create_branch"), ("shop", "checkout"),
    ("notes", "clear_list"), ("mail", "read_and_forward"),
])
def test_writing_is_refused(server, tool):
    assert not is_read_only(server, tool, {})


@pytest.mark.parametrize("server,tool", [
    ("whatsapp", "list_messages"), ("filesystem", "read_text_file"), ("exa", "web_search_exa"),
    ("playwright", "browser_navigate"), ("terminal", "getContent"),
    ("kubernetes", "pods_list"), ("kubernetes", "resources_get"), ("github", "searchIssues"),
])
def test_reading_is_allowed(server, tool):
    assert is_read_only(server, tool, {})


def test_saving_output_to_a_file_is_writing():
    assert not is_read_only("playwright", "browser_snapshot", {"filename": "page.md"})


@pytest.mark.asyncio
async def test_negated_request_cannot_send_a_message():
    registry = ToolRegistry(embedder=lambda text: [1.0, 0.5])
    send = ToolMetadata(
        name="whatsapp__send_message",
        server="whatsapp",
        tool_name="send_message",
        capability="communication",
        description="Send a WhatsApp message to a person or group",
        input_schema={"type": "object", "properties": {"recipient": {}, "message": {}}},
    )
    registry.register_tool(send)
    execution = SimpleNamespace(execute=AsyncMock())
    gateway = JarvisToolGateway(registry, execution, policy=coding_agent_policy)

    result = await gateway.external_action(
        "don't send a whatsapp message to +911234567890 saying I quit",
        {"recipient": "911234567890", "message": "I quit"},
    )

    assert (result["ok"], result["status"]) == (False, "forbidden")
    execution.execute.assert_not_awaited()


def test_every_gateway_for_coding_agents_has_the_policy():
    from pathlib import Path

    app = Path(__file__).resolve().parent
    for source in ("server.py", "gateway_server.py", "runtime/server.py"):
        text = (app / source).read_text(encoding="utf-8")
        assert text.count("JarvisToolGateway(") == text.count("policy=coding_agent_policy"), source
