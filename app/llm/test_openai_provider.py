"""OpenAI-compatible provider tests, using the real SDK against a local fake server.

The fake server enforces the protocol rules the real API enforces, so a request
that OpenAI would reject fails here too. No key, credit or network is needed.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from app.llm import ProviderError, get_provider, set_model_config
from app.llm import openai as openai_module
from app.llm import config as llm_config
from app.llm.openai import OpenAIProvider, OpenRouterProvider, to_openai_messages


def validate_transcript(messages: list[dict]) -> str | None:
    """Return why the Chat Completions API would reject these messages, if it would."""
    unanswered: list[str] = []
    for message in messages:
        role = message["role"]
        if role == "tool":
            if message.get("tool_call_id") not in unanswered:
                return "tool message does not answer a preceding tool call"
            unanswered.remove(message["tool_call_id"])
            continue
        if unanswered:
            return "tool calls were not all answered"
        for call in message.get("tool_calls") or []:
            if not call.get("id") or call.get("type") != "function":
                return "tool call is missing an id or type"
            if not isinstance(call["function"]["arguments"], str):
                return "tool call arguments must be a JSON string"
            unanswered.append(call["id"])
    return "tool calls were not all answered" if unanswered else None


def sse_chunk(delta: dict | None = None, usage: dict | None = None) -> dict:
    return {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": None}],
        "usage": usage,
    }


class FakeAPI:
    """A tiny Chat Completions server with scripted streaming replies."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.script: list[list[dict]] = []
        self.error: tuple[int, str] | None = None
        self.reject_json_mode = False
        self.reject_tools_with_reasoning = False
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send_json(self, status: int, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._send_json(200, {"object": "list", "data": [{"id": "gpt-6-luna", "object": "model", "created": 0, "owned_by": "x"}]})

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                api.requests.append(request)
                api.headers.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if api.error:
                    return self._send_json(api.error[0], {"error": {"message": api.error[1], "code": api.error[1]}})
                if api.reject_json_mode and "response_format" in request:
                    return self._send_json(400, {"error": {"message": "response_format is not supported"}})
                if (
                    api.reject_tools_with_reasoning
                    and request.get("tools")
                    and request.get("reasoning_effort") != "none"
                ):
                    return self._send_json(400, {"error": {"message": (
                        "Function tools with reasoning_effort are not supported for this model. "
                        "Set reasoning_effort to 'none'."
                    )}})
                problem = validate_transcript(request["messages"])
                if problem:
                    return self._send_json(400, {"error": {"message": problem}})
                if not request.get("stream"):
                    return self._send_json(200, {
                        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
                    })
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in api.script.pop(0):
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def api():
    fake = FakeAPI()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def provider(api, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", api.url)
    return OpenAIProvider()


# --- Transcript conversion --------------------------------------------------------------


def jarvis_turn() -> list[dict]:
    return [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {
            "role": "assistant",
            "tool_calls": [
                {"function": {"name": "a__one", "arguments": {"x": 1}}},
                {"function": {"name": "b__two", "arguments": {}}},
            ],
        },
        {"role": "tool", "content": "first"},
        {"role": "tool", "content": "second"},
    ]


def test_tool_calls_get_matching_ids_and_string_arguments():
    converted = to_openai_messages(jarvis_turn())
    assert validate_transcript(converted) is None
    calls = converted[2]["tool_calls"]
    assert json.loads(calls[0]["function"]["arguments"]) == {"x": 1}
    assert [converted[3]["tool_call_id"], converted[4]["tool_call_id"]] == [calls[0]["id"], calls[1]["id"]]
    assert [converted[3]["content"], converted[4]["content"]] == ["first", "second"]


def test_ids_stay_unique_across_turns():
    converted = to_openai_messages(jarvis_turn() + jarvis_turn()[2:])
    ids = [c["id"] for m in converted for c in m.get("tool_calls") or []]
    assert len(ids) == len(set(ids)) == 4
    assert validate_transcript(converted) is None


def test_restored_history_with_orphan_tool_results_stays_valid():
    # Saved history keeps tool results but not the empty assistant call message.
    converted = to_openai_messages(
        [{"role": "user", "content": "u"}, {"role": "tool", "content": "old result"}, {"role": "assistant", "content": "done"}]
    )
    assert validate_transcript(converted) is None
    assert "old result" in converted[1]["content"]
    assert converted[1]["role"] == "assistant"


def test_unanswered_calls_from_a_cancelled_request_stay_valid():
    converted = to_openai_messages(jarvis_turn()[:4] + [{"role": "user", "content": "next"}])
    assert validate_transcript(converted) is None


def test_empty_assistant_messages_are_dropped():
    converted = to_openai_messages([{"role": "user", "content": "u"}, {"role": "assistant", "content": ""}])
    assert [m["role"] for m in converted] == ["user"]


def test_huge_tool_results_are_capped():
    converted = to_openai_messages(
        [
            {"role": "assistant", "tool_calls": [{"function": {"name": "a", "arguments": {}}}]},
            {"role": "tool", "content": "x" * 500},
        ],
        max_tool_result_chars=100,
    )
    assert len(converted[1]["content"]) < 200
    assert "400 more characters omitted" in converted[1]["content"]


def test_conversion_does_not_change_the_agents_transcript():
    turn = jarvis_turn()
    to_openai_messages(turn)
    assert turn == jarvis_turn()


# --- Tool schemas -----------------------------------------------------------------------


def test_format_tool_keeps_the_full_schema():
    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["mode"],
        "properties": {
            "mode": {"type": "string", "enum": ["fast", "slow"]},
            "opts": {"type": "object", "properties": {"depth": {"type": "integer"}}},
        },
    }
    tool = SimpleNamespace(name="run", description="d", inputSchema=schema)
    spec = OpenAIProvider().format_tool("srv", tool)["function"]
    assert spec["name"] == "srv__run"
    assert spec["parameters"]["properties"]["mode"]["enum"] == ["fast", "slow"]
    assert spec["parameters"]["properties"]["opts"]["properties"]["depth"]["type"] == "integer"
    assert spec["parameters"]["required"] == ["mode"]
    assert "$schema" not in spec["parameters"]


def test_format_tool_with_no_schema_is_a_valid_object():
    tool = SimpleNamespace(name="ping", description=None, inputSchema=None)
    assert OpenAIProvider().format_tool("srv", tool)["function"]["parameters"] == {"type": "object", "properties": {}}


# --- Requests through the real SDK ------------------------------------------------------


def test_streamed_text_and_usage(api, provider):
    api.script = [[
        sse_chunk({"role": "assistant", "content": "Hel"}),
        sse_chunk({"content": "lo"}),
        sse_chunk(None, {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}),
    ]]
    chunks = list(provider.chat(model="gpt-6-luna", messages=[{"role": "user", "content": "hi"}], stream=True))
    assert "".join(c.message.content or "" for c in chunks) == "Hello"
    assert chunks[-1].prompt_eval_count == 20
    assert chunks[-1].eval_count == 5
    assert api.requests[0]["stream_options"] == {"include_usage": True}


def test_streamed_tool_calls_are_assembled(api, provider):
    def call(index, **function):
        entry = {"index": index, "function": function}
        if "name" in function:
            entry.update(id=f"real_{index}", type="function")
        return {"tool_calls": [entry]}

    api.script = [[
        sse_chunk(call(0, name="a__one", arguments="")),
        sse_chunk(call(0, arguments='{"x"')),
        sse_chunk(call(1, name="b__two", arguments="{}")),
        sse_chunk(call(0, arguments=": 1}")),
        sse_chunk(None, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}),
    ]]
    chunks = list(provider.chat(model="m", messages=[{"role": "user", "content": "hi"}], stream=True))
    calls = [c for chunk in chunks for c in chunk.message.tool_calls or []]
    assert [(c.function.name, c.function.arguments) for c in calls] == [("a__one", {"x": 1}), ("b__two", {})]


