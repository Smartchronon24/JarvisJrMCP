"""
Tool Registry
=============
The single source of truth for all discovered MCP tools in Jarvis, backed by
hybrid QdrantDB semantic + deterministic tool retrieval.

Architecture position
---------------------
::

    MCP Servers
         |
    MCP Client  (connects, calls, manages sessions)
         |
    Tool Discovery / Registration  (list_tools from each server)
         |
    TOOL REGISTRY + QDRANT VECTOR INDEX  <-- this module
         |
    Hybrid Retrieval (Top 5 Semantic + Top 5 Deterministic Union)
         |
    Tool Selection / Filtering
         |
    Agent / Worker
         |
    MCP Client -> Tool Execution

The registry is a catalog, indexing, and retrieval layer.
It does NOT execute tools. The MCP client (JarvisAgent) remains
responsible for all MCP connections and tool calls.
"""

from __future__ import annotations

import time

import logging
import re
import threading
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence, Union

from qdrant_client import QdrantClient

from jarvismcp.retrieval.discovery import (
    DEFAULT_TOP_K_DETERMINISTIC,
    DEFAULT_TOP_K_SEMANTIC,
    DeterministicToolDiscovery,
    DiscoveryRequest,
    DiscoveryResult,
    HybridToolDiscovery,
)
from jarvismcp.catalog.models import ToolMetadata, ToolMetadataError, ToolSnapshot, guess_capability
from jarvismcp.retrieval.semantic import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_SEMANTIC_SCORE_THRESHOLD,
    QdrantToolIndex,
    SemanticToolProfile,
    ToolEmbedder,
    build_semantic_profile,
)

logger = logging.getLogger("jarvis.tool_registry")

# ---------------------------------------------------------------------------
# Capability classification
# ---------------------------------------------------------------------------
# Deterministic mapping: MCP server name -> capability bucket.

_SERVER_CAPABILITY_MAP: dict[str, str] = {
    "memory": "memory",
    "filesystem": "filesystem",
    "playwright": "browser",
    "exa": "web_research",
    "tavily": "web_research",
    "firecrawl": "web_research",
    "whatsapp": "communication",
    "terminal": "terminal",
}

_DEFAULT_CAPABILITY = "general"


def _classify_server(server_name: str) -> str:
    """Return the capability bucket for a given server name."""
    return guess_capability(server_name)


_STOP_WORDS = {
    "a", "an", "and", "any", "are", "as", "at", "be", "by", "can",
    "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "if", "in", "into", "is", "it", "its", "just", "my", "name", "not",
    "of", "on", "or", "our", "should", "that", "the", "their", "them",
    "then", "there", "these", "they", "this", "those", "to", "tool", "up",
    "was", "we", "were", "what", "when", "where", "which", "who", "why",
    "will", "with", "would", "you", "your",
}


def _normalize_token(token: str) -> str:
    """Normalize common word variants to keep matching deterministic and lightweight."""
    value = token.lower().strip()
    if not value:
        return value
    if value.endswith("ies") and len(value) > 4:
        return value[:-3] + "y"
    if value.endswith("sses") and len(value) > 5:
        return value[:-2]
    if value.endswith("s") and not value.endswith("ss") and len(value) > 3:
        return value[:-1]
    return value


def _tokenize(value: str | None) -> set[str]:
    """Return a deterministic token set for text matching."""
    if not value:
        return set()
    tokens = {
        _normalize_token(token)
        for token in re.findall(r"[a-z0-9_]+", value.lower())
        if token and token not in _STOP_WORDS
    }
    return {token for token in tokens if token}


def _matches_term(candidate: str | None, target: str | None) -> bool:
    """Match a field against a target using normalized substring semantics."""
    if target is None:
        return True
    candidate_text = (candidate or "").lower()
    target_text = (target or "").lower().strip()
    if not target_text:
        return True
    return target_text in candidate_text


