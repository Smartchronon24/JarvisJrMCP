"""A provider stream can fail after it starts. The agent must report that, not crash."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agents import multi_agent, ollama_agent
from app.agents.multi_agent import Router
from app.agents.ollama_agent import JarvisAgent
from app.llm import ProviderError


class BrokenStreamProvider:
    """Sends one piece of text, then fails the way a dropped stream does."""

    name = "openai"

    def format_tool(self, server_name, tool):
        return {}

    def chat(self, **kwargs):
        def stream():
            yield SimpleNamespace(
                message=SimpleNamespace(content="Partial", tool_calls=None),
                prompt_eval_count=None,
                eval_count=None,
            )
            raise ProviderError("upstream failed mid-stream")

        return stream()


@pytest.fixture
def agent(monkeypatch):
    provider = BrokenStreamProvider()
    monkeypatch.setattr(ollama_agent, "get_provider", lambda name: provider)
    monkeypatch.setattr(multi_agent, "get_provider", lambda name: provider)
    return JarvisAgent()


async def collect(events) -> list[dict]:
    return [event async for event in events]


def test_fallback_stream_reports_the_error_and_closes_the_reply(agent):
    events = asyncio.run(collect(agent._fallback_stream()))
    assert [event["type"] for event in events] == [
        "assistant_start",
        "assistant_delta",
        "assistant_complete",
        "request_error",
    ]
    assert "upstream failed" in events[-1]["error"]


def test_worker_stream_reports_the_error(agent, monkeypatch):
    async def route(self, *args, **kwargs):
        return {
            "action": "delegate",
            "task_type": "general_chat",
            "capabilities": [],
            "worker_instruction": "Say something.",
        }

    monkeypatch.setattr(Router, "route", route)
    events = asyncio.run(collect(agent.chat_stream("say something", "OFF")))
    assert events[-1]["type"] == "request_error"
    assert "upstream failed" in events[-1]["error"]


def test_partial_reply_is_not_saved_as_an_answer(agent):
    agent.conversation.append({"role": "user", "content": "hello"})
    before = len(agent.conversation)
    asyncio.run(collect(agent._fallback_stream()))
    assert len(agent.conversation) == before


def test_terminal_chat_returns_empty_instead_of_crashing(agent):
    assert asyncio.run(agent.chat("hello")) == ""
