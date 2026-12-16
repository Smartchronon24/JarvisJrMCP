"""
app.tools — how Jarvis uses the jarvismcp package
=================================================
Creates the one registry and selector Jarvis uses, and gives them Jarvis's
Ollama host, selector model and bookkeeping. The tool logic is in jarvismcp/.
"""

import time

from jarvismcp.retrieval.discovery import (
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
from jarvismcp.access.gateway import (
    GatewaySearchRequest,
    GatewaySearchResponse,
    JarvisToolGateway,
)
from jarvismcp.catalog.models import ToolMetadata, ToolMetadataError, ToolSnapshot
from jarvismcp.catalog.registry import ToolRegistry
from jarvismcp.retrieval.semantic import (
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

from jarvismcp.retrieval.selector import DeterministicToolSelector, LLMToolSelector
from config.settings import OLLAMA_HOST


def _complete_selection(messages: list[dict]) -> object:
    """Run the selector role's model and record what it cost."""
    from app.bookkeeping.service import bookkeeping_service
    from app.llm import get_model_config, get_provider

    config = get_model_config("selector")
    provider = get_provider(config.provider)
    request = {"model": config.model, "messages": messages, "tools": None, "stream": False}
    started = time.time()
    try:
        response = provider.chat(**request, response_format="json")
    except TypeError:
        # Some providers don't support response_format.
        response = provider.chat(**request)
    bookkeeping_service.record_llm_response(
        "selector", getattr(provider, "name", config.provider), config.model, response, started
    )
    return response


# The single tool catalog and selector of Jarvis.
tool_registry: ToolRegistry = ToolRegistry(embedder=OllamaEmbedder(host=OLLAMA_HOST))
selector: LLMToolSelector = LLMToolSelector(fallback=DeterministicToolSelector(), complete=_complete_selection)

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
    "selector",
    "GatewaySearchRequest",
    "GatewaySearchResponse",
    "JarvisToolGateway",
]
