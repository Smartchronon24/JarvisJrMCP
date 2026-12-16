"""
Semantic Tool Profiles, Embeddings, and QdrantDB Vector Index
=============================================================
Provides semantic tool profiling and QdrantDB-backed vector indexing for the
Jarvis MCP Tool Registry.

Design highlights:
- Every registered tool receives a structured ``SemanticToolProfile`` capturing
  its humanized identity, server/capability domain, authoritative description,
  input schema parameters, and inferred action/workflow roles.
- Profiles are encoded with ``nomic-embed-text:latest`` by default via
  ``OllamaEmbedder`` WITHOUT probing or checking whether Ollama models are
  online beforehand.
- Registration (including normal application startup via ``connect_servers``)
  automatically populates the local QdrantDB vector index; retrieval never
  depends on a separate manual indexing step.
- Offline tests can inject deterministic fake embedders via ``ToolEmbedder``
  or ``CallableEmbedder`` with zero Ollama or network calls.
"""

from __future__ import annotations

import abc
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PointIdsList,
    PointStruct,
    VectorParams,
)

from jarvismcp.catalog.models import ToolMetadata

if TYPE_CHECKING:
    from jarvismcp.retrieval.discovery import DiscoveryRequest
    from jarvismcp.catalog.registry import ToolRegistry

logger = logging.getLogger("jarvis.tool_semantic")

DEFAULT_EMBEDDING_MODEL = os.environ.get(
    "JARVIS_EMBEDDING_MODEL", "nomic-embed-text:latest"
)
DEFAULT_COLLECTION_NAME = os.environ.get(
    "JARVIS_QDRANT_COLLECTION", "jarvis_mcp_tools"
)
DEFAULT_SEMANTIC_SCORE_THRESHOLD = float(
    os.environ.get("JARVIS_SEMANTIC_SCORE_THRESHOLD", "0.25")
)
DEFAULT_RELATIVE_SCORE_RATIO = 0.35
EMBEDDING_TIMEOUT_SECONDS = float(os.environ.get("JARVIS_EMBEDDING_TIMEOUT", "30"))
EMBEDDING_RETRY_SECONDS = float(os.environ.get("JARVIS_EMBEDDING_RETRY_SECONDS", "60"))
# Ollama's embedding runner crashed when given 600 texts in one request.
EMBEDDING_BATCH_SIZE = 64

_POINT_NAMESPACE = uuid.UUID("7f9c2a14-6b2e-4f13-9c8a-21e9f0c41d38")


# ---------------------------------------------------------------------------
# Identifier & Schema Helpers
# ---------------------------------------------------------------------------

def humanize_identifier(value: str | None) -> str:
    """Convert snake_case, kebab-case, and camelCase identifiers into words."""
    if not value:
        return ""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub(r"[_\-\./:]+", " ", text)
    return " ".join(text.split()).strip().lower()


def _identifier_words(value: str | None) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", humanize_identifier(value)))


def _primary_description_sentence(description: str) -> str:
    """Extract the leading clause/sentence of a tool description."""
    if not description:
        return ""
    first_line = description.strip().splitlines()[0].strip()
    parts = re.split(r"(?<=[.!?])\s+", first_line, maxsplit=1)
    return parts[0] if parts else first_line


def _extract_schema_details(
    input_schema: Mapping[str, Any] | None,
) -> tuple[list[str], list[str], str]:
    """Return (param_names, required_names, formatted_summary) from input_schema."""
    if not isinstance(input_schema, Mapping):
        return [], [], "none"

    raw_required = input_schema.get("required") or []
    required_set = {
        str(item).strip()
        for item in raw_required
        if isinstance(item, str) and item.strip()
    }

    properties = input_schema.get("properties")
    param_entries: list[str] = []
    param_names: list[str] = []

    if isinstance(properties, Mapping) and properties:
        for raw_name, prop_meta in properties.items():
            name = str(raw_name).strip()
            if not name:
                continue
            param_names.append(name)
            human_name = humanize_identifier(name)
            req_tag = "required" if name in required_set else "optional"
            prop_type = ""
            prop_desc = ""
            if isinstance(prop_meta, Mapping):
                prop_type = str(prop_meta.get("type") or "").strip()
                raw_desc = str(prop_meta.get("description") or "").strip()
                if raw_desc:
                    prop_desc = _primary_description_sentence(raw_desc)
            type_label = f"{prop_type}, {req_tag}" if prop_type else req_tag
            if prop_desc:
                param_entries.append(f"{name} ({human_name}; {type_label}): {prop_desc}")
            else:
                param_entries.append(f"{name} ({human_name}; {type_label})")
    elif required_set:
        for name in sorted(required_set):
            param_names.append(name)
            param_entries.append(f"{name} ({humanize_identifier(name)}; required)")

    required_names = [n for n in param_names if n in required_set] or sorted(required_set)
    summary = "; ".join(param_entries) if param_entries else "none"
    return param_names, required_names, summary


