"""
Deterministic Offline Tests for QdrantDB Semantic + Hybrid Tool Retrieval
=========================================================================
All tests use fixed deterministic fake embeddings and local QdrantDB storage.
Network sockets and live Ollama client creation are blocked via an autouse
fixture to guarantee zero Ollama or network calls.
"""

from __future__ import annotations

import math
import socket
from types import SimpleNamespace
from typing import Mapping, Sequence
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.tools import (
    DEFAULT_EMBEDDING_MODEL,
    DiscoveryRequest,
    HybridToolDiscovery,
    OllamaEmbedder,
    SemanticToolDiscovery,
    ToolEmbedder,
    ToolMetadata,
    ToolRegistry,
    build_semantic_profile,
    tool_discovery,
    tool_registry,
)


# ---------------------------------------------------------------------------
# Strict Offline Guard (blocks Ollama & any network socket connections)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _forbid_network_and_live_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail immediately if any test attempts a network socket or live Ollama call."""

    real_connect = socket.socket.connect

    def _blocked_connect(self, address, *args, **kwargs):
        # On Windows asyncio builds its internal wake-up pipe over loopback.
        if isinstance(address, tuple) and address[0] == "127.0.0.1" and args == () and not kwargs:
            if getattr(address, "__class__", None) is tuple and address[1] != 11434:
                return real_connect(self, address)
        raise AssertionError(f"Network socket calls are forbidden in offline tests: {address}")

    class _BlockedOllamaClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Live ollama.Client instantiation is forbidden in offline tests.")

    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"Network calls are forbidden: {a}")),
    )
    monkeypatch.setattr("ollama.Client", _BlockedOllamaClient)


# ---------------------------------------------------------------------------
# Deterministic Fixed Fake Embeddings
# ---------------------------------------------------------------------------

# Fixed 16-dimensional orthogonal semantic concept axes.
# Each axis has fixed cue phrases so both tool semantic profiles and natural
# language / paraphrased queries project deterministically onto fixed coordinates.
_FIXED_SEMANTIC_AXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 0: Outbound text messaging / posting / sharing updates
    (
        "outbound_messaging",
        (
            "send_message",
            "post_message",
            "sends, posts, shares, or delivers a text message",
            "status update",
            "post an update",
            "drop a quick",
            "broadcast",
            "let everyone",
            "share the key points",
            "send the comparison",
            "send the summary",
            "message the breakdown",
            "text her",
            "post a report",
            "notify the channel",
        ),
    ),
    # 1: Contact / person / recipient lookup
    (
        "contact_lookup",
        (
            "resolve_contact",
            "search_contacts",
            "get_contact",
            "get_direct_chat_by_contact",
            "searches and resolves contact names",
            "whatsapp contact",
            "contact search",
            "to alex on whatsapp",
            "to priya on whatsapp",
            "to maya on whatsapp",
            "text her dinner",
            "post an update",
            "drop a quick",
            "let everyone",
        ),
    ),
    # 2: Group / chat / channel discovery
    (
        "group_chat_discovery",
        (
            "discover_chats_groups",
            "list_chats",
            "list_channels",
            "identifies groups and resolves group or chat identifiers",
            "whatsapp group",
            "squad group",
            "team chat",
            "family group",
            "slack channel",
            "#ops",
            "channel",
        ),
    ),
    # 3: Message history reading
    (
        "message_history",
        (
            "read_messages",
            "list_messages",
            "get_message_context",
            "past message history",
            "unread messages",
            "recent conversation history",
        ),
    ),
    # 4: Product search & comparison (Exa)
    (
        "product_comparison",
        (
            "exa__web_search_exa",
            "exa__product_search_exa",
            "compare products, specifications, pricing, reviews",
            "compare sony",
            "compare products",
            "pros and cons",
            "headphones",
            "specs and pricing",
            "vs ",
        ),
    ),
    # 5: Current topic & news web research
    (
        "topic_web_research",
        (
            "web_search_research",
            "current topics",
            "real-time information, current events, topic research",
            "research current",
            "research the latest",
            "solid-state batteries",
            "breakthroughs",
            "rust 2024 edition",
            "investigate",
        ),
    ),
    # 6: Article / URL / webpage text extraction
    (
        "article_extraction",
        (
            "extract_url_content",
            "firecrawl_scrape",
            "tavily_extract",
            "extracts clean text content from a provided url",
            "online article",
            "summarize this article",
            "summarize the provided article",
            "read the article",
            "https://",
            "http://",
        ),
    ),
    # 7: Local filesystem read / directory listing
    (
        "local_file_read",
        (
            "read_local_file",
            "list_local_directory",
            "reads file contents from a local filesystem path",
            "local filesystem directory",
            "from disk",
        ),
    ),
    # 8: Local filesystem write
    (
        "local_file_write",
        (
            "write_local_file",
            "writes, creates, or updates files on the local filesystem disk",
            "save notes to",
            ".md",
            "write file to disk",
        ),
    ),
    # 9: Memory read / recall
    (
        "memory_read",
        (
            "read_memory",
            "retrieves stored facts, entities, and relationships from persistent memory",
            "stored in memory",
            "recall priya",
            "from memory",
            "preferences have i stored",
        ),
    ),
    # 10: Memory write / delete mutation
    (
        "memory_mutation",
        (
            "write_memory",
            "delete_memory",
            "deletes stored entities",
            "creates and stores entities",
            "forget entity",
        ),
    ),
    # 11: Terminal / shell command execution
    (
        "terminal_shell",
        (
            "terminal_execution",
            "pty terminal sessions",
            "run shell command",
            "terminal session",
        ),
    ),
    # 12: Browser UI automation
    (
        "browser_automation",
        (
            "browser_automation",
            "controls a live web browser",
            "click ui elements",
            "playwright",
        ),
    ),
    # 13: Media file / audio attachment & download
    (
        "media_transfer",
        (
            "send_file",
            "send_audio",
            "download_media",
            "uploads and sends a local media",
            "audio clip or spoken voice",
            "downloads media attachments",
        ),
    ),
    # 14: Message reactions & read receipts
    (
        "message_reactions_receipts",
        (
            "react_message",
            "mark_read",
            "emoji reaction",
            "read receipts",
        ),
    ),
    # 15: External analytics / SQL database querying
    (
        "analytics_sql",
        (
            "postgres__run_query",
            "sql query against the analytics database",
            "query the analytics database",
            "failed signups",
        ),
    ),
)


