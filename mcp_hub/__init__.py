"""Add, sync and remove MCP servers while the program using them keeps running.

This package knows nothing about Jarvis: it imports only the standard library, ``anyio``
and the MCP SDK. The program using it implements :class:`HubHost`. See README.md.
"""

from mcp_hub.connection import Connection
from mcp_hub.hub import HubHost, McpHub
from mcp_hub.spec import ServerSpec, SpecError, parse_spec
from mcp_hub.store import ConfigStore

__all__ = ["Connection", "ConfigStore", "HubHost", "McpHub", "ServerSpec", "SpecError", "parse_spec"]