# ---------------------------------------------------------------------------
# Semantic Tool Profile
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SemanticToolProfile:
    """Structured semantic representation of a registered MCP tool."""

    scoped_name: str
    tool_name: str
    server: str
    capability: str
    humanized_name: str
    description: str
    parameters_summary: str
    action_facets: tuple[str, ...]
    domain_facets: tuple[str, ...]
    workflow_roles: tuple[str, ...]
    text: str


def _infer_semantic_facets(
    meta: ToolMetadata,
    param_names: Sequence[str],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """
    Infer general action facets, domain facets, and natural-language workflow
    roles from tool name, server, capability, primary description, and schema.
    """
    name_words = _identifier_words(meta.tool_name)
    server_words = _identifier_words(meta.server)
    cap_words = _identifier_words(meta.capability)
    param_word_set: set[str] = set()
    for p in param_names:
        param_word_set |= _identifier_words(p)

    primary_desc = _primary_description_sentence(meta.description).lower()
    full_desc = (meta.description or "").lower()
    primary_words = set(re.findall(r"[a-z0-9]+", primary_desc))

    actions: list[str] = []
    domains: list[str] = []
    roles: list[str] = []

    cap_lower = (meta.capability or "").lower()
    server_lower = (meta.server or "").lower()

    # --- Domain classification ---
    if cap_lower in ("communication", "messaging") or server_lower in ("whatsapp", "slack", "telegram", "discord"):
        domains.append("communication")
    if cap_lower == "web_research" or server_lower in ("exa", "tavily", "firecrawl"):
        domains.append("web_research")
    if cap_lower == "filesystem" or server_lower == "filesystem":
        domains.append("filesystem")
    if cap_lower == "memory" or server_lower == "memory":
        domains.append("memory")
    if cap_lower in ("browser", "browser_automation") or server_lower == "playwright":
        domains.append("browser")
    if cap_lower == "terminal" or server_lower == "terminal":
        domains.append("terminal")
    if not domains and cap_lower:
        domains.append(cap_lower)

    # --- Specialized communication / media actions (checked first for orthogonality) ---
    is_terminal_tool = "terminal" in domains
    is_filesystem_tool = "filesystem" in domains
    is_memory_tool = "memory" in domains
    is_browser_tool = "browser" in domains

    if ({"audio", "voice"} & name_words) and ({"send", "post", "share", "upload"} & name_words):
        actions.append("send_audio")
        roles.append(
            "Sends an audio clip or spoken voice recording to a recipient."
        )
    elif "reaction" in name_words or "emoji" in param_word_set:
        actions.append("react_message")
        roles.append(
            "Adds or removes an emoji reaction on a specific existing message."
        )
    elif "mark" in name_words and "read" in name_words:
        actions.append("mark_read")
        roles.append(
            "Marks messages as read and dispatches read receipts."
        )
    elif "download" in name_words and (
        {"media", "attachment", "file"} & (name_words | primary_words)
    ):
        actions.append("download_media")
        roles.append(
            "Downloads media attachments from a message to local storage."
        )
    elif (
        ({"send", "upload", "share"} & name_words)
        and (
            "file" in name_words
            or "media" in param_word_set
            or ("file" in param_word_set and "path" in param_word_set)
        )
        and not is_filesystem_tool
    ):
        actions.append("send_file")
        roles.append(
            "Uploads and sends a local media or document file attachment (image, video, PDF) to a recipient."
        )
    elif (
        ({"send", "post", "reply", "broadcast", "notify", "publish"} & name_words)
        and not is_terminal_tool
        and not is_browser_tool
    ) or (
        "communication" in domains
        and ({"send", "post", "reply"} & primary_words)
        and ({"message", "text", "update"} & (name_words | param_word_set | primary_words))
    ):
        actions.append("send_message")
        roles.append(
            "Sends, posts, shares, or delivers a text message, status update, announcement, "
            "summary, key points, or comparison to a contact, person, channel, or group chat."
        )

    # --- Contact / recipient lookup ---
    if (
        ({"contact", "contacts", "person", "people", "recipient", "member", "user"} & name_words)
        and ({"search", "find", "get", "lookup", "list", "resolve", "direct"} & name_words)
    ) or (
        "communication" in domains
        and "contact" in primary_words
        and ({"search", "look", "find", "lookup"} & primary_words)
    ):
        actions.append("resolve_contact")
        roles.append(
            "Searches and resolves contact names, people, phone numbers, and direct recipient "
            "identifiers before sending messages or checking conversations."
        )

    # --- Chat / conversation / group discovery ---
    has_group_signal = (
        "is_group" in full_desc
        or "group" in name_words
        or "groups" in name_words
        or "channel" in name_words
        or "channels" in name_words
    )
    if (
        ({"chat", "chats", "group", "groups", "channel", "channels", "room", "rooms", "conversation", "conversations"} & name_words)
        and ({"list", "search", "find", "get", "discover", "browse"} & name_words)
        and "contact" not in name_words
        and "message" not in name_words
        and "messages" not in name_words
    ):
        actions.append("discover_chats_groups")
        if has_group_signal or "chats" in name_words or "chat" in name_words or "channels" in name_words:
            roles.append(
                "Lists, filters, and discovers chats, conversations, channels, and group chats; "
                "identifies groups and resolves group or chat identifiers (JIDs) needed to post "
                "updates or share information with a group."
            )
        else:
            roles.append(
                "Discovers and retrieves conversation or room metadata."
            )

    # --- Reading message history ---
    if (
        ({"message", "messages", "interaction", "context", "history"} & name_words)
        and ({"list", "get", "read", "search", "fetch", "recent", "last"} & (name_words | primary_words))
        and "send_message" not in actions
        and "mark_read" not in actions
    ):
        actions.append("read_messages")
        roles.append(
            "Reads, lists, and searches past message history and conversation context."
        )

    # --- Web content / URL / article extraction ---
    is_url_extractor = (
        ({"scrape", "extract", "crawl"} & name_words)
        or ("contents" in name_words and "web_research" in domains)
        or ("url" in name_words and ({"read", "fetch", "get"} & name_words))
        or (
            "web_research" in domains
            and ({"url", "urls"} & param_word_set)
            and "query" not in param_word_set
        )
        or (
            ({"scrape", "extract"} & primary_words)
            and ({"url", "urls", "webpage", "article", "page", "content"} & (primary_words | param_word_set))
        )
    )
    if is_url_extractor:
        actions.append("extract_url_content")
        roles.append(
            "Fetches, scrapes, reads, and extracts clean text content from a provided URL, "
            "webpage, link, or online article so its content can be analyzed or summarized."
        )

    # --- Web search / topic & product research ---
    is_web_search = (
        (
            "web_research" in domains
            and ({"search", "research", "find", "similar"} & (name_words | primary_words))
            and not is_url_extractor
        )
        or (
            "web" in name_words and "search" in name_words
        )
        or (
            ({"product", "products", "company", "paper"} & name_words)
            and ({"search", "research", "compare"} & (name_words | primary_words))
        )
    )
    if is_web_search:
        actions.append("web_search_research")
        if {"product", "products"} & (name_words | set(re.findall(r"[a-z0-9]+", full_desc))):
            roles.append(
                "Performs web search and research to investigate "
                "current topics, gather key facts, find and compare products, specifications, "
                "pricing, reviews, and authoritative sources."
            )
        else:
            roles.append(
                "Searches the web for real-time information, current events, topic research, "
                "facts, and product or entity comparisons."
            )

    # --- Local filesystem actions ---
    if is_filesystem_tool:
        if {"write", "create", "edit", "save", "update", "move"} & name_words:
            actions.append("write_local_file")
            roles.append("Writes, creates, or updates files on the local filesystem disk.")
        elif {"list", "directory", "folder", "tree"} & name_words:
            actions.append("list_local_directory")
            roles.append("Lists files and subdirectories in a local filesystem directory path.")
        elif {"read", "get", "head", "tail"} & name_words:
            actions.append("read_local_file")
            roles.append("Reads file contents from a local filesystem path on disk.")
        elif {"delete", "remove"} & name_words:
            actions.append("delete_local_file")
            roles.append("Deletes a file or directory from the local disk.")

    # --- Memory / knowledge graph actions ---
    if is_memory_tool:
        if {"delete", "remove", "forget"} & (name_words | primary_words):
            actions.append("delete_memory")
            roles.append("Deletes stored entities, observations, or relations from persistent memory.")
        elif {"create", "add", "store", "save"} & (name_words | primary_words):
            actions.append("write_memory")
            roles.append("Creates and stores entities, facts, or observations in persistent memory.")
        else:
            actions.append("read_memory")
            roles.append("Searches and retrieves stored facts, entities, and relationships from persistent memory.")

    # --- Browser UI automation ---
    if is_browser_tool:
        actions.append("browser_automation")
        roles.append(
            "Controls a live web browser to navigate pages, click UI elements, fill inputs, "
            "or capture accessibility snapshots."
        )

    # --- Terminal / shell execution ---
    if is_terminal_tool:
        actions.append("terminal_execution")
        roles.append(
            "Manages local PTY terminal sessions to type shell commands, send keystrokes, "
            "and read CLI command output."
        )

    # --- Generic fallback for arbitrary external MCP tools ---
    if not actions:
        if {"delete", "remove", "destroy", "drop"} & name_words:
            actions.append("delete_resource")
            roles.append(f"Deletes or removes {humanize_identifier(meta.tool_name)} resources in {meta.server}.")
        elif {"create", "write", "update", "insert", "add", "set"} & name_words:
            actions.append("mutate_resource")
            roles.append(f"Creates or updates data via {humanize_identifier(meta.tool_name)} in {meta.server}.")
        elif {"search", "find", "query", "lookup", "list", "get", "read", "analyze", "summarize"} & (name_words | primary_words):
            actions.append("query_resource")
            roles.append(
                f"Queries, retrieves, or analyzes {humanize_identifier(meta.capability)} data "
                f"using {humanize_identifier(meta.tool_name)} on {meta.server}."
            )
        else:
            actions.append("general_operation")
            roles.append(
                f"Executes {humanize_identifier(meta.tool_name)} within capability "
                f"{humanize_identifier(meta.capability)} on server {meta.server}."
            )

    return tuple(dict.fromkeys(actions)), tuple(dict.fromkeys(domains)), tuple(dict.fromkeys(roles))


def build_semantic_profile(meta: ToolMetadata) -> SemanticToolProfile:
    """Build a canonical ``SemanticToolProfile`` for any ``ToolMetadata``."""
    human_name = humanize_identifier(meta.tool_name) or meta.tool_name
    human_cap = humanize_identifier(meta.capability) or "general"
    param_names, required_names, params_summary = _extract_schema_details(meta.input_schema)
    actions, domains, roles = _infer_semantic_facets(meta, param_names)

    raw_description = (meta.description or "").strip()
    cleaned_description = re.split(r"\n\s*Returns:\s*\n", raw_description, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned_description = re.sub(
        r"instead of[^.!?\n]*[.?]?|if it errors[^.!?\n]*[.?]?|do not use for[^.!?\n]*[.?]?",
        " ",
        cleaned_description,
        flags=re.IGNORECASE,
    )
    cleaned_description = " ".join(cleaned_description.split()).strip()
    desc_line = cleaned_description if cleaned_description else f"{human_name} tool on {meta.server} ({human_cap})."
    req_line = ", ".join(required_names) if required_names else "none"
    roles_line = " ".join(roles)
    facets_line = ", ".join((*domains, *actions))

    profile_lines = [
        f"Tool: {meta.name} ({human_name})",
        f"MCP Server: {meta.server} | Capability: {human_cap}",
        f"Description: {desc_line}",
        f"Parameters: {params_summary} | Required: {req_line}",
        f"Semantic Facets: {facets_line}",
        f"Workflow Role: {roles_line}",
    ]
    text = "\n".join(profile_lines)

    return SemanticToolProfile(
        scoped_name=meta.name,
        tool_name=meta.tool_name,
        server=meta.server,
        capability=meta.capability,
        humanized_name=human_name,
        description=cleaned_description,
        parameters_summary=params_summary,
        action_facets=actions,
        domain_facets=domains,
        workflow_roles=roles,
        text=text,
    )


def format_semantic_profile(meta: ToolMetadata) -> str:
    """Return the encoded semantic profile text for ``meta``."""
    return build_semantic_profile(meta).text


# ---------------------------------------------------------------------------
# Embedding Abstraction & Default nomic-embed-text:latest Ollama Embedder
# ---------------------------------------------------------------------------

class ToolEmbedder(abc.ABC):
    """Interface for encoding semantic tool profiles and user queries."""

    model_name: str = DEFAULT_EMBEDDING_MODEL

    @abc.abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode one or more semantic tool profile strings into float vectors."""
        raise NotImplementedError

    @abc.abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Encode a natural-language user query into a float vector."""
        raise NotImplementedError


class EmbeddingUnavailable(RuntimeError):
    """The embedding backend failed recently and is cooling down."""


# Failure cooldowns shared by embedders that talk to the same host and model.
_embedding_outages: dict[Any, float] = {}


class OllamaEmbedder(ToolEmbedder):
    """
    Default embedder encoding tool profiles and queries with
    ``nomic-embed-text:latest`` via the Ollama client.

    Never probes models beforehand. Calls are time-limited, and after a failure
    further calls are skipped for ``EMBEDDING_RETRY_SECONDS`` so that discovery
    falls back to its deterministic leg without waiting on every request.
    """

    def __init__(
        self,
        model: str = DEFAULT_EMBEDDING_MODEL,
        *,
        host: str | None = None,
        client: Any | None = None,
    ) -> None:
        self.model = model or DEFAULT_EMBEDDING_MODEL
        self.model_name = self.model
        self._host = host
        self._client = client
        self._outage_key: Any = (host, self.model) if client is None else id(self)

    def _get_client(self) -> Any:
        if self._client is None:
            from ollama import Client
            if self._host:
                self._client = Client(host=self._host, timeout=EMBEDDING_TIMEOUT_SECONDS)
            else:
                self._client = Client(timeout=EMBEDDING_TIMEOUT_SECONDS)
        return self._client

    def retry_now(self) -> None:
        """End the cooldown, because the user asked to try again."""
        _embedding_outages.pop(self._outage_key, None)

    def _embed(self, payload: str | list[str]) -> Any:
        if time.monotonic() < _embedding_outages.get(self._outage_key, 0.0):
            raise EmbeddingUnavailable(f"{self.model} is cooling down after a failure.")
        try:
            response = self._get_client().embed(model=self.model, input=payload)
        except Exception as exc:
            _embedding_outages[self._outage_key] = time.monotonic() + EMBEDDING_RETRY_SECONDS
            logger.warning(
                "Semantic tool search is unavailable (%s: %s). Using deterministic search only; "
                "retrying in %.0fs. Check that Ollama is running and '%s' is pulled.",
                type(exc).__name__, exc, EMBEDDING_RETRY_SECONDS, self.model,
            )
            raise
        if _embedding_outages.pop(self._outage_key, None) is not None:
            logger.info("Semantic tool search recovered (%s).", self.model)
        return response

    @staticmethod
    def _extract_vectors(response: Any) -> list[list[float]]:
        embeddings = getattr(response, "embeddings", None)
        if embeddings is None and isinstance(response, Mapping):
            embeddings = response.get("embeddings")
        if embeddings is None:
            raise ValueError("Ollama embed response did not contain 'embeddings'.")
        return [[float(x) for x in vec] for vec in embeddings]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        response = self._embed(list(texts))
        vectors = self._extract_vectors(response)
        if len(vectors) != len(texts):
            raise ValueError(
                f"Expected {len(texts)} embeddings from {self.model}, got {len(vectors)}."
            )
        return vectors

    def embed_query(self, text: str) -> list[float]:
        response = self._embed(text)
        vectors = self._extract_vectors(response)
        if not vectors:
            raise ValueError(f"Empty query embedding returned from {self.model}.")
        return vectors[0]


class CallableEmbedder(ToolEmbedder):
    """Adapter wrapping a deterministic ``Callable[[str], Sequence[float]]``."""

    def __init__(
        self,
        fn: Callable[[str], Sequence[float]],
        *,
        model_name: str = "callable-embedder",
    ) -> None:
        self._fn = fn
        self.model_name = model_name

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in self._fn(text)] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in self._fn(text)]


