"""The worker loop with a scripted model: what the UI and the user end up seeing."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agents import multi_agent, ollama_agent
from app.agents.multi_agent import Router
from app.agents.ollama_agent import JarvisAgent
from app.bookkeeping.service import bookkeeping_service
from app.tools import tool_registry
from app.tools.execution import ExecutionResult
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
    def _run(turns, on_event=None, approval=False, allowed=TOOL, tool_result=None):
        provider = ScriptedProvider(turns)
        for module in (ollama_agent, multi_agent):
            monkeypatch.setattr(module, "get_provider", lambda name, p=provider: p)

        async def route(self, *args, **kwargs):
            return {"action": "delegate", "task_type": "t", "capabilities": ["messaging"], "worker_instruction": "Send it."}

        monkeypatch.setattr(Router, "route", route)
        meta = SimpleNamespace(name=allowed)
        monkeypatch.setattr(tool_registry, "search_tools_by_group", lambda *a, **k: [meta])
        monkeypatch.setattr(selector, "select", lambda *a, **k: [allowed])

        agent = JarvisAgent(tool_approval_mode="manual" if approval else "auto")
        agent.clear_conversation()
        agent.tool_map[allowed] = ("demo", SimpleNamespace(name="send"))
        calls = []

        async def execute(name, args):
            calls.append(name)
            if tool_result is not None:
                return tool_result(name, args)
            return ExecutionResult(status="success", content="sent", metadata={"duration_ms": 5})

        agent.execute_tool_result = execute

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


# ---------------------------------------------------------------------------
# Tool call approval: the web UI asks before every MCP tool runs.
# ---------------------------------------------------------------------------

def answer(approved):
    def on_event(event, agent):
        if event["type"] == "tool_approval_required":
            assert agent.resolve_tool_approval(event["id"], approved)
    return on_event


def types(events):
    return [e["type"] for e in events]


def test_approved_tool_runs_after_the_user_says_yes(run):
    events, _, calls, agent = run([call(), text("Done.")], on_event=answer(True), approval=True)
    assert calls == [TOOL]
    asked = next(e for e in events if e["type"] == "tool_approval_required")
    assert (asked["server"], asked["tool"], asked["arguments"]) == ("demo", "send", {"to": "sam"})
    order = types(events)
    assert order.index("tool_approval_required") < order.index("tool_approval_resolved") < order.index("tool_call_start")
    start = next(e for e in events if e["type"] == "tool_call_start")
    assert start["id"] == asked["id"]
    assert agent.pending_tool_approvals() == []


def test_denied_tool_never_runs_and_the_model_is_told(run):
    events, provider, calls, _ = run([call(), text("I did not send it.")], on_event=answer(False), approval=True)
    assert calls == []
    assert "tool_call_start" not in types(events)
    resolved = next(e for e in events if e["type"] == "tool_approval_resolved")
    assert (resolved["approved"], resolved["decision"]) == (False, "denied")
    assert any("[Denied]" in str(m.get("content")) for m in provider.requests[-1]["messages"])
    assert events[-1] == {"type": "request_complete", "agent": "jarvis"}


def test_stop_while_waiting_for_approval_runs_nothing_more(run):
    def stop(event, agent):
        if event["type"] == "tool_approval_required":
            agent.request_cancel()

    events, provider, calls, agent = run([call(), text("Done.")], on_event=stop, approval=True)
    assert calls == []
    assert len(provider.requests) == 1
    resolved = next(e for e in events if e["type"] == "tool_approval_resolved")
    assert resolved["decision"] == "cancelled"
    assert events[-1].get("cancelled") is True
    assert agent.pending_tool_approvals() == []


def test_unanswered_approval_times_out_as_denied(run):
    def shorten(event, agent):
        if event["type"] == "request_start":
            agent.tool_approval_timeout = 0.01

    events, _, calls, _ = run([call(), text("Not sent.")], on_event=shorten, approval=True)
    assert calls == []
    resolved = next(e for e in events if e["type"] == "tool_approval_resolved")
    assert (resolved["approved"], resolved["decision"]) == (False, "timed_out")


def test_each_call_gets_its_own_id_so_an_old_click_cannot_approve_a_new_one(run):
    seen = []

    def approve_and_record(event, agent):
        if event["type"] == "tool_approval_required":
            seen.append(event["id"])
            assert not agent.resolve_tool_approval("exec-stale", True)
            agent.resolve_tool_approval(event["id"], True)

    _, _, calls, _ = run([call(), call(), text("Done.")], on_event=approve_and_record, approval=True)
    assert calls == [TOOL, TOOL]
    assert len(set(seen)) == 2


def test_blocked_tool_is_not_offered_for_approval(run):
    events, _, calls, _ = run([call("other__tool"), text("Done.")], approval=True)
    assert calls == []
    assert "tool_approval_required" not in types(events)
    assert "tool_call_error" in types(events)


def test_without_approval_tools_run_without_asking(run):
    events, _, calls, _ = run([call(), text("Done.")])
    assert calls == [TOOL]
    assert not any(t.startswith("tool_approval") for t in types(events))


def test_auto_mode_runs_tools_without_asking_and_says_so(run):
    events, _, calls, _ = run([call(), text("Done.")])
    assert calls == [TOOL]
    start = next(e for e in events if e["type"] == "tool_call_start")
    assert start["approval"] == "auto"


def test_switching_to_auto_mid_request_lets_the_remaining_calls_run(run):
    asked = []

    def approve_then_switch(event, agent):
        if event["type"] == "tool_approval_required":
            asked.append(event["id"])
            agent.set_tool_approval_mode("auto")
            agent.resolve_tool_approval(event["id"], True)

    events, _, calls, _ = run([call(), call(), text("Done.")], on_event=approve_then_switch, approval=True)
    assert calls == [TOOL, TOOL]
    assert len(asked) == 1
    assert [e["approval"] for e in events if e["type"] == "tool_call_start"] == ["approved", "auto"]


def test_switching_to_manual_mid_request_asks_for_the_next_call(run):
    def switch(event, agent):
        if event["type"] == "tool_call_result":
            agent.set_tool_approval_mode("manual")
        elif event["type"] == "tool_approval_required":
            agent.resolve_tool_approval(event["id"], False)

    events, _, calls, _ = run([call(), call(), text("Done.")], on_event=switch)
    assert calls == [TOOL]
    assert types(events).count("tool_approval_required") == 1


def test_unknown_mode_is_refused(run):
    _, _, _, agent = run([text("x"), text("y")])
    with pytest.raises(ValueError):
        agent.set_tool_approval_mode("yolo")
    assert agent.tool_approval_mode == "auto"


def test_no_model_call_is_made_while_waiting_for_approval(run):
    """Standby: the model is idle, and billing nothing, until the user answers."""
    seen = {}

    def watch(event, agent):
        if event["type"] == "request_start":
            agent.tool_approval_timeout = 0.3
        elif event["type"] == "tool_approval_required":
            seen["before"] = len(agent.provider.requests)
        elif event["type"] == "tool_approval_resolved":
            seen["after"] = len(agent.provider.requests)

    run([call(), text("Not sent.")], on_event=watch, approval=True)
    assert seen["before"] == seen["after"] == 1


def test_fallback_path_asks_too(monkeypatch):
    """When the Router fails, the single-agent path runs tools: it must ask as well."""
    provider = ScriptedProvider([call(), text("I did not send it.")])
    monkeypatch.setattr(ollama_agent, "get_provider", lambda name: provider)
    monkeypatch.setattr(ollama_agent.JarvisAgent, "get_active_tools", lambda self: [{"function": {"name": TOOL}}])
    agent = JarvisAgent(tool_approval_mode="manual")
    agent.clear_conversation()
    calls = []

    async def execute(name, args):
        calls.append(name)
        return ExecutionResult(status="success", content="sent")

    agent.execute_tool_result = execute

    async def collect():
        events = []
        async for event in agent._fallback_stream():
            events.append(event)
            if event["type"] == "tool_approval_required":
                agent.resolve_tool_approval(event["id"], False)
        return events

    events = asyncio.run(collect())
    assert calls == []
    assert "tool_approval_required" in types(events)
    assert "tool_call_start" not in types(events)


# ---------------------------------------------------------------------------
# Bookkeeping: every tool call the model asks for is logged, whatever happens.
# ---------------------------------------------------------------------------

def logged():
    return bookkeeping_service.get_tool_calls()


def test_successful_call_is_logged_with_its_result(run):
    events, *_ = run([call(), text("Done.")])
    [row] = logged()
    assert (row["server"], row["tool"], row["outcome"], row["approval"]) == ("demo", "send", "succeeded", "auto")
    assert json.loads(row["arguments"]) == {"to": "sam"}
    assert (row["detail"], row["result_chars"], row["duration_ms"]) == ("sent", 4, 5)
    assert row["call_id"] == next(e["id"] for e in events if e["type"] == "tool_call_start")


def test_rejected_call_is_logged_with_the_reason_and_wait(run):
    run([call(), text("Not sent.")], on_event=answer(False), approval=True)
    [row] = logged()
    assert (row["outcome"], row["approval"]) == ("rejected", "denied")
    assert row["wait_ms"] is not None and row["duration_ms"] is None


def test_timed_out_and_stopped_calls_are_logged_as_rejected(run):
    def shorten(event, agent):
        if event["type"] == "request_start":
            agent.tool_approval_timeout = 0.01

    run([call(), text("Not sent.")], on_event=shorten, approval=True)

    def stop(event, agent):
        if event["type"] == "tool_approval_required":
            agent.request_cancel()

    run([call(), text("Done.")], on_event=stop, approval=True)
    assert [(r["outcome"], r["approval"]) for r in logged()] == [("rejected", "cancelled"), ("rejected", "timed_out")]


def test_tool_outside_the_snapshot_is_logged_as_blocked(run):
    run([call("other__tool"), text("Done.")], approval=True)
    [row] = logged()
    assert (row["server"], row["tool"], row["outcome"], row["error_type"]) == ("other", "tool", "blocked", "not_allowed")


def test_tool_error_is_failed_in_the_log_and_the_ui(run):
    bad_args = lambda name, args: ExecutionResult.from_error(
        status="invalid_arguments", error_type="invalid_arguments",
        message="[Validation Error] Missing required arguments: ['message']", retryable=False)
    events, provider, *_ = run([call(), text("I could not send it.")], tool_result=bad_args)
    [row] = logged()
    assert (row["outcome"], row["error_type"]) == ("failed", "invalid_arguments")
    assert "Missing required" in row["detail"]
    error = next(e for e in events if e["type"] == "tool_call_error")
    assert "Missing required" in error["error"]
    assert "tool_call_result" not in types(events)
    # The model still hears exactly what went wrong.
    assert any("Missing required" in str(m.get("content")) for m in provider.requests[-1]["messages"])


def test_crashing_tool_is_logged_and_the_request_carries_on(run):
    def crash(name, args):
        raise RuntimeError("MCP server died")

    events, *_ = run([call(), text("It failed.")], tool_result=crash)
    [row] = logged()
    assert (row["outcome"], row["error_type"], row["detail"]) == ("failed", "crashed", "MCP server died")
    assert events[-1] == {"type": "request_complete", "agent": "jarvis"}


def test_junk_output_is_stored_shortened_with_its_real_size(run):
    junk = "\x00garbage" * 10_000
    run([call(), text("Done.")], tool_result=lambda n, a: ExecutionResult(status="success", content=junk))
    [row] = logged()
    assert row["result_chars"] == len(junk)
    assert len(row["detail"]) < 1100 and "more characters not stored" in row["detail"]


def test_credentials_in_arguments_are_not_stored(run):
    secret_call = SimpleNamespace(function=SimpleNamespace(name=TOOL, arguments={"to": "sam", "api_key": "sk-123"}))
    turn = SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[secret_call]),
                           prompt_eval_count=None, eval_count=None)
    run([turn, text("Done.")])
    stored = json.loads(logged()[0]["arguments"])
    assert stored == {"to": "sam", "api_key": "[REDACTED]"}


def test_a_broken_log_never_breaks_the_tool_call(run, monkeypatch):
    def broken(**kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(bookkeeping_service, "record_tool_call", broken)
    events, _, calls, _ = run([call(), text("Done.")])
    assert calls == [TOOL]
    assert "tool_call_result" in types(events)


def test_summary_counts_each_outcome_per_tool(run):
    run([call(), text("Done.")])
    run([call(), text("No.")], on_event=answer(False), approval=True)
    summary = bookkeeping_service.get_tool_call_summary()
    assert summary["totals"] == {"succeeded": 1, "rejected": 1, "failed": 0, "blocked": 0}
    [tool] = summary["tools"]
    assert (tool["tool"], tool["calls"], tool["succeeded"], tool["rejected"]) == ("send", 2, 1, 1)