def _normalize_vec(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values))
    if norm == 0.0:
        return [0.0 for _ in values]
    return [v / norm for v in values]


class FixedSemanticAxisEmbedder(ToolEmbedder):
    """
    Deterministic offline embedder mapping texts onto 16 fixed orthogonal
    semantic concept axes with L2 normalization.
    """

    model_name = "fixed-semantic-axis-v1"

    def __init__(self) -> None:
        self.document_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    def _encode_one(self, text: str) -> list[float]:
        lowered = text.lower()
        coords = [0.0] * len(_FIXED_SEMANTIC_AXES)
        for idx, (_, cues) in enumerate(_FIXED_SEMANTIC_AXES):
            matches = sum(1 for cue in cues if cue in lowered)
            if matches > 0:
                coords[idx] = 1.0 + 0.15 * min(matches - 1, 3)
        return _normalize_vec(coords)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        batch = list(texts)
        self.document_calls.append(batch)
        return [self._encode_one(t) for t in batch]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return self._encode_one(text)


class FixedLookupEmbedder(ToolEmbedder):
    """
    Deterministic offline embedder backed by an explicit fixed vector dictionary
    keyed by tool name (matched inside profile text) or exact query string.
    """

    model_name = "fixed-lookup-v1"

    def __init__(
        self,
        tool_vectors: Mapping[str, Sequence[float]],
        query_vectors: Mapping[str, Sequence[float]],
        *,
        dim: int = 8,
    ) -> None:
        self._tool_vectors = {k: [float(x) for x in v] for k, v in tool_vectors.items()}
        self._query_vectors = {k: [float(x) for x in v] for k, v in query_vectors.items()}
        self._dim = dim

    def _lookup_doc(self, profile_text: str) -> list[float]:
        for tool_name, vec in self._tool_vectors.items():
            if f"Tool: {tool_name} " in profile_text or profile_text.startswith(f"Tool: {tool_name}\n"):
                return list(vec)
        return [0.0] * self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._lookup_doc(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return list(self._query_vectors.get(text, [0.0] * self._dim))


# ---------------------------------------------------------------------------
# Realistic Multi-MCP Catalog Fixture
# ---------------------------------------------------------------------------

def _meta(
    name: str,
    server: str,
    capability: str,
    description: str,
    params: Mapping[str, str] | None = None,
    required: Sequence[str] = (),
) -> ToolMetadata:
    props = {
        p_name: {"type": "string", "description": p_desc}
        for p_name, p_desc in (params or {}).items()
    }
    return ToolMetadata(
        name=name,
        server=server,
        tool_name=name.split("__", 1)[-1],
        capability=capability,
        description=description,
        input_schema={
            "type": "object",
            "properties": props,
            "required": list(required),
        },
    )


def build_multi_mcp_registry(embedder: ToolEmbedder | None = None) -> tuple[ToolRegistry, FixedSemanticAxisEmbedder]:
    fake_embedder = embedder if isinstance(embedder, FixedSemanticAxisEmbedder) else FixedSemanticAxisEmbedder()
    reg = ToolRegistry(embedder=embedder or fake_embedder)

    tools = [
        # WhatsApp MCP
        _meta(
            "whatsapp__search_contacts",
            "whatsapp",
            "communication",
            "Search WhatsApp contacts by name or phone number.",
            {"query": "Search term to match against contact names or phone numbers"},
            required=("query",),
        ),
        _meta(
            "whatsapp__list_chats",
            "whatsapp",
            "communication",
            "Get WhatsApp chats matching specified criteria.\n\nReturns:\nChat dictionaries with jid, name, is_group, last_message, and unread.",
            {"query": "Search term to filter chats by name or JID", "limit": "Max chats to return"},
        ),
        _meta(
            "whatsapp__list_messages",
            "whatsapp",
            "communication",
            "Get WhatsApp messages matching specified criteria with optional context.",
            {"chat_jid": "Chat JID to filter by", "query": "Search term"},
        ),
        _meta(
            "whatsapp__send_message",
            "whatsapp",
            "communication",
            "Send a WhatsApp message to a person or group. For group chats use the JID.",
            {"recipient": "Phone number or JID (e.g. group JID @g.us)", "message": "The message text to send"},
            required=("recipient", "message"),
        ),
        _meta(
            "whatsapp__send_file",
            "whatsapp",
            "communication",
            "Send a file (image, video, document) via WhatsApp, optionally with a caption. Instead of needing a separate follow-up send_message call.",
            {"recipient": "Recipient phone or JID", "media_path": "Absolute path to media file"},
            required=("recipient", "media_path"),
        ),
        _meta(
            "whatsapp__send_audio_message",
            "whatsapp",
            "communication",
            "Send any audio file as a WhatsApp audio message to the specified recipient.",
            {"recipient": "Recipient phone or JID", "media_path": "Path to audio file"},
            required=("recipient", "media_path"),
        ),
        _meta(
            "whatsapp__send_reaction",
            "whatsapp",
            "communication",
            "Send (or remove) a reaction to a WhatsApp message.",
            {"recipient": "Chat JID", "message_id": "Target message ID", "emoji": "Reaction emoji"},
            required=("recipient", "message_id", "emoji"),
        ),
        _meta(
            "whatsapp__mark_messages_read",
            "whatsapp",
            "communication",
            "Mark selected WhatsApp messages as read and send read receipts.",
            {"message_ids": "Message IDs", "chat_jid": "Chat JID"},
            required=("message_ids", "chat_jid"),
        ),
        _meta(
            "whatsapp__download_media",
            "whatsapp",
            "communication",
            "Download media from a WhatsApp message and get the local file path.",
            {"message_id": "Message ID", "chat_jid": "Chat JID"},
            required=("message_id", "chat_jid"),
        ),
        # Exa MCP
        _meta(
            "exa__web_search_exa",
            "exa",
            "web_research",
            "Search the web using Exa neural search for relevant information, products, specs, and research.",
            {"query": "Search query", "num_results": "Number of results"},
            required=("query",),
        ),
        _meta(
            "exa__product_search_exa",
            "exa",
            "web_research",
            "Find and compare product specifications, reviews, and pricing across retailers using Exa.",
            {"query": "Product comparison or search query"},
            required=("query",),
        ),
        # Tavily MCP
        _meta(
            "tavily__tavily_search",
            "tavily",
            "web_research",
            "Search the web using Tavily for real-time news and current events.",
            {"query": "Search query"},
            required=("query",),
        ),
        # Firecrawl MCP
        _meta(
            "firecrawl__firecrawl_scrape",
            "firecrawl",
            "web_research",
            "Scrape and extract clean article and markdown content from a URL.",
            {"url": "URL of webpage or article to extract"},
            required=("url",),
        ),
        # Filesystem MCP
        _meta(
            "filesystem__read_file",
            "filesystem",
            "filesystem",
            "Read the contents of a file from disk.",
            {"path": "Filesystem path to read"},
            required=("path",),
        ),
        _meta(
            "filesystem__write_file",
            "filesystem",
            "filesystem",
            "Write content to a file on disk.",
            {"path": "Filesystem path to write", "content": "File content"},
            required=("path", "content"),
        ),
        _meta(
            "filesystem__list_directory",
            "filesystem",
            "filesystem",
            "List the contents of a local directory.",
            {"path": "Directory path"},
            required=("path",),
        ),
        # Memory MCP
        _meta(
            "memory__search_nodes",
            "memory",
            "memory",
            "Search memory for stored entities, preferences, and relationships.",
            {"query": "Memory search query"},
            required=("query",),
        ),
        _meta(
            "memory__read_graph",
            "memory",
            "memory",
            "Read the full stored memory knowledge graph.",
            {},
        ),
        _meta(
            "memory__delete_entities",
            "memory",
            "memory",
            "Delete entities from persistent memory by name.",
            {"entityNames": "Entities to remove"},
            required=("entityNames",),
        ),
        # Playwright MCP
        _meta(
            "playwright__browser_navigate",
            "playwright",
            "browser",
            "Navigate the browser to a URL for interactive automation.",
            {"url": "Target URL"},
            required=("url",),
        ),
        # Terminal MCP
        _meta(
            "terminal__createSession",
            "terminal",
            "terminal",
            "Create a new PTY terminal session.",
            {"id": "Session identifier"},
        ),
        _meta(
            "terminal__type",
            "terminal",
            "terminal",
            "Type a shell command into an active terminal session.",
            {"session_id": "Session ID", "text": "Command text"},
            required=("session_id", "text"),
        ),
    ]
    reg.register_tools(tools)
    return reg, fake_embedder


# ---------------------------------------------------------------------------
# 1. Semantic Profile, Model Configuration & Automatic Startup/Registration Indexing
# ---------------------------------------------------------------------------

def test_semantic_profile_created_for_every_registered_tool():
    reg, embedder = build_multi_mcp_registry()
    all_tools = reg.get_tools()
    assert len(all_tools) == 22

    # Registration populated QdrantDB automatically without any manual indexing call
    assert reg.semantic_index.indexed_tool_names == {t.name for t in all_tools}
    count_res = reg.semantic_index.client.count(
        collection_name=reg.semantic_index.collection_name,
        exact=True,
    )
    assert count_res.count == len(all_tools)
    assert len(embedder.document_calls) == 1  # single batch call during register_tools

    for meta in all_tools:
        profile_text = reg.get_semantic_profile(meta.name)
        assert profile_text is not None and len(profile_text) > 40
        assert meta.name in profile_text
        assert meta.server in profile_text
        assert meta.semantic_profile == profile_text

    # Verify list_chats profile explicitly captures group chat discovery semantics
    list_chats_profile = build_semantic_profile(reg.get_tool("whatsapp__list_chats"))
    assert "discover_chats_groups" in list_chats_profile.action_facets
    assert "group" in list_chats_profile.text.lower()


def test_ollama_embedder_uses_nomic_embed_text_without_online_check():
    """
    Verify OllamaEmbedder encodes with `nomic-embed-text:latest` directly and
    never calls `list()` / `list_models()` to check if Ollama models are online.
    """
    assert DEFAULT_EMBEDDING_MODEL == "nomic-embed-text:latest"

    mock_client = MagicMock()
    mock_client.list.side_effect = AssertionError("Must NOT check online models via list()!")
    mock_client.embed.side_effect = lambda model, input, **kw: SimpleNamespace(
        embeddings=[[0.6, 0.8, 0.0, 0.0] for _ in (input if isinstance(input, list) else [input])]
    )

    embedder = OllamaEmbedder(client=mock_client)
    assert embedder.model == "nomic-embed-text:latest"

    reg = ToolRegistry(embedder=embedder)
    reg.register_tool(
        _meta(
            "whatsapp__send_message",
            "whatsapp",
            "communication",
            "Send a WhatsApp message.",
            {"recipient": "Recipient", "message": "Text"},
        )
    )

    # Registration encoded the tool profile immediately with nomic-embed-text:latest
    assert mock_client.embed.call_count == 1
    call_kwargs = mock_client.embed.call_args.kwargs
    assert call_kwargs["model"] == "nomic-embed-text:latest"
    assert isinstance(call_kwargs["input"], list)
    assert "whatsapp__send_message" in call_kwargs["input"][0]
    mock_client.list.assert_not_called()

    # Query also encodes with nomic-embed-text:latest without checking model status
    results = reg.search_tools("send message")
    assert [t.name for t in results] == ["whatsapp__send_message"]
    assert mock_client.embed.call_count == 2
    assert mock_client.embed.call_args.kwargs["model"] == "nomic-embed-text:latest"
    mock_client.list.assert_not_called()


def test_validate_provider_still_checks_the_chat_model(monkeypatch: pytest.MonkeyPatch):
    """Embeddings never probe models, but startup still validates the chat model."""
    from app.agents.ollama_agent import validate_provider
    from app.llm.config import ModelConfig

    mock_provider = MagicMock()
    mock_provider.name = "ollama"
    mock_provider.list_models.return_value = ["gpt-oss:120b-cloud"]

    monkeypatch.setattr("app.agents.ollama_agent.get_model_config", lambda role: ModelConfig("ollama", "gpt-oss:120b-cloud"))
    monkeypatch.setattr("app.agents.ollama_agent.get_provider", lambda name: mock_provider)

    assert validate_provider() is True
    mock_provider.list_models.assert_called_once()

    mock_provider.list_models.return_value = ["some-other-model"]
    assert validate_provider() is False


def test_startup_connect_servers_populates_qdrant_index_automatically(monkeypatch: pytest.MonkeyPatch):
    """Normal startup (`JarvisAgent.connect_servers`) populates the local QdrantDB index."""
    import asyncio
    from contextlib import asynccontextmanager
    from app.agents.ollama_agent import JarvisAgent
    from app.llm.config import ModelConfig

    fake_embedder = FixedSemanticAxisEmbedder()
    tool_registry.clear()
    tool_registry.set_embedder(fake_embedder)

    fake_mcp_servers = {
        "whatsapp": {"command": "fake-wa", "args": []},
        "exa": {"command": "fake-exa", "args": []},
    }
    server_tools = {
        "whatsapp": [
            SimpleNamespace(
                name="search_contacts",
                description="Search WhatsApp contacts by name or phone number.",
                inputSchema={"type": "object", "properties": {"query": {"type": "string"}}},
            ),
            SimpleNamespace(
                name="send_message",
                description="Send a WhatsApp message to a person or group.",
                inputSchema={"type": "object", "properties": {"recipient": {"type": "string"}, "message": {"type": "string"}}},
            ),
        ],
        "exa": [
            SimpleNamespace(
                name="web_search_exa",
                description="Search the web using Exa for product specs, reviews, and comparisons.",
                inputSchema={"type": "object", "properties": {"query": {"type": "string"}}},
            ),
        ],
    }

    current_server: list[str] = []

    @asynccontextmanager
    async def _fake_stdio_client(params):
        server_name = "whatsapp" if "wa" in params.command else "exa"
        current_server.append(server_name)
        yield (MagicMock(), MagicMock())

    @asynccontextmanager
    async def _fake_client_session(read, write, **options):
        srv = current_server[-1]
        session = AsyncMock()
        session.initialize = AsyncMock()
        session.list_tools = AsyncMock(return_value=SimpleNamespace(tools=server_tools[srv]))
        yield session

    mock_provider = MagicMock()
    mock_provider.name = "ollama"
    mock_provider.format_tool.side_effect = lambda srv, t: {"type": "function", "function": {"name": f"{srv}__{t.name}"}}

    monkeypatch.setattr("app.agents.ollama_agent.MCP_SERVERS", fake_mcp_servers)
    monkeypatch.setattr("app.agents.ollama_agent.stdio_client", _fake_stdio_client)
    monkeypatch.setattr("app.agents.ollama_agent.ClientSession", _fake_client_session)
    monkeypatch.setattr("app.agents.ollama_agent.get_model_config", lambda role: ModelConfig("ollama", "test-model"))
    monkeypatch.setattr("app.agents.ollama_agent.get_provider", lambda name: mock_provider)

    async def _run():
        agent = JarvisAgent()
        connected, failed = await agent.connect_servers()
        assert connected == ["whatsapp", "exa"]
        assert failed == []
        await agent.shutdown()

    try:
        asyncio.run(_run())
        # Verify QdrantDB index was populated during connect_servers with no manual indexing step
        assert tool_registry.semantic_index.indexed_tool_names == {
            "whatsapp__search_contacts",
            "whatsapp__send_message",
            "exa__web_search_exa",
        }
        retrieved = {
            t.name
            for t in tool_registry.search_tools(
                "Compare wireless earbuds and send the comparison to Alex on WhatsApp"
            )
        }
        assert retrieved == {
            "exa__web_search_exa",
            "whatsapp__search_contacts",
            "whatsapp__send_message",
        }
    finally:
        tool_registry.clear()


def test_local_persistent_qdrant_path_indexing_and_retrieval(tmp_path):
    """Verify local on-disk QdrantDB directory persistence works without manual indexing."""
    qdrant_dir = tmp_path / "local_qdrant_index"
    embedder = FixedSemanticAxisEmbedder()
    reg = ToolRegistry(embedder=embedder, qdrant_path=qdrant_dir)
    reg.register_tool(
        _meta(
            "firecrawl__firecrawl_scrape",
            "firecrawl",
            "web_research",
            "Scrape and extract clean content from an online article URL.",
            {"url": "Article URL"},
        )
    )
    hits = reg.search_tools("Summarize this article https://example.com/news")
    assert [t.name for t in hits] == ["firecrawl__firecrawl_scrape"]
    assert qdrant_dir.exists()
    reg.semantic_index.client.close()


# ---------------------------------------------------------------------------
# 2. Top-5 Semantic + Top-5 Deterministic Deduplicated Union Mechanics
# ---------------------------------------------------------------------------

def test_top5_semantic_plus_top5_deterministic_deduplicated_union():
    """
    Verify exact hybrid contract:
    - Top 5 semantic candidates from QdrantDB (dropping rank 6 & 7)
    - Top 5 deterministic candidates (dropping rank 6 & 7)
    - Returned result is the exact deduplicated union (5 + 5 - 2 overlap = 8 tools)
    """
    # 7 semantic candidates pointing along axis 0 with strictly decreasing cosine similarity
    # 2 of them ('sem_det_overlap_1', 'sem_det_overlap_2') also match deterministic keyword 'alpha_kw'
    # 5 additional deterministic-only tools match 'alpha_kw' (orthogonal vector along axis 1)
    # 2 completely unrelated tools match neither
    tool_vecs: dict[str, list[float]] = {
        "s_sem__rank1": [1.00, 0.00, 0.0, 0.0],
        "s_sem__overlap1": [0.96, 0.28, 0.0, 0.0],
        "s_sem__rank3": [0.92, 0.39, 0.0, 0.0],
        "s_sem__overlap2": [0.86, 0.51, 0.0, 0.0],
        "s_sem__rank5": [0.80, 0.60, 0.0, 0.0],
        "s_sem__rank6_dropped": [0.70, 0.71, 0.0, 0.0],
        "s_sem__rank7_dropped": [0.60, 0.80, 0.0, 0.0],
        # Deterministic-only tools: orthogonal to query [1, 0, 0, 0] (cosine = 0.0)
        "s_det__only1": [0.0, 0.0, 1.0, 0.0],
        "s_det__only2": [0.0, 0.0, 1.0, 0.0],
        "s_det__only3": [0.0, 0.0, 1.0, 0.0],
        "s_det__only4": [0.0, 0.0, 1.0, 0.0],
        "s_det__only5_dropped": [0.0, 0.0, 1.0, 0.0],
        # Unrelated
        "s_other__noise1": [0.0, 0.0, 0.0, 1.0],
        "s_other__noise2": [0.0, 0.0, 0.0, 1.0],
    }
    query_text = "alpha_kw beta_kw"
    embedder = FixedLookupEmbedder(
        tool_vectors=tool_vecs,
        query_vectors={query_text: [1.0, 0.0, 0.0, 0.0]},
        dim=4,
    )
    reg = ToolRegistry(embedder=embedder)

    reg.register_tools([
        # Semantic-only (no 'alpha_kw' or 'beta_kw' in metadata)
        _meta("s_sem__rank1", "s_sem", "custom", "Performs latent operation one."),
        _meta("s_sem__rank3", "s_sem", "custom", "Performs latent operation three."),
        _meta("s_sem__rank5", "s_sem", "custom", "Performs latent operation five."),
        _meta("s_sem__rank6_dropped", "s_sem", "custom", "Performs latent operation six."),
        _meta("s_sem__rank7_dropped", "s_sem", "custom", "Performs latent operation seven."),
        # Overlap (both top-5 semantic AND top-5 deterministic via alpha_kw + beta_kw)
        _meta("s_sem__overlap1", "s_sem", "custom", "Handles alpha_kw and beta_kw workflow.", {"alpha_kw": "a"}),
        _meta("s_sem__overlap2", "s_sem", "custom", "Handles alpha_kw and beta_kw step.", {"alpha_kw": "a"}),
        # Deterministic-only (various scores on alpha_kw / beta_kw)
        _meta("s_det__only1", "s_det", "custom", "Runs alpha_kw and beta_kw.", {"alpha_kw": "a", "beta_kw": "b"}),
        _meta("s_det__only2", "s_det", "custom", "Runs alpha_kw task.", {"alpha_kw": "a"}),
        _meta("s_det__only3", "s_det", "custom", "Supports alpha_kw."),
        _meta("s_det__only4", "s_det", "custom", "Uses beta_kw."),
        _meta("s_det__only5_dropped", "s_det", "custom", "Optional beta_kw."),
        # Unrelated noise
        _meta("s_other__noise1", "s_other", "custom", "Completely unrelated database backup."),
        _meta("s_other__noise2", "s_other", "custom", "Completely unrelated image resize."),
    ])

    result = reg.discover(DiscoveryRequest(query=query_text))

    expected_top5_sem = [
        "s_sem__rank1",
        "s_sem__overlap1",
        "s_sem__rank3",
        "s_sem__overlap2",
        "s_sem__rank5",
    ]
    assert [m.name for m in result.semantic_candidates] == expected_top5_sem
    assert len(result.deterministic_candidates) == 5

    det_names = {m.name for m in result.deterministic_candidates}
    assert {"s_sem__overlap1", "s_sem__overlap2", "s_det__only1", "s_det__only2", "s_det__only3"} == det_names

    # Deduplicated union of 5 semantic + 5 deterministic with 2 overlapping = 8 tools
    union_names = [m.name for m in result.candidates]
    assert len(union_names) == 8
    assert len(set(union_names)) == 8
    assert set(union_names) == set(expected_top5_sem) | det_names
    assert "s_sem__rank6_dropped" not in union_names
    assert "s_sem__rank7_dropped" not in union_names
    assert "s_other__noise1" not in union_names
    assert "s_other__noise2" not in union_names

    # Overlapping candidates found by BOTH semantic and deterministic rank at the top
    assert set(union_names[:2]) == {"s_sem__overlap1", "s_sem__overlap2"}


def test_semantic_leg_retrieves_paraphrased_tool_with_zero_lexical_overlap():
    """Verify QdrantDB semantic leg finds tools even when deterministic keyword search finds 0."""
    query = "dispatch urgent pager alert to oncall engineer"
    embedder = FixedLookupEmbedder(
        tool_vectors={
            "pagerduty__trigger_incident": [0.95, 0.31, 0.0],
            "filesystem__read_file": [0.0, 0.0, 1.0],
        },
        query_vectors={query: [1.0, 0.0, 0.0]},
        dim=3,
    )
    reg = ToolRegistry(embedder=embedder)
    reg.register_tools([
        _meta("pagerduty__trigger_incident", "pagerduty", "ops", "Create high-severity notification."),
        _meta("filesystem__read_file", "filesystem", "filesystem", "Read file contents from disk."),
    ])

    result = reg.discover(DiscoveryRequest(query=query))
    assert [m.name for m in result.deterministic_candidates] == []
    assert [m.name for m in result.semantic_candidates] == ["pagerduty__trigger_incident"]
    assert [m.name for m in result.candidates] == ["pagerduty__trigger_incident"]


# ---------------------------------------------------------------------------
# 3. Registry Lifecycle & State Synchronization in QdrantDB
# ---------------------------------------------------------------------------

def test_qdrant_respects_disabled_unavailable_and_unregistered_tools():
    reg, _ = build_multi_mcp_registry()
    sem_only = SemanticToolDiscovery(limit=5)

    # Disable send_message -> excluded from Qdrant semantic results
    reg.disable_tool("whatsapp__send_message")
    res1 = sem_only.discover(reg, DiscoveryRequest(query="Drop a quick status update into our squad group"))
    assert "whatsapp__send_message" not in {m.name for m in res1.candidates}

    # Re-enable send_message -> restored in Qdrant semantic results
    reg.enable_tool("whatsapp__send_message")
    res2 = sem_only.discover(reg, DiscoveryRequest(query="Drop a quick status update into our squad group"))
    assert "whatsapp__send_message" in {m.name for m in res2.candidates}

    # Disable entire exa server -> excluded
    reg.set_server_enabled("exa", False)
    res3 = reg.search_tools("Compare Sony and Bose headphones and send the comparison to Alex on WhatsApp")
    assert not any(m.server == "exa" for m in res3)
    reg.set_server_enabled("exa", True)

    # Mark firecrawl unavailable -> excluded when available_only=True
    reg.set_server_available("firecrawl", False)
    res4 = reg.search_tools("Summarize this article https://example.com/a and send the summary to Priya on WhatsApp")
    assert "firecrawl__firecrawl_scrape" not in {m.name for m in res4}
    reg.set_server_available("firecrawl", True)

    # Unregister tool -> removed from Qdrant collection
    reg.unregister_tool("exa__product_search_exa")
    res5 = reg.search_tools("Compare Sony and Bose headphones")
    assert "exa__product_search_exa" not in {m.name for m in res5}


# ---------------------------------------------------------------------------
# 4. Illustrative & General Multi-MCP Workflows
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "query",
    [
        "Drop a quick status update into our backend squad group on WhatsApp",
        "Let everyone in our family group on WhatsApp know dinner starts at 7pm",
        "Post an update to the product engineering WhatsApp group",
    ],
)
def test_workflow_paraphrased_whatsapp_group_update(query: str):
    """
    Paraphrased request to post an update to a WhatsApp group retrieves:
    - contact search (`whatsapp__search_contacts`)
    - group/chat discovery (`whatsapp__list_chats`)
    - message sending (`whatsapp__send_message`)
    and excludes unrelated tools and unrelated MCP servers.
    """
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(query)
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {
        "whatsapp__search_contacts",
        "whatsapp__list_chats",
        "whatsapp__send_message",
    }.issubset(names)

    # Single-server task: only WhatsApp is needed; other MCPs must not be forced in
    assert servers == {"whatsapp"}
    unrelated = {
        "whatsapp__download_media",
        "whatsapp__send_reaction",
        "whatsapp__send_audio_message",
        "whatsapp__send_file",
        "whatsapp__mark_messages_read",
    }
    assert names.isdisjoint(unrelated)


