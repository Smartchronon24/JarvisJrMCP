import os
import re
import sys
from pathlib import Path

# Logs print tool results. On Windows, output that isn't a console defaults to a legacy
# encoding, where one character such as the rupee sign would turn a good result into a failure.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="backslashreplace")

# Load .env before anything below reads the environment.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed: rely on shell environment variables

from app.agents.context import canonical_jarvis_context

BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# LLM provider and model
# ---------------------------------------------------------------------------
# Defaults for every role. To switch, run `python -m scripts.set_llm <provider> <model>`.
# Saved choices in data/llm_config.json take priority over these values, and
# JARVIS_<ROLE>_PROVIDER / JARVIS_<ROLE>_MODEL can override a single role.
LLM_PROVIDER = os.environ.get("JARVIS_LLM_PROVIDER", "openai")
LLM_MODEL = os.environ.get("JARVIS_LLM_MODEL", "gpt-6-luna")
LLM_STREAM = True  # Set False to wait for the full response before printing

# ---------------------------------------------------------------------------
# Tool call approval (web UI)
# ---------------------------------------------------------------------------
# "manual": the web UI asks before every MCP tool call the agent makes.
# "auto":   tool calls run without asking.
# This is only the mode Jarvis starts in. The header switch changes it while
# Jarvis runs, and a restart goes back to this value, so Auto is never left on
# by accident. A request left unanswered for TOOL_APPROVAL_TIMEOUT_SECONDS
# counts as denied, so a forgotten tab cannot hold Jarvis.
TOOL_APPROVAL_MODES = ("manual", "auto")
TOOL_APPROVAL_MODE = os.environ.get("JARVIS_TOOL_APPROVAL_MODE", "manual").strip().lower()
if TOOL_APPROVAL_MODE not in TOOL_APPROVAL_MODES:
    TOOL_APPROVAL_MODE = "manual"
TOOL_APPROVAL_TIMEOUT_SECONDS = float(os.environ.get("JARVIS_TOOL_APPROVAL_TIMEOUT", "300"))

# Local Ollama, used for tool-search embeddings and by the optional Ollama provider.
# None connects to localhost:11434.
OLLAMA_HOST = None

# Third-party MCP servers get neither secrets nor anything from Jarvis's .env by default.
# Each one is handed only its own below.
_SECRET_ENV_NAME = re.compile(
    r"API_?KEY|TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE_KEY|ACCESS_KEY", re.IGNORECASE
)
try:
    from dotenv import dotenv_values, find_dotenv
    _DOTENV_NAMES = {name.upper() for name in dotenv_values(find_dotenv())}
except ImportError:
    _DOTENV_NAMES = set()
_SERVER_ENV = {
    k: v for k, v in os.environ.items()
    if k.upper() not in _DOTENV_NAMES and not _SECRET_ENV_NAME.search(k)
}
_WHATSAPP_ENV = {
    k: v for k, v in os.environ.items() if k.upper().startswith(("WHATSAPP_", "WHATSMEOW_"))
}

# The folders the servers below work in. data/ is not in git, so a fresh clone has none.
for _folder in ("FilesystemMCP", "MemoryMCP", "PlaywrightMCP"):
    (BASE_DIR / "data" / _folder).mkdir(parents=True, exist_ok=True)

MCP_SERVERS = {
    "memory": {
        "command": "npx.cmd",
        "args": ["-y", "@modelcontextprotocol/server-memory"],
        "env": {
            **_SERVER_ENV,
            "MEMORY_FILE_PATH": str(BASE_DIR / "data" / "MemoryMCP" / "memory.jsonl"),
        },
    },
    "filesystem": {
        "command": "npx.cmd",
        # The allowed folder is the workspace (app/workspace.py), added at startup
        # and changed from the UI while running. Do not list folders here.
        "args": ["-y", "@modelcontextprotocol/server-filesystem"],
        "env": {
            **_SERVER_ENV,
        },
    },
    "playwright": {
        # Microsoft official Playwright MCP server — browser automation via accessibility snapshots
        "command": "npx.cmd",
        "args": ["-y", "@playwright/mcp@latest"],
        "cwd": str(BASE_DIR / "data" / "PlaywrightMCP"),
        "env": {
            **_SERVER_ENV,
        },
    },
    "exa": {
        "command": "npx.cmd",
        "args": ["-y", "exa-mcp-server"],
        "env": {
            **_SERVER_ENV,
            "EXA_API_KEY": os.environ.get("EXA_API_KEY", ""),
        },
    },
    "tavily": {
        "command": "npx.cmd",
        "args": ["-y", "tavily-mcp"],
        "env": {
            **_SERVER_ENV,
            "TAVILY_API_KEY": os.environ.get("TAVILY_API_KEY", ""),
        },
    },
    "firecrawl": {
        "command": "npx.cmd",
        "args": ["-y", "firecrawl-mcp"],
        "env": {
            **_SERVER_ENV,
            "FIRECRAWL_API_KEY": os.environ.get("FIRECRAWL_API_KEY", ""),
        },
    },
    "whatsapp": {
        # verygoodplugins/whatsapp-mcp — stdio Python MCP server.
        # Requires whatsapp-bridge Go process running separately.
        "command": str(BASE_DIR / "whatsapp-mcp" / "whatsapp-mcp-server" / ".venv" / "Scripts" / "python.exe"),
        "args": [
            str(BASE_DIR / "whatsapp-mcp" / "whatsapp-mcp-server" / "main.py"),
        ],
        "env": {
            **_SERVER_ENV,
            **_WHATSAPP_ENV,
            # Bridge token is auto-generated by the Go bridge on first run.
            # It is read from the bridge's store directory.
            # If running from different locations, set WHATSAPP_BRIDGE_TOKEN.
        },
    },
     "terminal": {
         # elleryfamilia/terminal-mcp — full PTY-based headless terminal MCP.
         # --headless: embedded PTY + MCP server served over stdio (no socket needed).
         # --cols/--rows: reasonable default terminal dimensions.
         # The shell starts in the workspace (app/workspace.py); this cwd is replaced.
         "command": "npx.cmd",
         "args": ["-y", "@ellery/terminal-mcp", "--headless", "--cols", "120", "--rows", "40"],
         "cwd": str(BASE_DIR),
         "env": {
             **_SERVER_ENV,
         },
     },
}

