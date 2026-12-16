"""JarvisMCP: one modular layer between any agent harness and all its MCP servers.

hub/        add, sync, restart and remove servers
catalog/    the tool registry
retrieval/  semantic + deterministic search
access/     policy and execution
serve/      JarvisMCP as an MCP server

Nothing in this package imports Jarvis (app/, config/). tests/test_boundary.py enforces it.
"""

__version__ = "0.1.0"