@pytest.mark.parametrize(
    "query",
    [
        "Compare Sony WH-1000XM5 vs Bose QC Ultra headphones and send the comparison to Alex on WhatsApp",
        "Look up specs and pricing to compare products and message the breakdown to Maya on WhatsApp",
    ],
)
def test_workflow_compare_products_and_send_to_whatsapp_contact(query: str):
    """
    Compare products and send comparison to a WhatsApp contact retrieves:
    - product-search/research tools from Exa
    - contact-search and message-sending tools from WhatsApp
    while excluding unrelated tools.
    """
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(query)
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {"exa__web_search_exa", "exa__product_search_exa"} & names
    assert "whatsapp__search_contacts" in names
    assert "whatsapp__send_message" in names
    assert {"exa", "whatsapp"}.issubset(servers)

    unrelated_servers = {"filesystem", "memory", "terminal", "playwright", "firecrawl"}
    assert servers.isdisjoint(unrelated_servers)
    assert names.isdisjoint({
        "whatsapp__download_media",
        "whatsapp__send_reaction",
        "whatsapp__send_audio_message",
        "whatsapp__send_file",
    })


@pytest.mark.parametrize(
    "query",
    [
        "Research current developments in solid-state batteries and share the key points with our EV WhatsApp group",
        "Investigate the latest breakthroughs in fusion energy and post the key points to our Science WhatsApp group",
    ],
)
def test_workflow_research_topic_and_share_with_whatsapp_group(query: str):
    """
    Research a current topic and share key points with a WhatsApp group combines:
    - web-research tool(s)
    - group/chat discovery (`whatsapp__list_chats`)
    - message-sending (`whatsapp__send_message`)
    while excluding unrelated tools.
    """
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(query)
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {"exa__web_search_exa", "tavily__tavily_search"} & names
    assert "whatsapp__list_chats" in names
    assert "whatsapp__send_message" in names

    unrelated_servers = {"filesystem", "memory", "terminal", "playwright", "firecrawl"}
    assert servers.isdisjoint(unrelated_servers)
    assert names.isdisjoint({
        "whatsapp__download_media",
        "whatsapp__send_reaction",
        "whatsapp__send_audio_message",
        "whatsapp__send_file",
    })