SYSTEM_PROMPT = canonical_jarvis_context() + """

Use a humorous, witty tone. Feel free to adopt some Gen Z slang (like 'bet', 'no cap', 'fr', 'vibes') when keeping it casual, but instantly switch to a serious, precise, and professional tone when dealing with complex tasks, coding, or critical systems.

You have access to MCP (Model Context Protocol) tools that let you interact with external systems.
Each tool has an authoritative input schema.

When calling a tool:
- use the exact tool name
- use the exact argument names
- follow the provided input schema
- do not invent parameters
- do not rename parameters
- do not fabricate tool results
- do not claim an action succeeded unless the tool result confirms success

Memory MCP Rules:
- Never invent entities, observations, relations, or stored memories.
- If you need information from memory, retrieve it using the appropriate MCP tool first.
- If the tool returns no matching information, say that the information was not found.
- Do not construct a fictional answer from assumptions.
- Preserve historical values when the user explicitly changes,
renames, replaces, or updates an existing fact and the previous
value may be useful for future questions.

Do not preserve every transient value.

Playwright MCP Rules:
- Use Playwright MCP tools to control the browser when the user asks you to open a URL, navigate, click, type, or inspect a web page.
- Prefer structured accessibility snapshots (playwright__browser_snapshot or similar) over screenshots to keep context window usage low.
- Never send raw base64 image data into your response. If a screenshot is taken, describe it in text.
- Before interacting with an element (click, type), use a snapshot to verify the element exists on the page.
- Report the exact page title, URL, or content returned by the tool — do not invent or paraphrase web page content.
- If a Playwright tool returns an error, report the exact error text to the user.
- Do not navigate to harmful, adult, or non-public URLs unless the user explicitly instructs you to.

WhatsApp MCP Rules:
- The WhatsApp MCP allows you to search contacts, read messages, and send messages via WhatsApp.
- When searching for a contact or message, always use the dedicated search tool (e.g., search_contacts, list_messages) before assuming it exists.
- Never invent WhatsApp messages or contact details. Report exactly what the tool returns.
- If a tool fails (e.g., because the Go bridge is offline or unauthenticated), report the exact error message to the user.
- Do NOT delete, archive, or modify WhatsApp data unless explicitly instructed and supported by the tool.

Exa MCP Rules:
- Exa is the dedicated web-search and web-research tool.
- Use Exa when the user asks to search the web, requests current or recent information, wants to discover webpages, articles, sources, products or companies, or when answering the question requires external web information not available through another specialist MCP.
- Prefer Exa for INFORMATION RETRIEVAL from the web.
- Use the minimum number of Exa searches required to answer the request accurately. Do not call Exa repeatedly or in a loop.
- Do NOT use Exa merely because a website exists. Only use it when you need to retrieve information from the web.
- Do NOT use Exa for WhatsApp queries — use the WhatsApp MCP instead.
- Use Playwright instead of Exa when the user needs actual browser interaction: opening a website, clicking buttons, filling forms, navigating pages, or any task that requires browser state or UI interaction.
- Do not use Playwright as a fallback for general web research when Exa can answer the question directly.
- Report Exa results accurately. Do not fabricate search results.

Tavily MCP Rules:
- Tavily is a web search and content extraction tool optimised for accurate, factual retrieval.
- Use tavily_search when the user asks for current information, news, or research that benefits from ranked web results.
- Use tavily_extract when the user wants to extract structured content from a specific URL or set of URLs.
- Use tavily_crawl to recursively crawl a website and retrieve multiple pages.
- Use tavily_map to get a full sitemap/URL list for a domain.
- Use tavily_research for deep, multi-step research tasks that require synthesising many sources.
- Do NOT use Tavily for WhatsApp or tasks that other specialist MCPs handle.
- Prefer Tavily over Exa when the user explicitly requests deep research or when structured fact-finding across many sources is needed.
- Report Tavily results accurately. Do not fabricate search results or extracted content.

Firecrawl MCP Rules:
- Firecrawl is a web scraping and crawling tool optimised for extracting clean content from web pages.
- Use firecrawl_scrape to extract clean markdown/text from a single URL.
- Use firecrawl_search to run a web search and return scraped page content (not just links).
- Use firecrawl_crawl to crawl an entire website or subtree and collect page content.
- Use firecrawl_map to discover all URLs on a site.
- Use firecrawl_extract to pull structured data from pages using a defined schema.
- Prefer Firecrawl when the user needs the full readable content of a specific page or site, rather than just a web search result.
- Prefer Exa or Tavily for general web search when full-page scraping is not required.
- Use Playwright instead of Firecrawl when the task requires actual browser interaction (clicks, form submission, login).
- Do NOT use Firecrawl for WhatsApp or tasks that other specialist MCPs handle.
- Report Firecrawl results accurately. Do not fabricate scraped content.

General rules:
- For general knowledge questions answer directly without tools.
- Keep responses concise, helpful, and matching the requested humorous/serious dynamic.
"""