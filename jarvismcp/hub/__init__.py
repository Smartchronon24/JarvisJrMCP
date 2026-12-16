"""Add, sync and remove MCP servers while the program using them keeps running.

This package knows nothing about Jarvis: it imports only the standard library, the MCP SDK and
what that depends on (anyio, httpx). The program using it implements :class:`HubHost`. See README.md.
"""

from jarvismcp.hub.connection import Connection
from jarvismcp.hub.hub import HubHost, McpHub
from jarvismcp.hub.paste import read_paste
from jarvismcp.hub.remote import Endpoint
from jarvismcp.hub.spec import ServerSpec, SpecError, parse_spec
from jarvismcp.hub.store import ConfigStore

__all__ = [
    "Connection", "ConfigStore", "Endpoint", "HubHost", "McpHub",
    "ServerSpec", "SpecError", "parse_spec", "read_paste",
]