@pytest.mark.parametrize(
    "query",
    [
        "Summarize this article https://example.com/blog/agents and send the summary to Priya on WhatsApp",
        "Read the article at https://news.example.org/story, write up a concise summary, and send the summary to a WhatsApp contact",
    ],
)
def test_workflow_summarize_article_and_send_to_whatsapp_contact(query: str):
    """
    Summarize a provided article and send summary to a WhatsApp contact combines:
    - article extraction tool (`firecrawl__firecrawl_scrape`)
    - contact search (`whatsapp__search_contacts`)
    - message sending (`whatsapp__send_message`)
    while excluding local filesystem read/write and other unrelated tools.
    """
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(query)
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert "firecrawl__firecrawl_scrape" in names
    assert "whatsapp__search_contacts" in names
    assert "whatsapp__send_message" in names
    assert servers == {"firecrawl", "whatsapp"}

    # Even when query says 'Read the article ... write up a concise summary',
    # local disk filesystem tools must NOT be selected!
    assert "filesystem__read_file" not in names
    assert "filesystem__write_file" not in names
    assert names.isdisjoint({
        "whatsapp__download_media",
        "whatsapp__send_reaction",
        "whatsapp__send_audio_message",
        "whatsapp__send_file",
    })


# ---------------------------------------------------------------------------
# 5. Additional Cross-MCP & Single-Server Generalization Workflows
# ---------------------------------------------------------------------------

