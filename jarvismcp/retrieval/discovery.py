"""Tool discovery boundary — Deterministic, Qdrant Semantic, and Hybrid strategies.

This module defines the provider-neutral discovery abstraction used to turn a
registry catalog into a candidate set for downstream tool selection and worker
execution.

Default strategy (``HybridToolDiscovery``):
- Retrieves up to the top 5 semantic candidates from QdrantDB
- Retrieves up to the top 5 deterministic candidates from registry metadata
- Returns the deduplicated union of both result sets
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

from jarvismcp.catalog.models import ToolMetadata
from jarvismcp.retrieval.semantic import SemanticToolProfile, build_semantic_profile, humanize_identifier

if TYPE_CHECKING:
    from jarvismcp.catalog.registry import ToolRegistry

DEFAULT_TOP_K_SEMANTIC = 5
DEFAULT_TOP_K_DETERMINISTIC = 5


@dataclass(frozen=True)
class DiscoveryRequest:
    """Context needed to ask the registry for relevant candidate tools."""

    query: str = ""
    capabilities: tuple[str, ...] = ()
    servers: tuple[str, ...] = ()
    tool_name: str | None = None
    description: str | None = None
    parameter_name: str | None = None
    enabled_only: bool = True
    available_only: bool = True


@dataclass(frozen=True)
class DiscoveryResult:
    """Candidate set produced by discovery for downstream selection/execution."""

    request: DiscoveryRequest
    candidates: list[ToolMetadata]
    matched_terms: dict[str, list[str]] = field(default_factory=dict)
    semantic_candidates: list[ToolMetadata] = field(default_factory=list)
    deterministic_candidates: list[ToolMetadata] = field(default_factory=list)
    semantic_scores: dict[str, float] = field(default_factory=dict)
    total_candidates: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "matched_terms", dict(self.matched_terms or {}))
        object.__setattr__(self, "semantic_candidates", list(self.semantic_candidates or []))
        object.__setattr__(self, "deterministic_candidates", list(self.deterministic_candidates or []))
        object.__setattr__(self, "semantic_scores", dict(self.semantic_scores or {}))
        object.__setattr__(self, "total_candidates", len(self.candidates))


class ToolDiscovery(ABC):
    """Abstract boundary for candidate discovery from registry metadata."""

    @abstractmethod
    def discover(self, registry: "ToolRegistry", request: DiscoveryRequest) -> DiscoveryResult:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Tokenization & Intent Helpers for Deterministic Discovery
# ---------------------------------------------------------------------------

def _normalize_token(token: str) -> str:
    value = token.lower().strip()
    if not value:
        return value
    if value.endswith("ies") and len(value) > 4:
        return value[:-3] + "y"
    if value.endswith("sses") and len(value) > 5:
        return value[:-2]
    if value.endswith("s") and not value.endswith("ss") and not value.endswith("us") and len(value) > 3:
        return value[:-1]
    return value


_GENERIC_SYNONYMS: dict[str, str] = {
    "msg": "message",
    "msgs": "message",
    "message": "message",
    "messages": "message",
    "chat": "chat",
    "chats": "chat",
    "conversation": "chat",
    "conversations": "chat",
    "contact": "contact",
    "contacts": "contact",
    "person": "contact",
    "people": "contact",
    "phone": "contact",
    "search": "find",
    "searches": "find",
    "find": "find",
    "finds": "find",
    "lookup": "find",
    "locate": "find",
    "read": "view",
    "reads": "view",
    "view": "view",
    "views": "view",
    "show": "view",
    "shows": "view",
    "inspect": "view",
    "check": "view",
    "checks": "view",
    "recent": "latest",
    "latest": "latest",
    "new": "latest",
    "send": "send",
    "sends": "send",
    "post": "send",
    "posts": "send",
    "share": "send",
    "shares": "send",
    "broadcast": "send",
    "deliver": "send",
    "reply": "send",
    "replies": "send",
    "replied": "send",
    "fetch": "get",
    "get": "get",
    "gets": "get",
    "retrieve": "get",
    "retrieves": "get",
    "scrape": "extract",
    "scrapes": "extract",
    "extract": "extract",
    "extracts": "extract",
    "webpage": "url",
    "link": "url",
    "open": "navigate",
    "opens": "navigate",
    "visit": "navigate",
    "browse": "navigate",
    "run": "execute",
    "runs": "execute",
}


_STOP_WORDS = {
    "a", "about", "all", "also", "an", "and", "any", "are", "as", "at", "be",
    "been", "both", "but", "by", "can", "could", "did", "do", "does", "for",
    "from", "give", "had", "has", "have", "her", "here", "him", "his", "how",
    "if", "in", "into", "is", "it", "its", "just", "key", "make", "me", "more",
    "my", "name", "need", "not", "of", "on", "one", "only", "or", "other",
    "our", "out", "over", "please", "point", "points", "quick", "short",
    "should", "so", "some", "such", "take", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "those", "through",
    "to", "tool", "tools", "up", "use", "using", "via", "want", "was", "we",
    "were", "what", "when", "where", "which", "while", "who", "why", "will",
    "with", "would", "you", "your",
}


def _normalize_query_token(token: str) -> str:
    normalized = _normalize_token(token)
    if not normalized:
        return ""
    return _GENERIC_SYNONYMS.get(normalized, normalized)


def _tokenize(value: str | None, *, split_identifiers: bool = True) -> set[str]:
    if not value:
        return set()
    lower_val = value.lower()
    raw_identifiers = re.findall(r"[a-z0-9_]+", lower_val)
    sources: tuple[str, ...]
    if split_identifiers:
        human_words = re.findall(r"[a-z0-9]+", humanize_identifier(value))
        sources = (*raw_identifiers, *human_words)
    else:
        sources = tuple(raw_identifiers)

    tokens: set[str] = set()
    for tok in sources:
        if not tok or tok in _STOP_WORDS:
            continue
        norm = _normalize_query_token(tok)
        if norm and norm not in _STOP_WORDS:
            tokens.add(norm)
    return tokens


def _raw_words(value: str | None) -> set[str]:
    if not value:
        return set()
    return set(re.findall(r"[a-z0-9]+", humanize_identifier(value)))


def _strip_caveat_clauses(description: str | None) -> str:
    """Keep primary tool description + args while stripping return footnotes and negative caveats."""
    if not description:
        return ""
    # Strip Returns: section footnotes (e.g. 'chats already read on the phone')
    cleaned = re.split(r"\n\s*Returns:\s*\n", description, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = re.sub(
        r"instead of[^.!?\n]*|if it errors[^.!?\n]*|do not use for[^.!?\n]*",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned


@dataclass(frozen=True)
class _QueryIntentSignals:
    outbound_message: bool
    read_messages: bool
    group_target: bool
    contact_target: bool
    url_extraction: bool
    web_research: bool
    product_comparison: bool
    local_file: bool
    memory_access: bool
    terminal_exec: bool
    browser_ui: bool
    audio_voice: bool
    file_attachment: bool
    reaction_emoji: bool
    read_receipt: bool
    download_media: bool
    destructive_delete: bool


def _strip_urls(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"https?://\S+|www\.\S+", " ", text, flags=re.IGNORECASE)


def _analyze_query_intents(query: str) -> _QueryIntentSignals:
    raw_lower = (query or "").lower()
    has_url = bool(re.search(r"https?://|www\.", raw_lower))
    q_no_url = _strip_urls(query)
    q_lower = q_no_url.lower()
    words = _raw_words(q_no_url)
    url_nouns = {"article", "articles", "webpage", "webpages", "url", "urls", "link", "links"}
    url_verbs = {
        "summarize", "summary", "extract", "scrape", "crawl",
        "fetch", "read", "provided", "given", "digest",
    }
    url_extraction = (
        has_url
        or bool({"scrape", "crawl"} & words)
        or (bool(url_nouns & words) and bool(url_verbs & words))
        or bool(re.search(r"\b(?:blog\s+post|web\s+page)\b", q_lower) and (url_verbs & words))
    )

    outbound_verbs = {
        "send", "sends", "sending", "posting", "sharing", "broadcast", "deliver",
        "notify", "announce", "reply", "replies",
    }
    ambiguous_verb = r"(?:post|share|text|ping)\b(?!\s+(?:office|file|files|editor|box|message|screen|my\s+screen))"
    outbound_message = (
        bool(outbound_verbs & words)
        or bool(re.search(rf"(?:^\s*|\b(?:and|then|please|to)\s+){ambiguous_verb}", q_lower))
        or bool(
            re.search(
                r"\b(?:drop|leave|put|write)\b.{0,35}\b(?:update|note|message|summary|announcement|comparison)\b",
                q_lower,
            )
        )
        or bool(re.search(r"\blet\b.{0,35}\bknow\b", q_lower))
        or bool(re.search(r"\bmessage\s+(?:the|a|an|my|this|that|it|them|him|her)\b", q_lower))
    )

    read_messages = bool(
        re.search(
            r"\b(?:read|list|show|view|check|get|find|search|recent|latest|last|unread)\b"
            r".{0,25}\b(?:message|messages|msg|msgs|conversation|conversations|interaction|history)\b",
            q_lower,
        )
        # "what did alex say", but not "what did i tell you", which is about memory.
        or re.search(r"\b(?:did|has)\s+(?!i\b|you\b)[a-z0-9_]+\s+(?:say|said|text|reply|write|tell)\b", q_lower)
    )

    group_words = {"group", "groups", "channel", "channels", "room", "rooms"}
    collective_words = {"team", "squad", "club", "crew", "family", "org", "department"}
    comm_context = outbound_message or bool({"whatsapp", "chat", "chats", "slack", "telegram"} & words)
    group_target = bool(group_words & words) or (bool(collective_words & words) and comm_context)

    explicit_contact_words = {
        "contact", "contacts", "person", "people", "friend",
        "colleague", "phone", "recipient",
    }
    contact_target = (
        bool(explicit_contact_words & words)
        or (outbound_message and group_target)
        or (
            outbound_message
            and (
                bool({"whatsapp", "group", "groups"} & words)
                or bool(re.search(r"\b(?:to|with)\s+[a-z0-9_@]+", q_lower))
            )
        )
    )

    comparison_words = {
        "compare", "comparing", "comparison", "comparisons", "versus", "vs",
        "specs", "specifications", "pricing", "price", "prices", "review", "reviews",
        "pros", "cons", "differences",
    }
    product_comparison = bool(comparison_words & words) or (
        bool({"product", "products"} & words)
        and bool({"search", "find", "compare", "best", "look", "lookup", "research"} & words)
    )

    research_words = {
        "research", "researching", "investigate", "investigating", "explore", "exploring",
        "news", "breakthrough", "breakthroughs",
        "development", "developments", "trend", "trends", "topic", "topics",
        "online", "web", "internet",
    }
    current_affairs = bool(re.search(r"\bcurrent\s+(?:events?|news|prices?|state\s+of|trends?)\b", q_lower))
    recency_research = (
        bool({"latest", "recent", "today"} & words)
        and not read_messages
        and not bool({"file", "files", "commit", "memory", "schedule", "calendar", "appointment"} & words)
    )
    web_research = product_comparison or bool(research_words & words) or current_affairs or recency_research

    has_file_ext = bool(re.search(r"\b\w+\.(?:md|txt|json|py|js|ts|csv|yaml|yml|log|toml|xml|html)\b", q_lower))
    local_file_words = {"file", "files", "folder", "folders", "directory", "directories", "disk", "path", "filesystem"}
    send_file_comm = outbound_message and bool({"whatsapp", "slack", "telegram", "recipient", "caption"} & words)
    local_file = has_file_ext or (bool(local_file_words & words) and not send_file_comm)

    memory_words = {
        "memory", "memories", "remember", "recall", "recollect", "stored",
        "entity", "entities", "graph", "observation", "observations",
        "preference", "preferences",
    }
    memory_access = bool(memory_words & words) or bool(re.search(r"\bknow\s+about\s+me\b|\bfact(?:s)?\s+about\b", q_lower))

    terminal_words = {
        "terminal", "shell", "command", "commands", "cli", "bash", "sh",
        "pytest", "npm", "pip", "git", "script", "session", "stdout",
        "run", "execute", "test", "tests", "server", "install", "build", "compile",
    }
    terminal_exec = bool(terminal_words & words) or bool(
        re.search(r"\b(?:run|execute)\s+(?:a\s+)?(?:python|node|shell|bash|command|test)", q_lower)
    )

    browser_words = {
        "browser", "playwright", "click", "fill", "navigate", "screenshot",
        "snapshot", "dom", "tab", "login", "open", "visit", "browse",
        "website", "webpage", "site", "page", "youtube",
    }
    browser_ui = (
        bool(browser_words & words)
        or bool(re.search(r"\bgo\s+to\b", q_lower))
        or bool(re.search(r"\b[a-z0-9-]+\.(?:com|org|net|io|dev|ai)\b", q_lower))
    )

    audio_voice = bool({"audio", "voice", "ogg", "mp3", "wav", "recording", "spoken"} & words)
    file_attachment = bool(
        {"file", "files", "attachment", "attachments", "image", "photo", "picture", "video", "pdf", "document", "media", "caption"}
        & words
    )
    reaction_emoji = bool({"react", "reaction", "reactions", "emoji", "emojis"} & words)
    read_receipt = bool({"unread", "receipt", "receipts"} & words) or bool(
        re.search(r"\bmark\b.{0,20}\bread\b", q_lower)
    )
    download_media = bool({"download", "downloads", "downloading"} & words)
    destructive_delete = bool({"delete", "remove", "forget", "destroy", "erase", "drop"} & words) and not bool(
        re.search(r"\bdrop\b.{0,25}\b(?:update|note|message|line)\b", q_lower)
    )

    return _QueryIntentSignals(
        outbound_message=outbound_message,
        read_messages=read_messages,
        group_target=group_target,
        contact_target=contact_target,
        url_extraction=url_extraction,
        web_research=web_research,
        product_comparison=product_comparison,
        local_file=local_file,
        memory_access=memory_access,
        terminal_exec=terminal_exec,
        browser_ui=browser_ui,
        audio_voice=audio_voice,
        file_attachment=file_attachment,
        reaction_emoji=reaction_emoji,
        read_receipt=read_receipt,
        download_media=download_media,
        destructive_delete=destructive_delete,
    )


# ---------------------------------------------------------------------------
# Deterministic Tool Discovery (Top-5 Deterministic Leg)
# ---------------------------------------------------------------------------

class DeterministicToolDiscovery(ToolDiscovery):
    """Deterministic metadata & intent-facet discovery returning up to top-k candidates."""

    def __init__(self, *, limit: int | None = DEFAULT_TOP_K_DETERMINISTIC, intent_rules: bool = True) -> None:
        # Off where the caller is a model that already wrote what it wants as a search.
        self.intent_rules = intent_rules
        self.limit = limit

    def _candidate_terms(self, meta: ToolMetadata) -> dict[str, set[str]]:
        return {
            "name": _tokenize(meta.name),
            "tool_name": _tokenize(meta.tool_name),
            "server": _tokenize(meta.server),
            "capability": _tokenize(meta.capability),
            "description": _tokenize(_strip_caveat_clauses(meta.description)),
            "parameters": _tokenize(" ".join(meta.parameter_names)),
        }

    @staticmethod
    def _is_explicitly_named(meta: ToolMetadata, q_lower: str) -> bool:
        if meta.name and meta.name.lower() in q_lower:
            return True
        raw_tool = (meta.tool_name or "").lower()
        if len(raw_tool) >= 3 and ("_" in raw_tool or len(raw_tool) >= 5):
            if re.search(rf"\b{re.escape(raw_tool)}\b", q_lower):
                return True
        return False

    def _is_disqualified_by_modality_or_domain(
        self,
        meta: ToolMetadata,
        profile: SemanticToolProfile,
        signals: _QueryIntentSignals,
        has_enabled_send_tool: bool,
    ) -> bool:
        facets = set(profile.action_facets)
        domains = set(profile.domain_facets)

        if "send_audio" in facets and not signals.audio_voice:
            return True
        if "send_file" in facets and not signals.file_attachment:
            return True
        if "react_message" in facets and not signals.reaction_emoji:
            return True
        if "mark_read" in facets and not signals.read_receipt:
            return True
        if "download_media" in facets and not signals.download_media:
            return True
        if ("delete_memory" in facets or "delete_local_file" in facets or "delete_resource" in facets) and not signals.destructive_delete:
            return True
        if "terminal" in domains and not signals.terminal_exec:
            return True
        if "browser" in domains and not signals.browser_ui:
            return True

        other_domain_active = (
            signals.url_extraction
            or signals.web_research
            or signals.outbound_message
            or signals.memory_access
            or signals.group_target
        )
        if "filesystem" in domains and not signals.local_file and other_domain_active:
            return True

        non_memory_domain_active = (
            signals.url_extraction
            or signals.web_research
            or signals.outbound_message
            or signals.local_file
            or signals.group_target
        )
        if "memory" in domains and not signals.memory_access and non_memory_domain_active:
            return True

        if (
            "extract_url_content" in facets
            and "web_search_research" not in facets
            and signals.web_research
            and not signals.url_extraction
        ):
            return True

        if (
            "web_search_research" in facets
            and "extract_url_content" not in facets
            and not signals.web_research
            and (
                signals.url_extraction
                or signals.outbound_message
                or signals.local_file
                or signals.memory_access
                or signals.group_target
            )
        ):
            return True

        if (
            "read_messages" in facets
            and "send_message" not in facets
            and signals.outbound_message
            and not signals.read_messages
            and has_enabled_send_tool
        ):
            return True

        return False

    def _facet_alignment(
        self,
        meta: ToolMetadata,
        profile: SemanticToolProfile,
        signals: _QueryIntentSignals,
        *,
        has_product_capable_tool: bool = False,
        has_explicit_general_search_terms: bool = False,
    ) -> tuple[int, list[str]]:
        facets = set(profile.action_facets)
        bonus = 0
        matched_facets: list[str] = []

        if signals.outbound_message and "send_message" in facets:
            bonus += 22
            matched_facets.append("intent:send_message")

        if signals.group_target and "discover_chats_groups" in facets:
            bonus += 22
            matched_facets.append("intent:group_discovery")

        if signals.contact_target and "resolve_contact" in facets:
            # Direct search_contacts is primary over secondary helpers like get_contact_chats
            if "search" in meta.tool_name.lower() or "lookup" in meta.tool_name.lower():
                bonus += 20
            else:
                bonus += 10
            matched_facets.append("intent:contact_lookup")

        if signals.read_messages and "read_messages" in facets:
            bonus += 18
            matched_facets.append("intent:read_messages")

        if signals.url_extraction and "extract_url_content" in facets:
            bonus += 24
            matched_facets.append("intent:url_extraction")

        if signals.web_research and not (signals.url_extraction and not signals.product_comparison):
            if "web_search_research" in facets:
                is_product_tool = (
                    meta.server.lower() == "exa"
                    or "product" in meta.tool_name.lower()
                    or "compare" in (meta.description or "").lower()
                    or "product" in (meta.description or "").lower()
                )
                pure_product_compare = (
                    signals.product_comparison
                    and not has_explicit_general_search_terms
                )
                if not pure_product_compare or is_product_tool or not has_product_capable_tool:
                    bonus += 22
                    if signals.product_comparison and is_product_tool:
                        bonus += 6
                    matched_facets.append("intent:web_research")

        if signals.local_file:
            if {"read_local_file", "write_local_file", "list_local_directory"} & facets:
                bonus += 14
                matched_facets.append("intent:filesystem")

        if signals.terminal_exec and "terminal_execution" in facets:
            bonus += 14
            matched_facets.append("intent:terminal")

        if signals.browser_ui and "browser_automation" in facets:
            bonus += 14
            matched_facets.append("intent:browser")

        if signals.memory_access:
            if signals.destructive_delete and "delete_memory" in facets:
                bonus += 18
                matched_facets.append("intent:memory_delete")
            elif not signals.destructive_delete and ({"read_memory", "write_memory"} & facets):
                bonus += 14
                matched_facets.append("intent:memory")

        return bonus, matched_facets

    def discover(self, registry: "ToolRegistry", request: DiscoveryRequest) -> DiscoveryResult:
        candidates = registry.get_tools(
            servers=request.servers,
            capabilities=request.capabilities,
            enabled_only=request.enabled_only,
            available_only=request.available_only,
        )

        has_query = bool((request.query or "").strip())
        if (
            not has_query
            and request.tool_name is None
            and request.description is None
            and request.parameter_name is None
            and not request.capabilities
            and not request.servers
        ):
            return DiscoveryResult(request=request, candidates=[])

        q_lower = (request.query or "").lower()
        query_for_tokens = _strip_urls(request.query) if re.search(r"https?://|www\.", q_lower) else request.query
        query_terms = _tokenize(query_for_tokens, split_identifiers=False)
        if request.tool_name is not None:
            query_terms |= _tokenize(request.tool_name, split_identifiers=False)
        if request.description is not None:
            query_terms |= _tokenize(request.description)
        if request.parameter_name is not None:
            query_terms |= _tokenize(request.parameter_name)

        signals = _analyze_query_intents(request.query) if has_query and self.intent_rules else None
        if signals is not None and not signals.outbound_message:
            # "post" and "share" normalize to "send", but "blog post" is not a send request.
            query_terms.discard("send")
        profiles: dict[str, SemanticToolProfile] = {}
        has_enabled_send_tool = False
        has_product_capable_tool = False
        q_raw_words = _raw_words(_strip_urls(request.query)) if has_query else set()
        has_explicit_general_search_terms = bool(
            {"research", "web", "news", "current", "latest", "recent", "today", "online", "internet"}
            & q_raw_words
        )
        if signals is not None:
            for meta in candidates:
                prof = registry.get_semantic_profile_object(meta.name) or build_semantic_profile(meta)
                profiles[meta.name] = prof
                if "send_message" in prof.action_facets:
                    has_enabled_send_tool = True
                if "web_search_research" in prof.action_facets and (
                    meta.server.lower() == "exa"
                    or "product" in meta.tool_name.lower()
                    or "compare" in (meta.description or "").lower()
                    or "product" in (meta.description or "").lower()
                ):
                    has_product_capable_tool = True

        scored: list[tuple[int, ToolMetadata, dict[str, list[str]], list[str]]] = []
        seen: set[str] = set()

        for meta in candidates:
            if meta.name in seen:
                continue
            seen.add(meta.name)

            if request.tool_name is not None:
                tool_name_text = str(meta.tool_name).lower()
                request_name = request.tool_name.lower()
                if request_name not in tool_name_text and request_name not in str(meta.name).lower():
                    continue

            if request.description is not None:
                desc_text = (meta.description or "").lower()
                if request.description.lower() not in desc_text:
                    continue

            if request.parameter_name is not None:
                parameter_match = request.parameter_name.lower() in " ".join(meta.parameter_names).lower()
                if not parameter_match:
                    continue

            explicit_named = has_query and self._is_explicitly_named(meta, q_lower)
            if has_query and signals is not None and not explicit_named:
                prof = profiles[meta.name]
                if self._is_disqualified_by_modality_or_domain(
                    meta, prof, signals, has_enabled_send_tool
                ):
                    continue

            field_hits: dict[str, list[str]] = {}
            score = 0
            if not query_terms and not has_query:
                score = 1

            for field_name, field_tokens in self._candidate_terms(meta).items():
                hits = sorted(query_terms.intersection(field_tokens))
                if not hits:
                    continue
                field_hits[field_name] = hits
                weight = {
                    "name": 12,
                    "tool_name": 10,
                    "server": 4,
                    "capability": 7,
                    "description": 4,
                    "parameters": 5,
                }.get(field_name, 2)
                score += len(hits) * weight

            if explicit_named:
                score += 30
                field_hits.setdefault("exact_name", [meta.tool_name])

            matched_facets: list[str] = []
            if has_query and signals is not None:
                prof = profiles[meta.name]
                facet_bonus, matched_facets = self._facet_alignment(
                    meta,
                    prof,
                    signals,
                    has_product_capable_tool=has_product_capable_tool,
                    has_explicit_general_search_terms=has_explicit_general_search_terms,
                )
                score += facet_bonus
                for mf in matched_facets:
                    field_hits.setdefault(mf, [mf])

            if has_query:
                server_tokens = _tokenize(meta.server)
                lexical_tokens: set[str] = set()
                for field_key, hits in field_hits.items():
                    if not field_key.startswith("intent:") and field_key != "exact_name":
                        lexical_tokens.update(hits)
                query_has_non_server_terms = bool(query_terms - server_tokens)
                has_meaningful_match = (
                    explicit_named
                    or bool(matched_facets)
                    or (
                        bool(lexical_tokens - server_tokens)
                        if query_has_non_server_terms
                        else bool(lexical_tokens)
                    )
                )
                if not has_meaningful_match or score <= 0:
                    continue

            scored.append((score, meta, field_hits, matched_facets))

        scored.sort(key=lambda item: (-item[0], item[1].name))

        # Apply top-k deterministic selection with multi-intent facet coverage
        if has_query and self.limit is not None and len(scored) > self.limit:
            selected_items: list[tuple[int, ToolMetadata, dict[str, list[str]], list[str]]] = []
            covered_facets: set[str] = set()
            used_names: set[str] = set()

            # Pass 1: ensure each distinct matched workflow facet gets its highest-scoring tool
            for item in scored:
                if len(selected_items) >= self.limit:
                    break
                _, meta, _, m_facets = item
                unseen_facets = [f for f in m_facets if f not in covered_facets]
                if unseen_facets:
                    selected_items.append(item)
                    used_names.add(meta.name)
                    covered_facets.update(unseen_facets)

            # Pass 2: fill remaining deterministic slots by score order
            for item in scored:
                if len(selected_items) >= self.limit:
                    break
                if item[1].name not in used_names:
                    selected_items.append(item)
                    used_names.add(item[1].name)

            selected_items.sort(key=lambda item: (-item[0], item[1].name))
            scored = selected_items

        results = [meta for _, meta, _, _ in scored if meta.name]
        matched_terms = {meta.name: sorted(field_hits) for _, meta, field_hits, _ in scored if meta.name}
        return DiscoveryResult(
            request=request,
            candidates=results,
            matched_terms=matched_terms,
            deterministic_candidates=results,
        )


# ---------------------------------------------------------------------------
# Semantic Tool Discovery (Top-5 QdrantDB Leg)
# ---------------------------------------------------------------------------

class SemanticToolDiscovery(ToolDiscovery):
    """QdrantDB vector similarity discovery over encoded semantic tool profiles."""

    def __init__(self, *, limit: int = DEFAULT_TOP_K_SEMANTIC) -> None:
        self.limit = limit

    def discover(self, registry: "ToolRegistry", request: DiscoveryRequest) -> DiscoveryResult:
        hits = registry.semantic_index.search(registry, request, limit=self.limit)
        candidates = [meta for meta, _ in hits]
        scores = {meta.name: score for meta, score in hits}
        matched_terms = {meta.name: ["semantic"] for meta, _ in hits}
        return DiscoveryResult(
            request=request,
            candidates=candidates,
            matched_terms=matched_terms,
            semantic_candidates=candidates,
            semantic_scores=scores,
        )


# ---------------------------------------------------------------------------
# Hybrid Tool Discovery (Top-5 Semantic + Top-5 Deterministic Deduplicated Union)
# ---------------------------------------------------------------------------

class HybridToolDiscovery(ToolDiscovery):
    """
    Retrieves the top ``semantic_limit`` (default 5) semantic candidates from
    QdrantDB and the top ``deterministic_limit`` (default 5) deterministic
    candidates, returning their deduplicated union ordered by Reciprocal Rank
    Fusion (RRF).
    """

    def __init__(
        self,
        *,
        semantic_limit: int = DEFAULT_TOP_K_SEMANTIC,
        deterministic_limit: int = DEFAULT_TOP_K_DETERMINISTIC,
        rrf_k: int = 10,
        intent_rules: bool = True,
    ) -> None:
        self.semantic_limit = semantic_limit
        self.deterministic_limit = deterministic_limit
        self.rrf_k = rrf_k
        self._semantic = SemanticToolDiscovery(limit=semantic_limit)
        self._deterministic = DeterministicToolDiscovery(limit=deterministic_limit, intent_rules=intent_rules)

    def discover(self, registry: "ToolRegistry", request: DiscoveryRequest) -> DiscoveryResult:
        has_query = bool((request.query or "").strip())
        if (
            not has_query
            and request.tool_name is None
            and request.description is None
            and request.parameter_name is None
            and not request.capabilities
            and not request.servers
        ):
            return DiscoveryResult(request=request, candidates=[])

        sem_result = (
            self._semantic.discover(registry, request)
            if has_query
            else DiscoveryResult(request=request, candidates=[])
        )
        det_result = self._deterministic.discover(registry, request)

        sem_list = sem_result.candidates[: self.semantic_limit]
        det_list = (
            det_result.candidates[: self.deterministic_limit]
            if has_query
            else det_result.candidates
        )

        # Build deduplicated union of both result sets
        by_name: dict[str, ToolMetadata] = {}
        sem_rank: dict[str, int] = {}
        det_rank: dict[str, int] = {}

        for idx, meta in enumerate(sem_list, start=1):
            by_name.setdefault(meta.name, meta)
            sem_rank[meta.name] = idx

        for idx, meta in enumerate(det_list, start=1):
            by_name.setdefault(meta.name, meta)
            det_rank[meta.name] = idx

        def _rrf_sort_key(name: str) -> tuple[float, int, str]:
            score = 0.0
            if name in sem_rank:
                score += 1.0 / (self.rrf_k + sem_rank[name])
            if name in det_rank:
                score += 1.0 / (self.rrf_k + det_rank[name])
            best_rank = min(sem_rank.get(name, 999), det_rank.get(name, 999))
            return (-score, best_rank, name)

        ordered_names = sorted(by_name.keys(), key=_rrf_sort_key)
        union_candidates = [by_name[name] for name in ordered_names]

        merged_terms: dict[str, list[str]] = {}
        for name in ordered_names:
            terms = set(sem_result.matched_terms.get(name, []))
            terms.update(det_result.matched_terms.get(name, []))
            merged_terms[name] = sorted(terms)

        return DiscoveryResult(
            request=request,
            candidates=union_candidates,
            matched_terms=merged_terms,
            semantic_candidates=sem_list,
            deterministic_candidates=det_list,
            semantic_scores=sem_result.semantic_scores,
        )


def _as_tuple(value: Iterable[str] | str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def default_discovery_request(
    query: str = "",
    *,
    capabilities: Iterable[str] | str | None = None,
    servers: Iterable[str] | str | None = None,
    tool_name: str | None = None,
    description: str | None = None,
    parameter_name: str | None = None,
    enabled_only: bool = True,
    available_only: bool = True,
) -> DiscoveryRequest:
    return DiscoveryRequest(
        query=query,
        capabilities=_as_tuple(capabilities),
        servers=_as_tuple(servers),
        tool_name=tool_name,
        description=description,
        parameter_name=parameter_name,
        enabled_only=enabled_only,
        available_only=available_only,
    )


def create_default_discovery() -> ToolDiscovery:
    return HybridToolDiscovery(
        semantic_limit=DEFAULT_TOP_K_SEMANTIC,
        deterministic_limit=DEFAULT_TOP_K_DETERMINISTIC,
    )


tool_discovery: ToolDiscovery = create_default_discovery()

__all__ = [
    "DEFAULT_TOP_K_SEMANTIC",
    "DEFAULT_TOP_K_DETERMINISTIC",
    "DiscoveryRequest",
    "DiscoveryResult",
    "ToolDiscovery",
    "DeterministicToolDiscovery",
    "SemanticToolDiscovery",
    "HybridToolDiscovery",
    "default_discovery_request",
    "create_default_discovery",
    "tool_discovery",
]
