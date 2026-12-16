"""What coding agents may run through the Jarvis gateway: reading, not writing.

That path has no approval card, and ``external_action`` picks the tool from free text,
so "don't send a message saying ..." could send one. Until it has approval, anything
not known to only read is refused. The Jarvis chat is not affected.

The gateway takes this as a parameter (see ``JarvisToolGateway(policy=...)``), so it can
be replaced without touching the registry, retrieval or the gateway.
"""

from __future__ import annotations

from typing import Any, Mapping

from jarvismcp.access.policy import is_read_only as _is_read_only

# Built-in servers are listed tool by tool, because names mislead: mark_messages_read
# writes, and browser_tabs can close tabs. A tool missing here is refused.
READ_ONLY_TOOLS: dict[str, frozenset[str]] = {
    server: frozenset(names.split())
    for server, names in {
        "exa": "web_fetch_exa web_search_exa",
        "tavily": "tavily_crawl tavily_extract tavily_map tavily_research tavily_search",
        "firecrawl": """alexandria_library_read alexandria_library_search firecrawl_agent_status
            firecrawl_check_crawl_status firecrawl_crawl firecrawl_credit_usage firecrawl_developer_search
            firecrawl_gov_search firecrawl_job_status firecrawl_map firecrawl_monitor_get firecrawl_monitor_list
            firecrawl_research_inspect_paper firecrawl_research_lookup_protein firecrawl_research_read_paper
            firecrawl_research_related_papers firecrawl_research_search_papers firecrawl_scrape firecrawl_search
            jobs_search people_company_search shopping_search""",
        "filesystem": """directory_tree get_file_info list_allowed_directories list_directory
            list_directory_with_sizes read_file read_media_file read_multiple_files read_text_file search_files""",
        "memory": "open_nodes read_graph search_nodes",
        "playwright": """browser_console_messages browser_find browser_navigate browser_navigate_back
            browser_network_request browser_network_requests browser_snapshot browser_wait_for""",
        "terminal": "getContent listSessions",
        "whatsapp": """get_chat get_contact get_contact_chats get_direct_chat_by_contact get_last_interaction
            get_message_context list_chats list_messages search_contacts""",
    }.items()
}


def is_read_only(server: str, tool: str, arguments: Mapping[str, Any]) -> bool:
    """Servers the user added are judged by name: see jarvismcp/access/policy.py."""
    return _is_read_only(server, tool, arguments, READ_ONLY_TOOLS)


def coding_agent_policy(meta: Any, arguments: Mapping[str, Any]) -> str | None:
    """Why this call is refused, or None to allow it."""
    if is_read_only(meta.server, meta.tool_name, arguments):
        return None
    return (
        f"'{meta.name}' may change or send something, and coding agents can't ask the user for approval. "
        "It was not run. Tell the user to make this request in the Jarvis chat."
    )