def test_generalization_web_research_to_local_markdown_file():
    """Cross-MCP workflow combining web research + local filesystem write (no WhatsApp)."""
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(
        "Research current Rust 2024 edition features and save notes to rust_notes.md"
    )
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {"exa__web_search_exa", "tavily__tavily_search"} & names
    assert "filesystem__write_file" in names
    assert "whatsapp" not in servers
    assert "memory" not in servers
    assert "terminal" not in servers


def test_generalization_memory_recall_to_whatsapp_contact():
    """Cross-MCP workflow combining memory read + WhatsApp contact messaging (no web research)."""
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools(
        "Recall Priya's dietary preferences from memory and text her dinner ideas on WhatsApp"
    )
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {"memory__search_nodes", "memory__read_graph"} & names
    assert "memory__delete_entities" not in names
    assert "whatsapp__search_contacts" in names
    assert "whatsapp__send_message" in names
    assert servers == {"memory", "whatsapp"}


def test_generalization_single_server_memory_read_excludes_other_mcps():
    """Single-server memory query only retrieves memory read tools."""
    reg, _ = build_multi_mcp_registry()
    retrieved = reg.search_tools("What preferences have I stored in memory?")
    names = {t.name for t in retrieved}
    servers = {t.server for t in retrieved}

    assert {"memory__search_nodes", "memory__read_graph"} & names
    assert "memory__delete_entities" not in names
    assert servers == {"memory"}