def test_full_tool_loop_is_accepted_by_the_protocol_check(api, provider):
    # What the agent does: append dict-argument calls and results, then call again.
    api.script = [[sse_chunk({"content": "The answer."})]]
    chunks = list(provider.chat(model="m", messages=jarvis_turn(), stream=True))
    assert "".join(c.message.content or "" for c in chunks) == "The answer."


def test_non_streaming_response_and_json_mode(api, provider):
    response = provider.chat(model="m", messages=[{"role": "user", "content": "json"}], response_format="json")
    assert response.message.content == '{"ok": true}'
    assert (response.prompt_eval_count, response.eval_count) == (11, 3)
    assert api.requests[0]["response_format"] == {"type": "json_object"}


def test_model_without_json_mode_is_retried_without_it(api, provider):
    api.reject_json_mode = True
    response = provider.chat(model="m", messages=[{"role": "user", "content": "x"}], response_format="json")
    assert response.message.content == '{"ok": true}'
    assert "response_format" not in api.requests[-1]


def test_model_refusing_tools_with_reasoning_keeps_its_tools(api, provider, monkeypatch):
    monkeypatch.setattr(openai_module, "_NO_REASONING_WITH_TOOLS", set())
    api.reject_tools_with_reasoning = True
    tool = {"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}
    for _ in range(2):
        api.script.append([sse_chunk({"role": "assistant", "content": "ok"})])
        chunks = list(provider.chat(
            model="m", messages=[{"role": "user", "content": "hi"}], tools=[tool], stream=True,
        ))
        assert "".join(c.message.content or "" for c in chunks) == "ok"
    # First turn learns the rule; the second goes straight through.
    assert len(api.requests) == 3
    assert api.requests[-1]["tools"] and api.requests[-1]["reasoning_effort"] == "none"
    # Requests without tools keep the model's normal reasoning.
    provider.chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert "reasoning_effort" not in api.requests[-1]


def test_used_up_credit_gives_a_clear_error(api, provider):
    api.error = (429, "insufficient_quota")
    with pytest.raises(ProviderError, match="credit is used up"):
        provider.chat(model="m", messages=[{"role": "user", "content": "x"}])


def test_model_without_tool_support_is_flagged(api, provider):
    api.error = (404, "No endpoints found that support tool use")
    with pytest.raises(ProviderError) as caught:
        provider.chat(model="m", messages=[{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert caught.value.supports_tools is False


def test_other_errors_keep_tool_support(api, provider):
    api.error = (401, "invalid api key")
    with pytest.raises(ProviderError) as caught:
        provider.chat(model="m", messages=[{"role": "user", "content": "x"}])
    assert caught.value.supports_tools is True


def test_missing_key_names_the_right_variable():
    with pytest.raises(ProviderError, match="OPENROUTER_API_KEY"):
        OpenRouterProvider().chat(model="m", messages=[])


def test_list_models(api, provider):
    assert provider.list_models() == ["gpt-6-luna"]


# --- Switching providers ----------------------------------------------------------------


def test_openrouter_uses_its_own_key_and_address(api, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", api.url)
    provider = get_provider("openrouter")
    assert provider.name == "openrouter"
    provider.chat(model="openai/gpt-6-luna", messages=[{"role": "user", "content": "x"}])
    assert api.requests[0]["model"] == "openai/gpt-6-luna"
    assert api.headers[0]["auth"] == "Bearer router-key"


def test_openrouter_default_address():
    assert OpenRouterProvider().base_url == "https://openrouter.ai/api/v1"


def test_defaults_use_openai_luna(monkeypatch):
    for field in ("PROVIDER", "MODEL"):
        monkeypatch.delenv(f"JARVIS_WORKER_{field}", raising=False)
    built = llm_config._role_from_env("worker")
    assert (built.provider, built.model) == (llm_config.LLM_PROVIDER, llm_config.LLM_MODEL)
    assert (llm_config.LLM_PROVIDER, llm_config.LLM_MODEL) == ("openai", "gpt-6-luna")


def test_role_environment_overrides_and_selector_inherits_worker(monkeypatch):
    monkeypatch.setenv("JARVIS_WORKER_PROVIDER", "openrouter")
    monkeypatch.setenv("JARVIS_WORKER_MODEL", "vendor/model")
    monkeypatch.delenv("JARVIS_SELECTOR_PROVIDER", raising=False)
    monkeypatch.delenv("JARVIS_SELECTOR_MODEL", raising=False)
    selector = llm_config._role_from_env("selector", "worker")
    assert (selector.provider, selector.model) == ("openrouter", "vendor/model")


def test_set_model_config_saves_and_validates(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_config, "CONFIG_FILE", tmp_path / "llm.json")
    monkeypatch.setattr(llm_config, "_MODEL_CONFIGS", dict(llm_config._MODEL_CONFIGS))
    updated = set_model_config("worker", provider="OpenRouter", model=" vendor/model ")
    assert (updated.provider, updated.model) == ("openrouter", "vendor/model")
    assert json.loads((tmp_path / "llm.json").read_text())["worker"]["provider"] == "openrouter"
    with pytest.raises(ValueError, match="Unsupported provider"):
        set_model_config("worker", provider="nope", model="m")
    with pytest.raises(ValueError, match="Unknown role"):
        set_model_config("nope", provider="openai", model="m")


@pytest.mark.parametrize("name", ["openai", "gpt", "openrouter", "ollama"])
def test_every_listed_provider_can_be_created(name):
    assert get_provider(name).name == {"gpt": "openai"}.get(name, name)


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        get_provider("nope")


def test_long_chats_are_limited_and_keep_the_system_prompt(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_HISTORY_MESSAGES", "4")
    history = [{"role": "system", "content": "s"}]
    for i in range(10):
        history += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
    sent = to_openai_messages(history)
    assert sent[0]["content"] == "s"
    assert [m["content"] for m in sent[1:]] == ["q8", "a8", "q9", "a9"]
    assert validate_transcript(sent) is None


def test_only_older_tool_results_are_shortened(monkeypatch):
    monkeypatch.setenv("JARVIS_MAX_OLD_TOOL_RESULT_CHARS", "10")
    call = {"role": "assistant", "tool_calls": [{"function": {"name": "t", "arguments": {}}}]}
    sent = to_openai_messages([
        {"role": "user", "content": "first"}, call, {"role": "tool", "content": "o" * 50},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "second"}, call, {"role": "tool", "content": "n" * 50},
    ])
    results = [m["content"] for m in sent if m["role"] == "tool"]
    assert "Older result shortened" in results[0] and results[1] == "n" * 50
    assert validate_transcript(sent) is None


def test_rejected_key_gives_a_clear_error_without_echoing_it(api, provider):
    api.error = (401, "Incorrect API key provided: abc123")
    with pytest.raises(ProviderError) as caught:
        provider.chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert "rejected" in str(caught.value) and "abc123" not in str(caught.value)
