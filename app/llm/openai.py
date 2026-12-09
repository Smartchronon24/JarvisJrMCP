"""Providers for any service that speaks the OpenAI Chat Completions API.

The agents keep a provider-neutral transcript: tool calls carry no ids and their
arguments are dicts. ``to_openai_messages`` converts that transcript at this
boundary, so adding a compatible service only needs a small subclass below.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Iterable

from openai import OpenAI, OpenAIError

from app.llm.base import ChatFunction, ChatMessage, ChatResponse, ChatToolCall, ProviderError
from app.llm.credentials import get_provider_api_key

logger = logging.getLogger("jarvis.llm.openai")

REQUEST_TIMEOUT_SECONDS = float(os.environ.get("JARVIS_LLM_TIMEOUT", "120"))
MAX_TOOL_RESULT_CHARS = int(os.environ.get("JARVIS_MAX_TOOL_RESULT_CHARS", "20000"))

_NO_TOOL_SUPPORT_PHRASES = (
    "does not support tools",
    "support tool use",
    "tools is not supported",
)


def _cap_tool_result(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n\n[Tool result truncated: {omitted} more characters omitted.]"


def _limit_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep what is resent on every call bounded, so long chats don't grow in cost forever.

    The whole chat stays saved and visible; this only limits what the model is sent.
    """
    limit = int(os.environ.get("JARVIS_MAX_HISTORY_MESSAGES", "60"))
    if len(messages) > limit + 1:
        head = messages[:1] if messages[0].get("role") == "system" else []
        messages = head + messages[-limit:]
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
    old_limit = int(os.environ.get("JARVIS_MAX_OLD_TOOL_RESULT_CHARS", "4000"))
    limited = []
    for index, message in enumerate(messages):
        content = message.get("content")
        if index < last_user and message.get("role") == "tool" and isinstance(content, str) and len(content) > old_limit:
            message = {**message, "content": content[:old_limit] + "\n[Older result shortened.]"}
        limited.append(message)
    return limited


def to_openai_messages(
    messages: Iterable[dict[str, Any]],
    *,
    max_tool_result_chars: int = MAX_TOOL_RESULT_CHARS,
) -> list[dict[str, Any]]:
    """Convert a Jarvis transcript into a valid Chat Completions message list.

    Jarvis appends tool results in the order the calls were made, so ids are
    assigned here and matched by position. Saved history stores tool results
    without the calls that produced them; those become plain context, because
    the API rejects a tool message that does not answer a call.
    """
    messages = _limit_history(list(messages))
    converted: list[dict[str, Any]] = []
    unanswered: list[str] = []
    next_id = 0

    def flush_unanswered() -> None:
        # A cancelled request can leave calls without results, which the API also rejects.
        for call_id in unanswered:
            converted.append(
                {"role": "tool", "tool_call_id": call_id, "content": "[No result was recorded.]"}
            )
        unanswered.clear()

    for message in messages:
        role = message.get("role", "user")
        content = message.get("content")

        if role == "tool":
            text = _cap_tool_result("" if content is None else str(content), max_tool_result_chars)
            if unanswered:
                converted.append(
                    {"role": "tool", "tool_call_id": unanswered.pop(0), "content": text}
                )
            else:
                converted.append({"role": "assistant", "content": f"[Earlier tool result]\n{text}"})
            continue

        flush_unanswered()

        tool_calls = message.get("tool_calls") if role == "assistant" else None
        if tool_calls:
            calls = []
            for call in tool_calls:
                function = call.get("function", {})
                arguments = function.get("arguments")
                call_id = call.get("id") or f"call_{next_id}"
                next_id += 1
                calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": function.get("name", ""),
                            "arguments": arguments
                            if isinstance(arguments, str)
                            else json.dumps(arguments or {}),
                        },
                    }
                )
                unanswered.append(call_id)
            converted.append({"role": "assistant", "content": content or None, "tool_calls": calls})
        elif role == "assistant" and not content:
            continue
        else:
            converted.append({"role": role, "content": "" if content is None else content})

    flush_unanswered()
    return converted