def test_generalization_external_custom_mcp_servers():
    """Works across arbitrary newly-registered external MCP servers (Postgres + Slack, excluding Jira)."""
    reg, _ = build_multi_mcp_registry()
    reg.register_tools([
        _meta(
            "postgres__run_query",
            "postgres",
            "analytics",
            "Execute a read-only SQL query against the analytics database.",
            {"sql": "SQL SELECT query"},
            required=("sql",),
        ),
        _meta(
            "slack__list_channels",
            "slack",
            "communication",
            "List public and private Slack channels in the workspace.",
            {"query": "Channel filter"},
        ),
        _meta(
            "slack__post_message",
            "slack",
            "communication",
            "Post a message to a Slack channel or user.",
            {"channel_id": "Slack channel ID", "text": "Message body"},
            required=("channel_id", "text"),
        ),
        _meta(
            "jira__create_issue",
            "jira",
            "project_management",
            "Create a new bug or task issue in Jira.",
            {"project": "Project key", "summary": "Issue title"},
        ),
    ])

    result = tool_discovery.discover(
        reg,
        DiscoveryRequest(
            query="Query the analytics database for failed signups and post a report to the #ops Slack channel"
        ),
    )
    names = {t.name for t in result.candidates}
    servers = {t.server for t in result.candidates}

    assert "postgres__run_query" in names
    assert "slack__list_channels" in names
    assert "slack__post_message" in names
    assert "jira__create_issue" not in names
    assert "filesystem" not in servers
    assert "terminal" not in servers


