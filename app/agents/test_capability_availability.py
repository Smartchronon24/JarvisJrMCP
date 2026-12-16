"""A server switched off in Settings must be invisible to every agent layer."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agents import multi_agent, ollama_agent
from app.agents.multi_agent import CAPABILITY_REGISTRY, Router, validate_decision
from app.agents.ollama_agent import JarvisAgent
from app.tools import tool_registry
from jarvismcp.catalog.registry import ToolRegistry
from jarvismcp.retrieval.semantic import ToolEmbedder


OFF = "switched off by the user in Settings"


def _decision(**overrides) -> dict:
    return {
        "action": "delegate",
        "response": "",
        "task_type": "messaging_task",
        "capabilities": ["messaging"],
        "worker_instruction": "Read my WhatsApp messages.",
        "reason": "test",
        **overrides,
    }


def _agent(connected: list[str], enabled: list[str], failed: dict[str, str] | None = None) -> JarvisAgent:
    agent = JarvisAgent()
    agent.sessions = {name: object() for name in connected}
    agent.enabled_mcps = set(enabled)
    agent.failed_servers = dict(failed or {})
    return agent


def test_switched_off_and_missing_servers_make_their_capability_unavailable():
    agent = _agent(
        connected=["whatsapp", "exa", "memory"],
        enabled=["exa", "memory"],
        failed={"playwright": "boom"},
    )
    unavailable = agent.unavailable_capabilities()
    assert unavailable["messaging"] == OFF
    assert unavailable["browser_automation"] == "its MCP server failed to start"
    assert unavailable["terminal"] == "no MCP server for it is connected"
    assert "web_research" not in unavailable
    assert "memory" not in unavailable


def test_one_enabled_server_keeps_a_shared_capability_available():
    agent = _agent(connected=["exa", "tavily"], enabled=["tavily"])
    assert "web_research" not in agent.unavailable_capabilities()


def test_router_prompt_hides_an_unavailable_capability():
    prompt = Router(model="test")._build_system_prompt({"messaging": OFF})
    available = prompt.split("Available Capabilities:")[1].split("Unavailable Capabilities (")[0]
    assert "- messaging:" not in available
    assert "- web_research:" in available
    assert f"- messaging: {OFF}" in prompt
    assert "Settings > Capabilities" in prompt


def test_router_prompt_without_unavailable_capabilities_is_unchanged_in_shape():
    prompt = Router(model="test")._build_system_prompt()
    assert "Unavailable Capabilities (never select these)" not in prompt
    for capability in CAPABILITY_REGISTRY:
        assert f"- {capability}:" in prompt


def test_validator_strips_an_unavailable_capability_and_records_it():
    decision = validate_decision(
        _decision(capabilities=["messaging", "web_research"]), {"messaging": OFF}
    )
    assert decision["capabilities"] == ["web_research"]
    assert decision["unavailable_capabilities"] == ["messaging"]


def test_intent_check_does_not_force_a_switched_off_capability_back_in():
    answer = _decision(action="respond", response="WhatsApp is switched off.", capabilities=[])
    decision = Router._enforce_capability_intent(
        answer, "read my recent WhatsApp messages", {"messaging": OFF}
    )
    assert decision["action"] == "respond"
    assert decision["response"] == "WhatsApp is switched off."


@pytest.fixture
def orchestrate(monkeypatch):
    """Run chat_stream with a Router that picks `capabilities`; nothing else is a real model."""

    def _run(capabilities: list[str], agent: JarvisAgent):
        model_calls = []

        class Provider:
            name = "openai"

            def format_tool(self, server, tool):
                return {"type": "function", "function": {"name": f"{server}__{tool.name}"}}

            def chat(self, **kwargs):
                model_calls.append(kwargs)
                message = SimpleNamespace(content="Done what I could.", tool_calls=None)
                return iter([SimpleNamespace(message=message, prompt_eval_count=None, eval_count=None)])

        provider = Provider()
        for module in (ollama_agent, multi_agent):
            monkeypatch.setattr(module, "get_provider", lambda name, p=provider: p)
        seen = {}

        async def route(self, message, context, planner=None, unavailable_capabilities=None):
            seen["unavailable"] = unavailable_capabilities
            return validate_decision(_decision(capabilities=capabilities), unavailable_capabilities)

        monkeypatch.setattr(Router, "route", route)
        monkeypatch.setattr(tool_registry, "search_tools_by_group", lambda *a, **k: [])
        monkeypatch.setattr(tool_registry, "get_tools", lambda *a, **k: [])
        agent.clear_conversation()

        async def collect():
            return [event async for event in agent.chat_stream("read my whatsapp", "OFF")]

        return asyncio.run(collect()), model_calls, seen

    return _run


def test_a_request_for_a_switched_off_capability_is_answered_without_a_worker(orchestrate):
    agent = _agent(connected=["whatsapp", "exa"], enabled=["exa"])
    events, model_calls, seen = orchestrate(["messaging"], agent)

    assert seen["unavailable"]["messaging"] == OFF
    assert model_calls == []  # no Worker turn: it would have no tools and might pretend
    answer = "".join(e.get("content", "") for e in events if e["type"] == "assistant_delta")
    assert "messaging" in answer and "Settings > Capabilities" in answer
    assert events[-1]["type"] == "request_complete"


def test_the_worker_is_told_which_part_it_cannot_do(orchestrate):
    agent = _agent(connected=["whatsapp", "exa"], enabled=["exa"])
    _, model_calls, _ = orchestrate(["messaging", "web_research"], agent)

    system = model_calls[0]["messages"][0]["content"]
    assert "Unavailable for this task" in system
    assert "messaging" in system


class _Tool:
    def __init__(self, name):
        self.name = name
        self.description = f"{name} tool"
        self.inputSchema = {"type": "object", "properties": {}}


class _NoEmbeddings(ToolEmbedder):
    model_name = "down"

    def embed_documents(self, texts):
        raise ConnectionError("offline")

    def embed_query(self, text):
        raise ConnectionError("offline")


def test_a_switched_off_server_drops_out_of_every_registry_lookup():
    registry = ToolRegistry(embedder=_NoEmbeddings())
    registry.register_mcp_tools(
        [("whatsapp", _Tool("send_message")), ("exa", _Tool("web_search"))], available=True
    )
    registry.set_server_enabled("whatsapp", False)

    # The agent always asks for enabled tools; these are the lookups it uses.
    assert {t.server for t in registry.get_tools(enabled_only=True)} == {"exa"}
    assert {t.server for t in registry.create_snapshot().tools} == {"exa"}
    assert all(t.server != "whatsapp" for t in registry.search_tools("send a whatsapp message"))
    assert all(
        t.server != "whatsapp"
        for t in registry.search_tools_by_group("send a whatsapp message", [["whatsapp"], ["exa"]])
    )

    registry.set_server_enabled("whatsapp", True)
    assert {t.server for t in registry.get_tools(enabled_only=True)} == {"exa", "whatsapp"}