def _parse_arguments(raw: str | None, tool_name: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        logger.warning("Model sent invalid JSON arguments for tool '%s'.", tool_name)
        return {}
    return parsed if isinstance(parsed, dict) else {}


# Models seen to refuse tools with reasoning on, so later requests skip the failed attempt.
_NO_REASONING_WITH_TOOLS: set[str] = set()


class OpenAICompatibleProvider:
    """Chat Completions client. Subclasses name the service and where it lives."""

    name = "openai"
    default_base_url: str | None = None
    base_url_env: str | None = None

    def __init__(self) -> None:
        self._client: OpenAI | None = None
        self._client_key: tuple[str, str | None] | None = None

    @property
    def base_url(self) -> str | None:
        configured = os.environ.get(self.base_url_env) if self.base_url_env else None
        return configured or self.default_base_url

    def _get_client(self) -> OpenAI:
        api_key = get_provider_api_key(self.name)
        if not api_key:
            raise ProviderError(
                f"{self.name.upper()}_API_KEY is not set. Add it to .env or enter it in Settings."
            )
        client_key = (api_key, self.base_url)
        if self._client is None or self._client_key != client_key:
            self._client = OpenAI(
                api_key=api_key,
                base_url=self.base_url,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            self._client_key = client_key
        return self._client

    def format_tool(self, server_name: str, mcp_tool: Any) -> dict[str, Any]:
        input_schema = (
            getattr(mcp_tool, "input_schema", None)
            or getattr(mcp_tool, "inputSchema", None)
            or {}
        )
        # Keep the whole schema: enums and nested objects tell the model what is valid.
        parameters = {key: value for key, value in input_schema.items() if key != "$schema"}
        parameters.setdefault("type", "object")
        parameters.setdefault("properties", {})
        return {
            "type": "function",
            "function": {
                "name": f"{server_name}__{mcp_tool.name}",
                "description": mcp_tool.description or "",
                "parameters": parameters,
            },
        }

    def _provider_error(self, exc: Exception) -> ProviderError:
        message = str(exc)
        lowered = message.lower()
        if "insufficient_quota" in lowered or "insufficient credits" in lowered:
            message = f"{self.name}: the API credit is used up. Add credit or switch provider. ({message})"
        elif "invalid_api_key" in lowered or "incorrect api key" in lowered:
            message = f"{self.name}: the API key was rejected. Check it in Settings or .env."
        elif "model_not_found" in lowered:
            message = f"{self.name}: this account can't use that model. Choose another in Settings."
        return ProviderError(
            message,
            supports_tools=not any(phrase in lowered for phrase in _NO_TOOL_SUPPORT_PHRASES),
        )

    def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        stream: bool = False,
        response_format: str | None = None,
    ) -> Any | Iterable[Any]:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": to_openai_messages(messages),
            "stream": stream,
        }
        if tools:
            kwargs["tools"] = tools
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        if response_format == "json":
            kwargs["response_format"] = {"type": "json_object"}

        try:
            client = self._get_client()
            if tools and model in _NO_REASONING_WITH_TOOLS:
                kwargs["reasoning_effort"] = "none"
            # Each adjustment below can apply once, so a request has at most two retries.
            for attempts_left in (2, 1, 0):
                try:
                    response = client.chat.completions.create(**kwargs)
                    break
                except OpenAIError as exc:
                    if not attempts_left or not self._adapt_request(kwargs, str(exc), model):
                        raise
        except ProviderError:
            raise
        except Exception as exc:
            raise self._provider_error(exc) from exc

        return self._stream_generator(response) if stream else self._parse_response(response)

    @staticmethod
    def _adapt_request(kwargs: dict[str, Any], error: str, model: str) -> bool:
        """Change the request to suit what this model just said it can't do."""
        # Some reasoning models refuse function tools on this endpoint unless reasoning is off.
        if kwargs.get("tools") and "reasoning_effort" in error and "reasoning_effort" not in kwargs:
            _NO_REASONING_WITH_TOOLS.add(model)
            kwargs["reasoning_effort"] = "none"
            return True
        # Not every model on a routing service accepts JSON mode; the callers
        # parse the text themselves, so the request still works without it.
        if "response_format" in kwargs and "response_format" in error:
            del kwargs["response_format"]
            return True
        return False

    def _stream_generator(self, response: Iterable[Any]) -> Iterable[ChatResponse]:
        pending_calls: dict[int, dict[str, str]] = {}
        prompt_tokens = completion_tokens = None
        try:
            for chunk in response:
                usage = getattr(chunk, "usage", None)
                if usage:
                    prompt_tokens = usage.prompt_tokens
                    completion_tokens = usage.completion_tokens
                # The final usage chunk, and some routed models' keep-alives, have no choices.
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                for call in delta.tool_calls or []:
                    entry = pending_calls.setdefault(call.index, {"name": "", "arguments": ""})
                    if call.function and call.function.name:
                        entry["name"] += call.function.name
                    if call.function and call.function.arguments:
                        entry["arguments"] += call.function.arguments
                if delta.content:
                    yield ChatResponse(message=ChatMessage(content=delta.content))
        except Exception as exc:
            raise self._provider_error(exc) from exc

        tool_calls = [
            ChatToolCall(
                function=ChatFunction(
                    name=entry["name"],
                    arguments=_parse_arguments(entry["arguments"], entry["name"]),
                )
            )
            for _, entry in sorted(pending_calls.items())
        ]
        yield ChatResponse(
            message=ChatMessage(tool_calls=tool_calls or None),
            prompt_eval_count=prompt_tokens,
            eval_count=completion_tokens,
        )

    def _parse_response(self, response: Any) -> ChatResponse:
        if not response.choices:
            raise ProviderError(f"{self.name}: the response contained no choices.")
        message = response.choices[0].message
        tool_calls = [
            ChatToolCall(
                function=ChatFunction(
                    name=call.function.name,
                    arguments=_parse_arguments(call.function.arguments, call.function.name),
                )
            )
            for call in message.tool_calls or []
        ]
        usage = response.usage
        return ChatResponse(
            message=ChatMessage(content=message.content, tool_calls=tool_calls or None),
            prompt_eval_count=usage.prompt_tokens if usage else None,
            eval_count=usage.completion_tokens if usage else None,
        )

    def list_models(self) -> list[str]:
        try:
            return [model.id for model in self._get_client().models.list().data]
        except ProviderError:
            raise
        except Exception as exc:
            raise self._provider_error(exc) from exc


class OpenAIProvider(OpenAICompatibleProvider):
    name = "openai"
    base_url_env = "OPENAI_BASE_URL"


class OpenRouterProvider(OpenAICompatibleProvider):
    """Any model from any vendor; model ids look like ``openai/gpt-6-luna``."""

    name = "openrouter"
    default_base_url = "https://openrouter.ai/api/v1"
    base_url_env = "OPENROUTER_BASE_URL"