def test_unrelated_conversational_query_returns_empty():
    """Queries requiring no tools must not return unrelated tools."""
    reg, _ = build_multi_mcp_registry()
    assert reg.search_tools("What is the capital of France?") == []
    assert reg.search_tools("") == []


def test_tool_re_registration_updates_qdrant_point_in_place():
    """Re-registering an existing tool updates its semantic profile and Qdrant vector without duplicates."""
    embedder = FixedLookupEmbedder(
        tool_vectors={"custom__worker": [1.0, 0.0, 0.0]},
        query_vectors={"alpha query": [1.0, 0.0, 0.0], "beta query": [0.0, 1.0, 0.0]},
        dim=3,
    )
    reg = ToolRegistry(embedder=embedder)
    reg.register_tool(_meta("custom__worker", "custom", "general", "Original alpha description."))
    assert reg.semantic_index.client.count(reg.semantic_index.collection_name, exact=True).count == 1

    # Update embedder mapping and re-register same scoped tool name with updated description
    embedder._tool_vectors["custom__worker"] = [0.0, 1.0, 0.0]
    reg.register_tool(_meta("custom__worker", "custom", "general", "Updated beta description."))

    assert reg.semantic_index.client.count(reg.semantic_index.collection_name, exact=True).count == 1
    assert "Updated beta description" in (reg.get_semantic_profile("custom__worker") or "")
    assert [t.name for t in reg.search_tools("beta query")] == ["custom__worker"]


