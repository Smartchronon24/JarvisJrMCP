"""Add, sync and remove MCP servers while the program using them keeps running.

This package knows nothing about Jarvis: it imports only the standard library, the MCP SDK and
what that depends on (anyio, httpx). The program using it implements :class:`HubHost`. See README.md.
"""

from mcp_hub.connection import Connection
from mcp_hub.hub import HubHost, McpHub
from mcp_hub.paste import read_paste
from mcp_hub.remote import Endpoint
from mcp_hub.spec import ServerSpec, SpecError, parse_spec
from mcp_hub.store import ConfigStore

__all__ = [
    "Connection", "ConfigStore", "Endpoint", "HubHost", "McpHub",
    "ServerSpec", "SpecError", "parse_spec", "read_paste",
]
