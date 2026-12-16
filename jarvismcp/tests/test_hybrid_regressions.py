"""Regression tests for hybrid retrieval integration fixes. All run offline."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from jarvismcp.catalog.models import ToolMetadata
from jarvismcp.catalog.registry import ToolRegistry
from jarvismcp.retrieval.discovery import DiscoveryRequest
from jarvismcp.retrieval.semantic import (
    CallableEmbedder,
    OllamaEmbedder,
    ToolEmbedder,
    build_semantic_profile,
)
from jarvismcp.retrieval import semantic
from jarvismcp.retrieval.discovery import _analyze_query_intents
from jarvismcp.retrieval.selector import DeterministicToolSelector, LLMToolSelector


def tool(name: str, capability: str, description: str, *params: str) -> ToolMetadata:
    server, raw = name.split("__", 1)
    return ToolMetadata(
        name=name,
        server=server,
        tool_name=raw,
        capability=capability,
        description=description,
        input_schema={"type": "object", "properties": {p: {"type": "string"} for p in params}},
    )


CATALOG = [
    tool("playwright__browser_navigate", "browser", "Navigate to a URL", "url"),
    tool("terminal__type", "terminal", "Type a command into a terminal session", "text"),
    tool("firecrawl__firecrawl_scrape", "web_research", "Scrape content from a URL", "url"),
    tool("tavily__tavily_search", "web_research", "Search the web for real-time information", "query"),
    tool("whatsapp__send_message", "communication", "Send a WhatsApp message.", "recipient", "message"),
    tool("whatsapp__list_messages", "communication", "Get WhatsApp messages.", "query"),
    tool("filesystem__list_directory", "filesystem", "List directory contents", "path"),
    tool("memory__search_nodes", "memory", "Search the knowledge graph", "query"),
]


class AlwaysDown(ToolEmbedder):
    model_name = "down"

    def embed_documents(self, texts):
        raise ConnectionError("down")

    def embed_query(self, text):
        raise ConnectionError("down")


@pytest.fixture
def deterministic_registry() -> ToolRegistry:
    registry = ToolRegistry(embedder=AlwaysDown())
    registry.register_tools(CATALOG)
    return registry


def names(registry: ToolRegistry, query: str) -> list[str]:
    return [m.name for m in registry.discover(DiscoveryRequest(query=query)).candidates]


# --- Requests that must keep working while embeddings are unavailable -------------------


@pytest.mark.parametrize(
    "query, expected",
    [
        ("open youtube", "playwright__browser_navigate"),
        ("open the website example.com", "playwright__browser_navigate"),
        ("go to example.com", "playwright__browser_navigate"),
        ("run the tests", "terminal__type"),
        ("scrape example.com", "firecrawl__firecrawl_scrape"),
        ("what did alex say yesterday", "whatsapp__list_messages"),
    ],
)
def test_deterministic_leg_finds_tool_without_embeddings(deterministic_registry, query, expected):
    assert expected in names(deterministic_registry, query)


def test_gateway_style_selection_still_opens_a_site(deterministic_registry):
    candidates = deterministic_registry.discover(DiscoveryRequest(query="open youtube")).candidates
    selected = DeterministicToolSelector().select("open youtube", candidates, max_tools=1)
    assert selected == ["playwright__browser_navigate"]


# --- Intent signals ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "summarize this blog post",
        "extract text from this page",
        "post office opening hours",
        "text file encoding help",
        "share my screen settings",
    ],
)
def test_non_sending_phrases_are_not_outbound_messages(query):
    assert _analyze_query_intents(query).outbound_message is False


@pytest.mark.parametrize(
    "query",
    [
        "text sam that I'm running late",
        "send hello to mom",
        "summarize it and post the result in the group",
        "share this with priya",
        "please ping the team",
    ],
)
def test_sending_phrases_are_outbound_messages(query):
    assert _analyze_query_intents(query).outbound_message is True


def test_blog_post_does_not_offer_the_send_tool(deterministic_registry):
    assert "whatsapp__send_message" not in names(deterministic_registry, "summarize this blog post")


def test_current_directory_is_not_web_research():
    signals = _analyze_query_intents("list files in the current directory")
    assert signals.web_research is False
    assert signals.local_file is True


def test_current_events_are_web_research():
    assert _analyze_query_intents("what are the current events in chennai").web_research is True


def test_schedule_today_is_not_web_research():
    assert _analyze_query_intents("what's on my schedule today").web_research is False


def test_number_of_files_does_not_target_a_contact():
    assert _analyze_query_intents("number of files in the folder").contact_target is False


def test_what_did_i_tell_you_is_not_reading_messages():
    assert _analyze_query_intents("what did i tell you about coffee").read_messages is False


# --- Tool facets ------------------------------------------------------------------------


def test_transcribing_audio_is_not_sending_audio():
    profile = build_semantic_profile(
        tool("media__get_audio_transcript", "general", "Transcribe an audio file.", "path")
    )
    assert "send_audio" not in profile.action_facets


def test_sending_audio_is_still_recognised():
    profile = build_semantic_profile(
        tool("whatsapp__send_audio_message", "communication", "Send an audio file.", "recipient")
    )
    assert "send_audio" in profile.action_facets


def test_web_contents_reader_is_a_url_extractor():
    profile = build_semantic_profile(
        tool("exa__get_contents", "web_research", "Get contents of pages.", "ids")
    )
    assert "extract_url_content" in profile.action_facets


def test_filesystem_contents_reader_is_not_a_url_extractor():
    profile = build_semantic_profile(
        tool("filesystem__get_file_contents", "filesystem", "Read a local file.", "path")
    )
    assert "extract_url_content" not in profile.action_facets


# --- Selector fallback ------------------------------------------------------------------


def test_llm_failure_keeps_semantic_only_candidates(monkeypatch):
    llm = LLMToolSelector()
    monkeypatch.setattr(llm, "_select_via_llm", MagicMock(side_effect=ConnectionError("down")))
    semantic_hit = tool("calendar__create_event", "general", "Create a calendar entry.", "title")
    keyword_hit = tool("tavily__tavily_search", "web_research", "Search the web.", "query")
    selected = llm.select("pencil in lunch and search for a venue", [semantic_hit, keyword_hit])
    assert "calendar__create_event" in selected
    assert "tavily__tavily_search" in selected


def test_llm_success_is_not_widened(monkeypatch):
    llm = LLMToolSelector()
    monkeypatch.setattr(llm, "_select_via_llm", lambda *a: ["calendar__create_event"])
    candidates = [
        tool("calendar__create_event", "general", "Create a calendar entry.", "title"),
        tool("tavily__tavily_search", "web_research", "Search the web.", "query"),
    ]
    assert llm.select("pencil in lunch", candidates) == ["calendar__create_event"]


def test_fallback_respects_the_tool_limit(monkeypatch):
    llm = LLMToolSelector()
    monkeypatch.setattr(llm, "_select_via_llm", lambda *a: None)
    candidates = [tool(f"s__t{i}", "general", "something") for i in range(5)]
    assert len(llm.select("anything", candidates, max_tools=1)) == 1


# --- Embedding outages ------------------------------------------------------------------


def failing_client() -> MagicMock:
    client = MagicMock()
    client.embed.side_effect = ConnectionError("refused")
    return client


def test_outage_stops_repeat_calls_and_keeps_search_working(caplog):
    client = failing_client()
    registry = ToolRegistry(embedder=OllamaEmbedder(client=client))
    with caplog.at_level(logging.WARNING, logger="jarvis.tool_semantic"):
        registry.register_tools(CATALOG)
        first = registry.search_tools("open youtube")
        registry.search_tools("run the tests")
    assert client.embed.call_count == 1
    assert "playwright__browser_navigate" in [m.name for m in first]
    warnings = [r for r in caplog.records if "unavailable" in r.getMessage()]
    assert len(warnings) == 1, "an outage should be logged visibly, and only once"


def test_tools_are_indexed_after_recovery(monkeypatch):
    client = failing_client()
    registry = ToolRegistry(embedder=OllamaEmbedder(client=client))
    registry.register_tools(CATALOG[:2])
    assert registry.semantic_index.indexed_tool_names == set()

    client.embed.side_effect = lambda model, input, **kw: SimpleNamespace(
        embeddings=[[1.0, 0.0] for _ in (input if isinstance(input, list) else [input])]
    )
    registry.search_tools("still in cooldown")
    assert registry.semantic_index.indexed_tool_names == set()

    semantic._embedding_outages.clear()
    registry.search_tools("after cooldown")
    assert registry.semantic_index.indexed_tool_names == {m.name for m in CATALOG[:2]}


def test_default_client_is_time_limited(monkeypatch):
    seen = {}

    class Recording:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def embed(self, **kwargs):
            return SimpleNamespace(embeddings=[[1.0]])

    monkeypatch.setattr("ollama.Client", Recording)
    OllamaEmbedder().embed_query("hi")
    assert seen["timeout"] == semantic.EMBEDDING_TIMEOUT_SECONDS


def test_qdrant_failure_does_not_break_registration_or_search():
    client = MagicMock()
    client.collection_exists.side_effect = RuntimeError("qdrant down")
    registry = ToolRegistry(embedder=CallableEmbedder(lambda s: [1.0, 0.0]), qdrant_client=client)
    registry.register_tools(CATALOG)
    registry.set_server_enabled("whatsapp", False)
    registry.unregister_tool("terminal__type")
    assert "playwright__browser_navigate" in [m.name for m in registry.search_tools("open youtube")]


# --- Persistent index -------------------------------------------------------------------


def test_stale_tools_do_not_crowd_out_real_results(tmp_path):
    vector = lambda text: [1.0, 0.0] if ("ghost" in text or "alpha" in text) else [0.9, 0.1]

    first = ToolRegistry(embedder=CallableEmbedder(vector), qdrant_path=tmp_path)
    first.register_tools(
        [tool(f"s__ghost{i}", "general", "alpha ghost") for i in range(5)]
        + [tool("s__real", "general", "real")]
    )
    first.semantic_index.client.close()

    second = ToolRegistry(embedder=CallableEmbedder(vector), qdrant_path=tmp_path)
    second.register_tools([tool("s__real", "general", "real")])
    hits = second.semantic_index.search(second, DiscoveryRequest(query="alpha"), limit=5)
    second.semantic_index.client.close()
    assert [meta.name for meta, _ in hits] == ["s__real"]


# --- Batch registration -----------------------------------------------------------------


def test_batch_registration_skips_invalid_tools_and_keeps_the_rest():
    registry = ToolRegistry(embedder=CallableEmbedder(lambda s: [1.0, 0.0]))
    metas = registry.register_mcp_tools(
        [
            ("s", SimpleNamespace(name="  ", description="", inputSchema={})),
            ("s", SimpleNamespace(name="bad_schema", description="", inputSchema="oops")),
            ("s", SimpleNamespace(name="good", description="fine", inputSchema={})),
        ]
    )
    assert [m.name for m in metas] == ["s__good"]
    assert registry.get_tool("s__good") is not None
    assert len(registry) == 1


@pytest.mark.parametrize("raw, expected", [
    ('{"tools": ["a__x", "made_up"]}', ["a__x"]),
    ('{"tools": []}', []),
    ('["a__x"]', ["a__x"]),
    ('Sure: ["b__y"] is the one.', ["b__y"]),
    ('{"tool_names": ["b__y"]}', ["b__y"]),
    # JSON mode makes some models put the names in the keys. That is not "no tools".
    ('{"a__x": []}', ["a__x"]),
    ('{"a__x": {}, "b__y": {}}', ["a__x", "b__y"]),
    ('{}', None),
    ('no idea', None),
])
def test_selector_reply_shapes(raw, expected):
    from jarvismcp.retrieval.selector import _parse_llm_selection
    assert _parse_llm_selection(raw, {"a__x", "b__y"}) == expected


def test_selected_tool_brings_its_prerequisite_when_it_is_a_candidate():
    from jarvismcp.retrieval.selector import _with_prerequisites
    valid = {"memory__add_observations", "memory__create_entities"}
    assert _with_prerequisites(["memory__add_observations"], valid) == [
        "memory__add_observations", "memory__create_entities",
    ]
    assert _with_prerequisites(["memory__add_observations"], {"memory__add_observations"}) == [
        "memory__add_observations",
    ]


def test_each_capability_keeps_its_tools_in_a_multi_capability_request():
    from jarvismcp.catalog.models import ToolMetadata
    from jarvismcp.catalog.registry import ToolRegistry

    def tool(server, name, description):
        return ToolMetadata(
            name=f"{server}__{name}", server=server, tool_name=name, capability="general",
            description=description, input_schema={"type": "object", "properties": {}},
        )

    web = [tool("web", f"search_{i}", "Search the web for pages about a topic.") for i in range(12)]
    registry = ToolRegistry()
    registry.register_tools([*web, tool("files", "write_file", "Save text to a file on disk.")])

    query = "search the web and search again and save it"
    found = [t.name for t in registry.search_tools_by_group(query, [["web"], ["files"]])]
    assert "files__write_file" in found
    assert any(name.startswith("web__") for name in found)
    assert len(found) == len(set(found))



def test_terminal_type_brings_send_key_and_get_content():
    """terminal__type never presses Enter, so sendKey must come with it."""
    from jarvismcp.retrieval.selector import with_companions

    available = ["terminal__type", "terminal__sendKey", "terminal__getContent", "terminal__createSession"]
    assert with_companions(["terminal__type", "terminal__getContent"], available) == [
        "terminal__type", "terminal__getContent", "terminal__sendKey",
    ]
    # Companions that are switched off or unavailable are not added.
    assert with_companions(["terminal__type"], ["terminal__type"]) == ["terminal__type"]
    # Unrelated selections are left alone.
    assert with_companions(["web__search"], available) == ["web__search"]