def coerce_embedder(
    embedder: ToolEmbedder | Callable[[str], Sequence[float]] | None,
) -> ToolEmbedder:
    """Normalize an optional embedder or callable into a ``ToolEmbedder``."""
    if embedder is None:
        return OllamaEmbedder(model=DEFAULT_EMBEDDING_MODEL)
    if isinstance(embedder, ToolEmbedder):
        return embedder
    if callable(embedder):
        return CallableEmbedder(embedder)
    raise TypeError(f"Unsupported embedder type: {type(embedder)!r}")


# ---------------------------------------------------------------------------
# Local QdrantDB Vector Index
# ---------------------------------------------------------------------------

def _point_id(scoped_name: str) -> str:
    """Deterministic UUID for a scoped tool name inside QdrantDB."""
    return str(uuid.uuid5(_POINT_NAMESPACE, scoped_name))


class QdrantToolIndex:
    """
    Local QdrantDB vector index storing encoded semantic profiles for tools.

    Populated automatically during tool registration and application startup.
    """

    def __init__(
        self,
        *,
        embedder: ToolEmbedder | Callable[[str], Sequence[float]] | None = None,
        qdrant_client: QdrantClient | None = None,
        qdrant_path: str | Path | None = None,
        qdrant_url: str | None = None,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        score_threshold: float = DEFAULT_SEMANTIC_SCORE_THRESHOLD,
        relative_score_ratio: float = DEFAULT_RELATIVE_SCORE_RATIO,
    ) -> None:
        self._embedder: ToolEmbedder = coerce_embedder(embedder)
        self._collection_name = collection_name or DEFAULT_COLLECTION_NAME
        self._score_threshold = score_threshold
        self._relative_score_ratio = relative_score_ratio
        self._vector_size: int | None = None
        self._indexed_names: set[str] = set()
        self._pending_names: set[str] = set()
        self._orphans_pruned = False
        # Local Qdrant is not thread-safe, and tools can be synced while a search runs.
        self._lock = threading.RLock()
        self._client = self._init_client(
            qdrant_client=qdrant_client,
            qdrant_path=qdrant_path,
            qdrant_url=qdrant_url,
        )
        self._sync_existing_collection()

    @staticmethod
    def _init_client(
        *,
        qdrant_client: QdrantClient | None,
        qdrant_path: str | Path | None,
        qdrant_url: str | None,
    ) -> QdrantClient:
        if qdrant_client is not None:
            return qdrant_client

        resolved_url = qdrant_url or os.environ.get("JARVIS_QDRANT_URL")
        if resolved_url:
            return QdrantClient(url=resolved_url)

        resolved_path = qdrant_path or os.environ.get("JARVIS_QDRANT_PATH")
        if resolved_path:
            path_obj = Path(resolved_path)
            path_obj.mkdir(parents=True, exist_ok=True)
            try:
                return QdrantClient(path=str(path_obj))
            except RuntimeError as exc:
                logger.warning(
                    "Qdrant storage path '%s' is locked (%s); using in-memory local Qdrant.",
                    path_obj,
                    exc,
                )
                return QdrantClient(":memory:")

        return QdrantClient(":memory:")

    def _sync_existing_collection(self) -> None:
        """Detect vector size if the Qdrant collection already exists on disk."""
        try:
            if self._client.collection_exists(self._collection_name):
                info = self._client.get_collection(self._collection_name)
                vectors_cfg = info.config.params.vectors
                size = getattr(vectors_cfg, "size", None)
                if isinstance(size, int) and size > 0:
                    self._vector_size = size
        except Exception as exc:
            logger.debug("Could not inspect existing Qdrant collection: %s", exc)

    @property
    def client(self) -> QdrantClient:
        return self._client

    @property
    def collection_name(self) -> str:
        return self._collection_name

    @property
    def embedder(self) -> ToolEmbedder:
        return self._embedder

    @property
    def indexed_tool_names(self) -> set[str]:
        return set(self._indexed_names)

    def _ensure_collection(self, vector_size: int) -> None:
        if vector_size <= 0:
            raise ValueError("Embedding vector must be non-empty.")

        exists = self._client.collection_exists(self._collection_name)
        if exists and self._vector_size == vector_size:
            return

        if exists and self._vector_size is not None and self._vector_size != vector_size:
            self._client.delete_collection(self._collection_name)
            self._indexed_names.clear()

        if not self._client.collection_exists(self._collection_name):
            self._client.create_collection(
                collection_name=self._collection_name,
                vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
            )
        self._vector_size = vector_size

    @staticmethod
    def _build_payload(meta: ToolMetadata, profile: SemanticToolProfile) -> dict[str, Any]:
        return {
            "name": meta.name,
            "server": meta.server,
            "tool_name": meta.tool_name,
            "capability": meta.capability,
            "description": meta.description,
            "parameters": meta.parameter_names,
            "action_facets": list(profile.action_facets),
            "domain_facets": list(profile.domain_facets),
            "semantic_profile": profile.text,
            "enabled": bool(meta.enabled),
            "available": bool(meta.available),
        }

    def index_tool(
        self,
        meta: ToolMetadata,
        profile: SemanticToolProfile | None = None,
    ) -> bool:
        """Encode and upsert a single tool's semantic profile into QdrantDB."""
        return self.index_tools([meta], {meta.name: profile} if profile else None) == 1

    def index_tools(
        self,
        tools: Sequence[ToolMetadata],
        profiles: Mapping[str, SemanticToolProfile] | None = None,
    ) -> int:
        """Batch-encode and upsert semantic profiles for multiple tools into QdrantDB."""
        tool_list = list(tools)
        if not tool_list:
            return 0

        resolved_profiles: list[SemanticToolProfile] = [
            (profiles.get(meta.name) if profiles else None) or build_semantic_profile(meta)
            for meta in tool_list
        ]
        texts = [prof.text for prof in resolved_profiles]

        try:
            vectors = [
                vector
                for start in range(0, len(texts), EMBEDDING_BATCH_SIZE)
                for vector in self._embedder.embed_documents(texts[start:start + EMBEDDING_BATCH_SIZE])
            ]
        except Exception as exc:
            self._pending_names.update(meta.name for meta in tool_list)
            logger.log(
                logging.DEBUG if isinstance(exc, EmbeddingUnavailable) else logging.WARNING,
                "Deferred semantic indexing for %d tool(s) (%s): %s",
                len(tool_list),
                self._embedder.model_name,
                exc,
            )
            return 0

        if not vectors:
            return 0

        points = [
            PointStruct(
                id=_point_id(meta.name),
                vector=vec,
                payload=self._build_payload(meta, prof),
            )
            for meta, prof, vec in zip(tool_list, resolved_profiles, vectors)
        ]
        try:
            with self._lock:
                self._ensure_collection(len(vectors[0]))
                self._client.upsert(collection_name=self._collection_name, points=points)
        except Exception as exc:
            self._pending_names.update(meta.name for meta in tool_list)
            logger.warning("Could not write %d tool(s) to the Qdrant index: %s", len(tool_list), exc)
            return 0

        for meta in tool_list:
            self._indexed_names.add(meta.name)
            self._pending_names.discard(meta.name)

        return len(points)

    def remove_tool(self, name: str) -> None:
        """Delete a tool vector from QdrantDB when unregistered."""
        self._indexed_names.discard(name)
        self._pending_names.discard(name)
        try:
            with self._lock:
                if not self._client.collection_exists(self._collection_name):
                    return
                self._client.delete(
                    collection_name=self._collection_name,
                    points_selector=PointIdsList(points=[_point_id(name)]),
                )
        except Exception as exc:
            logger.debug("Failed to delete tool '%s' from Qdrant index: %s", name, exc)

    def update_tool_state(self, meta: ToolMetadata) -> None:
        """Update enabled/available flags in QdrantDB payload."""
        self.update_tools_state([meta])

    def update_tools_state(self, tools: Iterable[ToolMetadata]) -> None:
        try:
            if not self._client.collection_exists(self._collection_name):
                return
        except Exception as exc:
            logger.warning("Could not reach the Qdrant index: %s", exc)
            return
        for meta in tools:
            if meta.name not in self._indexed_names:
                continue
            try:
                with self._lock:
                    self._client.set_payload(
                        collection_name=self._collection_name,
                        payload={
                            "enabled": bool(meta.enabled),
                            "available": bool(meta.available),
                        },
                        points=[_point_id(meta.name)],
                    )
            except Exception as exc:
                logger.debug("Failed to update Qdrant payload for '%s': %s", meta.name, exc)

    def clear(self) -> None:
        """Remove all indexed vectors and reset the local Qdrant collection."""
        with self._lock:
            if self._client.collection_exists(self._collection_name):
                self._client.delete_collection(self._collection_name)
            self._vector_size = None
            self._indexed_names.clear()
            self._pending_names.clear()

    def set_embedder(
        self,
        embedder: ToolEmbedder | Callable[[str], Sequence[float]],
        tools: Iterable[ToolMetadata] = (),
        profiles: Mapping[str, SemanticToolProfile] | None = None,
    ) -> None:
        """Replace the active embedder and immediately re-index registered tools."""
        self._embedder = coerce_embedder(embedder)
        if self._client.collection_exists(self._collection_name):
            self._client.delete_collection(self._collection_name)
        self._vector_size = None
        self._indexed_names.clear()
        self._pending_names.clear()
        tool_list = list(tools)
        if tool_list:
            self.index_tools(tool_list, profiles)

    def _prune_orphans(self, registered_names: set[str]) -> None:
        """Once per process, drop stored vectors for tools that are no longer registered.

        A persistent collection can outlive the tools it describes, and such
        points would otherwise fill the top-k results and then be discarded.
        """
        if self._orphans_pruned:
            return
        self._orphans_pruned = True
        orphan_ids: list[Any] = []
        offset: Any = None
        while True:
            points, offset = self._client.scroll(
                collection_name=self._collection_name,
                limit=256,
                offset=offset,
                with_payload=["name"],
                with_vectors=False,
            )
            orphan_ids.extend(
                point.id for point in points
                if (point.payload or {}).get("name") not in registered_names
            )
            if offset is None:
                break
        if orphan_ids:
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=PointIdsList(points=orphan_ids),
            )
            logger.info("Removed %d stale tool(s) from the Qdrant index.", len(orphan_ids))

    def ensure_indexed(
        self,
        tools: Iterable[ToolMetadata],
        profiles: Mapping[str, SemanticToolProfile] | None = None,
    ) -> None:
        """Index any registered tools that are not yet present in QdrantDB."""
        missing = [
            meta
            for meta in tools
            if meta.name not in self._indexed_names or meta.name in self._pending_names
        ]
        if missing:
            self.index_tools(missing, profiles)

    @staticmethod
    def _matches_substring_constraints(meta: ToolMetadata, request: "DiscoveryRequest") -> bool:
        if request.tool_name is not None:
            target = request.tool_name.lower()
            if target not in meta.tool_name.lower() and target not in meta.name.lower():
                return False
        if request.description is not None:
            if request.description.lower() not in (meta.description or "").lower():
                return False
        if request.parameter_name is not None:
            if request.parameter_name.lower() not in " ".join(meta.parameter_names).lower():
                return False
        return True

    def search(
        self,
        registry: "ToolRegistry",
        request: "DiscoveryRequest",
        *,
        limit: int = 5,
    ) -> list[tuple[ToolMetadata, float]]:
        """
        Retrieve up to ``limit`` (default 5) semantic tool candidates from QdrantDB.
        """
        query_text = (request.query or "").strip()
        if not query_text or limit <= 0:
            return []

        eligible_tools = registry.get_tools(
            servers=request.servers or None,
            capabilities=request.capabilities or None,
            enabled_only=request.enabled_only,
            available_only=request.available_only,
        )
        if not eligible_tools:
            return []

        try:
            self.ensure_indexed(eligible_tools, registry.semantic_profiles)
            if not self._client.collection_exists(self._collection_name):
                return []
            with self._lock:
                self._prune_orphans({meta.name for meta in registry.get_tools()})
        except Exception as exc:
            logger.warning("Could not prepare the Qdrant index for search: %s", exc)
            return []

        try:
            query_vector = self._embedder.embed_query(query_text)
        except Exception as exc:
            logger.debug("Semantic query embedding unavailable (%s): %s", self._embedder.model_name, exc)
            return []

        if not query_vector or all(float(v) == 0.0 for v in query_vector):
            return []

        conditions: list[FieldCondition] = []
        if request.enabled_only:
            conditions.append(FieldCondition(key="enabled", match=MatchValue(value=True)))
        if request.available_only:
            conditions.append(FieldCondition(key="available", match=MatchValue(value=True)))
        if request.servers:
            conditions.append(FieldCondition(key="server", match=MatchAny(any=list(request.servers))))
        if request.capabilities:
            conditions.append(FieldCondition(key="capability", match=MatchAny(any=list(request.capabilities))))

        if (
            request.tool_name is not None
            or request.description is not None
            or request.parameter_name is not None
        ):
            allowed_names = [
                meta.name
                for meta in eligible_tools
                if self._matches_substring_constraints(meta, request)
            ]
            if not allowed_names:
                return []
            conditions.append(FieldCondition(key="name", match=MatchAny(any=allowed_names)))

        qdrant_filter = Filter(must=conditions) if conditions else None

        try:
            with self._lock:
                response = self._client.query_points(
                    collection_name=self._collection_name,
                    query=query_vector,
                    query_filter=qdrant_filter,
                    limit=limit,
                    score_threshold=self._score_threshold,
                    with_payload=True,
                )
        except Exception as exc:
            logger.warning("Qdrant search failed; using deterministic results only: %s", exc)
            return []

        points = list(response.points or [])
        if not points:
            return []

        top_score = float(points[0].score)
        relative_floor = max(self._score_threshold, top_score * self._relative_score_ratio)

        hits: list[tuple[ToolMetadata, float]] = []
        seen: set[str] = set()
        for point in points:
            score = float(point.score)
            if score < relative_floor:
                continue
            payload = point.payload or {}
            name = payload.get("name")
            if not isinstance(name, str) or name in seen:
                continue
            meta = registry.get_tool(name)
            if meta is None:
                continue
            if request.enabled_only and not meta.enabled:
                continue
            if request.available_only and not meta.available:
                continue
            seen.add(name)
            hits.append((meta, score))

        return hits[:limit]


__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "DEFAULT_COLLECTION_NAME",
    "DEFAULT_SEMANTIC_SCORE_THRESHOLD",
    "SemanticToolProfile",
    "build_semantic_profile",
    "format_semantic_profile",
    "humanize_identifier",
    "ToolEmbedder",
    "OllamaEmbedder",
    "CallableEmbedder",
    "EmbeddingUnavailable",
    "coerce_embedder",
    "QdrantToolIndex",
]