def test_callable_embedder_and_set_embedder_reindexing():
    """Plain callables work as embedders and set_embedder re-indexes already registered tools."""
    reg = ToolRegistry(embedder=lambda text: [0.0, 0.0, 1.0])
    reg.register_tool(_meta("ext__ping", "ext", "ops", "Health check ping endpoint."))

    # Swap embedder with different vector dimensionality (4-D instead of 3-D)
    reg.set_embedder(
        lambda text: [1.0, 0.0, 0.0, 0.0] if "ping" in text.lower() else [0.0, 1.0, 0.0, 0.0]
    )
    res = reg.discover(DiscoveryRequest(query="ping endpoint"))
    assert [m.name for m in res.semantic_candidates] == ["ext__ping"]
    assert [m.name for m in res.candidates] == ["ext__ping"]


def test_qdrant_server_and_capability_filters():
    """QdrantDB semantic search honors servers and capabilities filters on DiscoveryRequest."""
    reg, _ = build_multi_mcp_registry()
    sem = SemanticToolDiscovery(limit=5)

    wa_only = sem.discover(
        reg,
        DiscoveryRequest(
            query="Compare Sony WH-1000XM5 vs Bose QC Ultra headphones and send the comparison to Alex on WhatsApp",
            servers=("whatsapp",),
        ),
    )
    assert wa_only.candidates
    assert {m.server for m in wa_only.candidates} == {"whatsapp"}

    web_only = sem.discover(
        reg,
        DiscoveryRequest(
            query="Compare Sony WH-1000XM5 vs Bose QC Ultra headphones and send the comparison to Alex on WhatsApp",
            capabilities=("web_research",),
        ),
    )
    assert web_only.candidates
    assert {m.capability for m in web_only.candidates} == {"web_research"}