class ToolRegistry:
    """
    Canonical catalog of all discovered MCP tools, paired with an automatic
    local QdrantDB semantic vector index.
    """

    def __init__(
        self,
        *,
        embedder: ToolEmbedder | Callable[[str], Sequence[float]] | None = None,
        qdrant_client: QdrantClient | None = None,
        qdrant_path: str | Path | None = None,
        qdrant_url: str | None = None,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        semantic_score_threshold: float = DEFAULT_SEMANTIC_SCORE_THRESHOLD,
        semantic_limit: int = DEFAULT_TOP_K_SEMANTIC,
        deterministic_limit: int = DEFAULT_TOP_K_DETERMINISTIC,
    ) -> None:
        # Writers replace these dicts and never change them in place, so a search
        # running in another thread always reads one complete catalog.
        self._tools: dict[str, ToolMetadata] = {}
        self._profiles: dict[str, SemanticToolProfile] = {}
        self._write_lock = threading.RLock()
        # Kept apart from the tools, so re-registering can't switch a server back on.
        self._disabled_servers: set[str] = set()
        self._semantic_index = QdrantToolIndex(
            embedder=embedder,
            qdrant_client=qdrant_client,
            qdrant_path=qdrant_path,
            qdrant_url=qdrant_url,
            collection_name=collection_name,
            score_threshold=semantic_score_threshold,
        )
        self._discovery = HybridToolDiscovery(
            semantic_limit=semantic_limit,
            deterministic_limit=deterministic_limit,
        )
        logger.info("ToolRegistry initialised with Qdrant semantic index.")

    # ------------------------------------------------------------------
    # Semantic Profile & Vector Index Accessors
    # ------------------------------------------------------------------

    @property
    def semantic_index(self) -> QdrantToolIndex:
        """Return the QdrantDB vector index managed by this registry."""
        return self._semantic_index

    @property
    def semantic_profiles(self) -> Mapping[str, SemanticToolProfile]:
        """Return a read-only view of semantic profiles keyed by scoped tool name."""
        return self._profiles

    def get_semantic_profile(self, name: str) -> str | None:
        """Return the semantic profile text for a registered tool, if present."""
        profile = self._profiles.get(name)
        return profile.text if profile is not None else None

    def get_semantic_profile_object(self, name: str) -> SemanticToolProfile | None:
        """Return the structured SemanticToolProfile for a registered tool."""
        return self._profiles.get(name)

    def set_embedder(
        self,
        embedder: ToolEmbedder | Callable[[str], Sequence[float]],
    ) -> None:
        """Replace the embedding backend and immediately re-index registered tools."""
        self._semantic_index.set_embedder(
            embedder,
            tools=self._tools.values(),
            profiles=self._profiles,
        )

    # ------------------------------------------------------------------
    # Registration (automatically populates local QdrantDB vector index)
    # ------------------------------------------------------------------

    def register_tool(self, metadata: ToolMetadata) -> None:
        """Add or replace a tool in the registry and index its semantic profile."""
        if metadata.name in self._tools:
            logger.debug("Replacing existing registry entry: %s", metadata.name)
        profile = build_semantic_profile(metadata)
        self._store([metadata], {metadata.name: profile})
        self._semantic_index.index_tool(metadata, profile)
        logger.debug(
            "Registered tool: %s [server=%s, capability=%s]",
            metadata.name,
            metadata.server,
            metadata.capability,
        )

    def register_tools(self, tools: Iterable[ToolMetadata]) -> None:
        """Bulk register multiple tools and batch-index their semantic profiles."""
        tool_list = list(tools)
        if not tool_list:
            return
        profiles = {metadata.name: build_semantic_profile(metadata) for metadata in tool_list}
        self._store(tool_list, profiles)
        for metadata in tool_list:
            logger.debug(
                "Registered tool: %s [server=%s, capability=%s]",
                metadata.name,
                metadata.server,
                metadata.capability,
            )
        self._semantic_index.index_tools(tool_list, self._profiles)

    def _store(
        self,
        tools: Iterable[ToolMetadata],
        profiles: Mapping[str, SemanticToolProfile],
        remove: Iterable[str] = (),
    ) -> None:
        with self._write_lock:
            catalog, all_profiles = dict(self._tools), dict(self._profiles)
            for name in remove:
                catalog.pop(name, None)
                all_profiles.pop(name, None)
            for meta in tools:
                if meta.server in self._disabled_servers:
                    meta.enabled = False
                catalog[meta.name] = meta
            all_profiles.update(profiles)
            self._tools, self._profiles = catalog, all_profiles

    def replace_server(
        self,
        server: str,
        named_tools: Iterable[tuple[str, object]],
        *,
        capability: str | None = None,
        exposed: bool = True,
    ) -> dict[str, object]:
        """Make ``named_tools`` the server's whole catalog, embedding only what changed.

        ``named_tools`` pairs the name models see with the MCP tool. Returns what was
        added, changed, removed and skipped, and the scoped names now registered.
        """
        before = {meta.name: meta for meta in self._tools.values() if meta.server == server}
        after: dict[str, ToolMetadata] = {}
        skipped: list[str] = []
        for exposed_name, tool in named_tools:
            try:
                meta = self._build_mcp_metadata(
                    server, tool, available=True, enabled=True, capability=capability
                )
                if meta.input_schema.get("type", "object") != "object":
                    raise ToolMetadataError("input schema must describe an object")
                meta.name = f"{server}__{exposed_name}"
                meta.exposed = exposed
                previous = before.get(meta.name)
                if previous is not None:
                    meta.enabled = previous.enabled
                # Built here so that a tool the profiler can't handle only skips itself.
                build_semantic_profile(meta)
            except Exception as exc:
                logger.warning("Skipping unusable tool from '%s': %s", server, exc)
                skipped.append(exposed_name)
                continue
            after[meta.name] = meta

        def content(meta: ToolMetadata) -> tuple:
            return meta.tool_name, meta.description, meta.input_schema, meta.capability

        added = [name for name in after if name not in before]
        removed = [name for name in before if name not in after]
        changed = [name for name in after if name in before and content(before[name]) != content(after[name])]

        self._store(
            after.values(),
            {name: build_semantic_profile(meta) for name, meta in after.items()},
            remove=removed,
        )
        # A changed tool loses its old vector first: if embedding fails, it is then
        # known to be missing and gets retried, instead of matching on stale text.
        for name in (*removed, *changed):
            self._semantic_index.remove_tool(name)
        indexed = self._semantic_index.indexed_tool_names
        missing = [meta for name, meta in after.items() if name not in indexed]
        if missing:
            self._semantic_index.index_tools(missing, self._profiles)
        self._semantic_index.update_tools_state(
            [meta for name, meta in after.items() if name in indexed]
        )
        return {
            "names": list(after),
            "added": len(added),
            "changed": len(changed),
            "removed": len(removed),
            "skipped": skipped,
            "indexed": len(self._semantic_index.indexed_tool_names & set(after)),
        }

    def remove_server(self, server: str) -> int:
        """Forget a server, its tools, their vectors and its on/off setting."""
        names = [meta.name for meta in self._tools.values() if meta.server == server]
        with self._write_lock:
            self._disabled_servers.discard(server)
            self._store((), {}, remove=names)
        for name in names:
            self._semantic_index.remove_tool(name)
        return len(names)

    def retry_indexing(self) -> None:
        """Let the next indexing attempt through, even just after an embedding failure."""
        retry = getattr(self._semantic_index.embedder, "retry_now", None)
        if retry:
            retry()

    def register_mcp_tool(
        self,
        server_name: str,
        mcp_tool: object,
        *,
        available: bool = True,
        enabled: bool = True,
        capability: str | None = None,
    ) -> ToolMetadata:
        """
        Convenience method: build a ``ToolMetadata`` from a raw MCP tool
        object, register it, and populate the QdrantDB vector index.
        """
        meta = self._build_mcp_metadata(
            server_name, mcp_tool, available=available, enabled=enabled, capability=capability
        )
        self.register_tool(meta)
        return meta

    @staticmethod
    def _build_mcp_metadata(
        server_name: str,
        mcp_tool: object,
        *,
        available: bool,
        enabled: bool,
        capability: str | None = None,
    ) -> ToolMetadata:
        """Validate a raw MCP tool object and build its ``ToolMetadata``."""
        raw_name = getattr(mcp_tool, "name", None)
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ToolMetadataError("MCP tool name must be a non-empty string")
        raw_name = raw_name.strip()
        server_name = str(server_name).strip()
        if not server_name:
            raise ToolMetadataError("MCP server name must be a non-empty string")
        description: str = getattr(mcp_tool, "description", "") or ""

        # Preserve the raw schema verbatim
        input_schema = getattr(mcp_tool, "inputSchema", None)
        if input_schema is None:
            input_schema = getattr(mcp_tool, "input_schema", None)
        if input_schema is None:
            input_schema = {}
        if not isinstance(input_schema, dict):
            raise ToolMetadataError("MCP tool input schema must be an object")

        scoped_name = f"{server_name}__{raw_name}"
        if capability is None:
            capability = _classify_server(server_name)

        meta = ToolMetadata(
            name=scoped_name,
            server=server_name,
            tool_name=raw_name,
            capability=capability,
            description=description,
            input_schema=input_schema,
            enabled=enabled,
            available=available,
        )
        return meta

    def register_mcp_tools(
        self,
        server_tools: Iterable[tuple[str, object]],
        *,
        available: bool = True,
        enabled: bool = True,
    ) -> list[ToolMetadata]:
        """Batch-build ``ToolMetadata`` from ``(server_name, mcp_tool)`` pairs and index in QdrantDB."""
        metas: list[ToolMetadata] = []
        for server_name, mcp_tool in server_tools:
            try:
                metas.append(
                    self._build_mcp_metadata(
                        server_name, mcp_tool, available=available, enabled=enabled
                    )
                )
            except ToolMetadataError as exc:
                # One malformed tool must not stop the rest of the catalog loading.
                logger.warning("Skipping invalid tool from '%s': %s", server_name, exc)
        if metas:
            self.register_tools(metas)
        return metas

    def unregister_tool(self, name: str) -> bool:
        """Remove a tool from the registry and Qdrant index. Returns True if it existed."""
        existed = name in self._tools
        self._store((), {}, remove=[name])
        if existed:
            self._semantic_index.remove_tool(name)
            logger.debug("Removed tool: %s", name)
        return existed

    def remove_tool(self, name: str) -> bool:
        """Alias for unregister_tool to preserve backward compatibility."""
        return self.unregister_tool(name)

    def clear(self) -> None:
        """Remove all tools and clear the local QdrantDB vector index."""
        with self._write_lock:
            self._tools, self._profiles = {}, {}
            self._disabled_servers.clear()
        self._semantic_index.clear()

    # ------------------------------------------------------------------
    # State Management (synchronized with QdrantDB payload)
    # ------------------------------------------------------------------

    def enable_tool(self, name: str) -> bool:
        """Enable a tool by its scoped name."""
        if name in self._tools:
            meta = self._tools[name]
            meta.enabled = True
            self._semantic_index.update_tool_state(meta)
            logger.info("Tool enabled: %s", name)
            return True
        logger.warning("enable_tool: unknown tool '%s'", name)
        return False

    def disable_tool(self, name: str) -> bool:
        """Disable a tool by its scoped name."""
        if name in self._tools:
            meta = self._tools[name]
            meta.enabled = False
            self._semantic_index.update_tool_state(meta)
            logger.info("Tool disabled: %s", name)
            return True
        logger.warning("disable_tool: unknown tool '%s'", name)
        return False

    def set_server_enabled(self, server_name: str, enabled: bool) -> int:
        """Bulk enable/disable all tools belonging to a server."""
        updated: list[ToolMetadata] = []
        with self._write_lock:
            (self._disabled_servers.discard if enabled else self._disabled_servers.add)(server_name)
            for meta in self._tools.values():
                if meta.server == server_name:
                    meta.enabled = enabled
                    updated.append(meta)
        if updated:
            self._semantic_index.update_tools_state(updated)
        logger.info(
            "Server '%s' set to %s (%d tools affected).",
            server_name,
            "enabled" if enabled else "disabled",
            len(updated),
        )
        return len(updated)

    def set_server_available(self, server_name: str, available: bool) -> int:
        """Bulk mark all tools from a server as available/unavailable."""
        updated: list[ToolMetadata] = []
        for meta in self._tools.values():
            if meta.server == server_name:
                meta.available = available
                updated.append(meta)
        if updated:
            self._semantic_index.update_tools_state(updated)
        return len(updated)

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def get_tool(self, name: str) -> ToolMetadata | None:
        """Look up a single tool by its scoped name."""
        return self._tools.get(name)

    def get_tools(
        self,
        *,
        servers: Union[str, Iterable[str], None] = None,
        capabilities: Union[str, Iterable[str], None] = None,
        enabled_only: bool = False,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Return a filtered list of registered tools."""
        if isinstance(servers, str):
            srv_set = {servers}
        elif servers is not None:
            server_values = tuple(servers)
            srv_set = set(server_values) if server_values else None
        else:
            srv_set = None

        if isinstance(capabilities, str):
            cap_set = {capabilities}
        elif capabilities is not None:
            cap_values = tuple(capabilities)
            cap_set = set(cap_values) if cap_values else None
        else:
            cap_set = None

        results: list[ToolMetadata] = []
        for meta in self._tools.values():
            if srv_set is not None and meta.server not in srv_set:
                continue
            if cap_set is not None and meta.capability not in cap_set:
                continue
            if enabled_only and not meta.enabled:
                continue
            if available_only and not meta.available:
                continue
            results.append(meta)
        return results

    def list_tools(
        self,
        *,
        server: str | None = None,
        capability: str | None = None,
        enabled_only: bool = False,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Backward compatibility alias for get_tools."""
        return self.get_tools(
            servers=server,
            capabilities=capability,
            enabled_only=enabled_only,
            available_only=available_only,
        )

    def __len__(self) -> int:
        """Return the number of registered tools."""
        return len(self._tools)

    def __iter__(self):
        return iter(self._tools.values())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._tools

    def get_tools_for_server(
        self,
        server: str,
        *,
        enabled_only: bool = True,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Return all tools belonging to the given server name."""
        return self.get_tools(servers=server, enabled_only=enabled_only, available_only=available_only)

    def get_tools_for_servers(
        self,
        servers: Iterable[str] | str | None,
        *,
        enabled_only: bool = True,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Return all tools belonging to the given server set."""
        if servers is None:
            return []
        if isinstance(servers, str):
            return self.get_tools(servers=servers, enabled_only=enabled_only, available_only=available_only)
        server_values = tuple(servers)
        if not server_values:
            return []
        return self.get_tools(servers=server_values, enabled_only=enabled_only, available_only=available_only)

    def get_tools_for_capability(
        self,
        capability: str,
        *,
        enabled_only: bool = True,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Return all tools that belong to the given capability bucket."""
        return self.get_tools(capabilities=capability, enabled_only=enabled_only, available_only=available_only)

    def get_tools_for_capabilities(
        self,
        capabilities: Iterable[str] | str | None,
        *,
        enabled_only: bool = True,
        available_only: bool = False,
    ) -> list[ToolMetadata]:
        """Return all tools belonging to the given capability set."""
        if capabilities is None:
            return []
        if isinstance(capabilities, str):
            return self.get_tools(capabilities=capabilities, enabled_only=enabled_only, available_only=available_only)
        capability_values = tuple(capabilities)
        if not capability_values:
            return []
        return self.get_tools(capabilities=capability_values, enabled_only=enabled_only, available_only=available_only)

    def get_enabled_tool_names(
        self,
        *,
        server: str | None = None,
        capability: str | None = None,
    ) -> set[str]:
        """Return the enabled tool names for the requested server/capability."""
        return {
            meta.name
            for meta in self.get_tools(
                servers=server,
                capabilities=capability,
                enabled_only=True,
            )
        }

    # ------------------------------------------------------------------
    # Hybrid Semantic + Deterministic Discovery
    # ------------------------------------------------------------------

    def discover_tools(
        self,
        query: str | None = None,
        *,
        capabilities: Iterable[str] | None = None,
        servers: Iterable[str] | None = None,
        tool_name: str | None = None,
        description: str | None = None,
        parameter_name: str | None = None,
        enabled_only: bool = True,
        available_only: bool = True,
    ) -> list[ToolMetadata]:
        """Discover candidate tools via the active hybrid discovery strategy."""
        request = DiscoveryRequest(
            query=query or "",
            capabilities=tuple(capabilities) if capabilities is not None else (),
            servers=tuple(servers) if servers is not None else (),
            tool_name=tool_name,
            description=description,
            parameter_name=parameter_name,
            enabled_only=enabled_only,
            available_only=available_only,
        )
        return self.discover(request).candidates

    def search_tools(
        self,
        query: str,
        *,
        capabilities: Iterable[str] | None = None,
        servers: Iterable[str] | None = None,
        enabled_only: bool = True,
        available_only: bool = True,
        tool_name: str | None = None,
        description: str | None = None,
        parameter_name: str | None = None,
    ) -> list[ToolMetadata]:
        """Retrieve relevant tools using hybrid Qdrant semantic + deterministic search."""
        if not query and not any((capabilities, servers, tool_name, description, parameter_name)):
            return []
        return self.discover_tools(
            query=query,
            capabilities=capabilities,
            servers=servers,
            tool_name=tool_name,
            description=description,
            parameter_name=parameter_name,
            enabled_only=enabled_only,
            available_only=available_only,
        )

    def semantic_status(self) -> dict[str, object]:
        """Say whether tool search is really hybrid right now, for the UI."""
        from jarvismcp.retrieval import semantic

        total = len(self.get_tools())
        index = getattr(self, "semantic_index", None)
        indexed = len(index.indexed_tool_names) if index else 0
        down = any(time.monotonic() < until for until in semantic._embedding_outages.values())
        return {
            "mode": "keyword" if down or not indexed else "hybrid",
            "indexed": indexed,
            "total": total,
        }

    def search_tools_by_group(
        self,
        query: str,
        server_groups: Iterable[Iterable[str]],
        *,
        enabled_only: bool = True,
        available_only: bool = True,
    ) -> list[ToolMetadata]:
        """Search each group of servers separately and merge the results in order.

        A request can span capabilities ("search the web and save it to a file"). In one
        shared search, the capability with more tools or stronger wording fills every slot.
        """
        merged: dict[str, ToolMetadata] = {}
        for servers in server_groups:
            for tool in self.search_tools(
                query,
                servers=servers,
                enabled_only=enabled_only,
                available_only=available_only,
            ):
                merged.setdefault(tool.name, tool)
        return list(merged.values())

    def retrieve_tools(
        self,
        query: str,
        *,
        capabilities: Iterable[str] | None = None,
        servers: Iterable[str] | None = None,
        enabled_only: bool = True,
        available_only: bool = True,
    ) -> list[ToolMetadata]:
        """Retrieve the deduplicated union of top-5 semantic and top-5 deterministic tools."""
        return self.search_tools(
            query=query,
            capabilities=capabilities,
            servers=servers,
            enabled_only=enabled_only,
            available_only=available_only,
        )

    def set_discovery_strategy(self, strategy: object) -> None:
        """Replace the discovery implementation used by this registry."""
        self._discovery = strategy  # type: ignore[assignment]

    def discover(self, request: DiscoveryRequest) -> DiscoveryResult:
        """Run the current discovery strategy against this registry."""
        return self._discovery.discover(self, request)

    def find_tools(self, *args, **kwargs) -> list[ToolMetadata]:
        """Alias for discover_tools for clearer discovery semantics."""
        return self.discover_tools(*args, **kwargs)

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------

    def create_snapshot(
        self,
        *,
        servers: Iterable[str] | None = None,
        capabilities: Iterable[str] | None = None,
    ) -> ToolSnapshot:
        """Create an immutable ToolSnapshot containing only eligible, enabled tools."""
        tools = self.get_tools(servers=servers, capabilities=capabilities, enabled_only=True)
        return ToolSnapshot(tools=tools)

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def all_servers(self) -> list[str]:
        """Return a sorted list of all known server names."""
        return sorted({meta.server for meta in self._tools.values()})

    def all_capabilities(self) -> list[str]:
        """Return a sorted list of all known capability buckets."""
        return sorted({meta.capability for meta in self._tools.values()})

    def summary(self) -> dict:
        """Return a structured summary of the current registry state."""
        servers: dict[str, list[str]] = {}
        for meta in self._tools.values():
            servers.setdefault(meta.server, []).append(meta.name)

        capabilities: dict[str, list[str]] = {}
        for meta in self._tools.values():
            capabilities.setdefault(meta.capability, []).append(meta.name)

        return {
            "total_tools": len(self._tools),
            "enabled_tools": sum(1 for m in self._tools.values() if m.enabled),
            "disabled_tools": sum(1 for m in self._tools.values() if not m.enabled),
            "unavailable_tools": sum(1 for m in self._tools.values() if not m.available),
            "indexed_tools": len(self._semantic_index.indexed_tool_names),
            "embedding_model": self._semantic_index.embedder.model_name,
            "servers": {srv: sorted(tools) for srv, tools in sorted(servers.items())},
            "capabilities": {cap: sorted(tools) for cap, tools in sorted(capabilities.items())},
        }
