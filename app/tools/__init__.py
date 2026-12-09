"""
app.tools — Tool Registry package
==================================
Exposes the global ``tool_registry`` singleton and hybrid QdrantDB semantic +
deterministic tool discovery components.
"""

from app.tools.discovery import (
    DEFAULT_TOP_K_DETERMINISTIC,
    DEFAULT_TOP_K_SEMANTIC,
    DeterministicToolDiscovery,
    DiscoveryRequest,
    DiscoveryResult,
    HybridToolDiscovery,
    SemanticToolDiscovery,
    ToolDiscovery,
    tool_discovery,
)
from app.tools.gateway import (
    GatewaySearchRequest,
    GatewaySearchResponse,
    JarvisToolGateway,
)
from app.tools.models import ToolMetadata, ToolMetadataError, ToolSnapshot
from app.tools.registry import ToolRegistry
from app.tools.semantic import (
    DEFAULT_COLLECTION_NAME,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_SEMANTIC_SCORE_THRESHOLD,
    CallableEmbedder,
    OllamaEmbedder,
    QdrantToolIndex,
    SemanticToolProfile,
    ToolEmbedder,
    build_semantic_profile,
    format_semantic_profile,
)

# Global singleton — the single canonical tool catalog for Jarvis.
tool_registry: ToolRegistry = ToolRegistry()

__all__ = [
    "ToolRegistry",
    "ToolMetadata",
    "ToolMetadataError",
    "ToolSnapshot",
    "ToolDiscovery",
    "DiscoveryRequest",
    "DiscoveryResult",
    "DeterministicToolDiscovery",
    "SemanticToolDiscovery",
    "HybridToolDiscovery",
    "DEFAULT_TOP_K_SEMANTIC",
    "DEFAULT_TOP_K_DETERMINISTIC",
    "DEFAULT_EMBEDDING_MODEL",
    "DEFAULT_COLLECTION_NAME",
    "DEFAULT_SEMANTIC_SCORE_THRESHOLD",
    "SemanticToolProfile",
    "build_semantic_profile",
    "format_semantic_profile",
    "ToolEmbedder",
    "OllamaEmbedder",
    "CallableEmbedder",
    "QdrantToolIndex",
    "tool_discovery",
    "tool_registry",
    "GatewaySearchRequest",
    "GatewaySearchResponse",
    "JarvisToolGateway",
]
