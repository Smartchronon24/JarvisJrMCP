"""The worker loop with a scripted model: what the UI and the user end up seeing."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agents import multi_agent, ollama_agent
from app.agents.multi_agent import Router
from app.agents.ollama_agent import JarvisAgent
from app.tools import tool_registry
from app.tools.selector import selector

TOOL = "demo__send"


def text(content):
    return SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None), prompt_eval_count=None, eval_count=None)


def call(name=TOOL):
    tool_call = SimpleNamespace(function=SimpleNamespace(name=name, arguments={"to": "sam"}))
    return SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tool_call]), prompt_eval_count=None, eval_count=None)


class ScriptedProvider:
    name = "openai"

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []

    def format_tool(self, server, tool):
        return {"type": "function", "function": {"name": TOOL}}

    def chat(self, **kwargs):
        self.requests.append(kwargs)
        return iter([self.turns.pop(0)])


@pytest.fixture
def run(monkeypatch):
    def _run(turns, on_event=None):
        provider = ScriptedProvider(turns)
        for module in (ollama_agent, multi_agent):
            monkeypatch.setattr(module, "get_provider", lambda name, p=provider: p)

        async def route(self, *args, **kwargs):
            return {"action": "delegate", "task_type": "t", "capabilities": ["messaging"], "worker_instruction": "Send it."}

        monkeypatch.setattr(Router, "route", route)
        meta = SimpleNamespace(name=TOOL)
        monkeypatch.setattr(tool_registry, "search_tools_by_group", lambda *a, **k: [meta])
        monkeypatch.setattr(selector, "select", lambda *a, **k: [TOOL])

        agent = JarvisAgent()
        agent.clear_conversation()
        agent.tool_map[TOOL] = ("demo", SimpleNamespace(name="send"))
        calls = []

        async def execute(name, args):
            calls.append(name)
            return "sent"

        agent.execute_tool = execute

        async def collect():
            events = []
            async for event in agent.chat_stream("send it to sam", "OFF"):
                events.append(event)
                if on_event:
                    on_event(event, agent)
            return events

        return asyncio.run(collect()), provider, calls, agent

    return _run


def test_tool_nudge_is_not_repeated_after_the_tool_ran(run):
    """The nudge used to stay on, pushing the model to call tools again: a repeated send."""
    _, provider, calls, _ = run([text(""), call(), text("Done.")])
    assert calls == [TOOL]
    after_tool = provider.requests[-1]["messages"]
    assert not any("did not call a tool" in str(m.get("content")) for m in after_tool)


def test_a_question_back_to_the_user_is_shown(run):
    events, _, calls, _ = run([text("Which Sam?"), text("Which Sam do you mean?")])
    assert calls == []
    assert not [e for e in events if e["type"] == "request_error"]
    assert "Which Sam do you mean?" in "".join(e.get("content", "") for e in events if e["type"] == "assistant_delta")


def test_two_blank_replies_are_an_error(run):
    events, *_ = run([text(""), text("")])
    assert [e for e in events if e["type"] == "request_error"]


def test_stop_before_the_tool_runs_prevents_it(run):
    def stop(event, agent):
        if event["type"] == "request_start":
            agent.request_cancel()

    events, provider, calls, _ = run([call(), text("Done.")], on_event=stop)
    assert calls == []
    assert provider.requests == []
    assert events[-1] == {"type": "request_complete", "agent": "jarvis", "cancelled": True}


def test_stop_during_a_reply_is_not_forgotten_at_the_next_model_call(run):
    def stop(event, agent):
        if event["type"] == "tool_call_result":
            agent.request_cancel()

    events, provider, calls, _ = run([call(), text("Done.")], on_event=stop)
    assert calls == [TOOL]
    assert len(provider.requests) == 1
    assert events[-1].get("cancelled") is True


def test_settings_change_reaches_the_fallback_model(run, monkeypatch):
    _, _, _, agent = run([text("x"), text("y")])
    monkeypatch.setattr(ollama_agent, "get_model_config", lambda role: SimpleNamespace(provider="openai", model="new-model"))
    agent.conversation.clear()
    agent.conversation.append({"role": "system", "content": "s"})

    async def drain():
        async for _ in agent.chat_stream("hello", "OFF"):
            break

    asyncio.run(drain())
    assert agent.model == "new-model"


def test_mcp_switched_off_stays_off_after_a_restart(run, monkeypatch):
    _, _, _, agent = run([text("x"), text("y")])
    agent.set_mcp_enabled("whatsapp", False)
    assert JarvisAgent()._disabled_mcps() == {"whatsapp"}
    agent.set_mcp_enabled("whatsapp", True)
    assert JarvisAgent()._disabled_mcps() == set()


def test_saved_chat_uses_the_current_system_prompt(run):
    _, _, _, agent = run([text("x"), text("y")])
    assert agent.conversation[0]["content"] == ollama_agent.SYSTEM_PROMPT
