"""JarvisMCP for another harness, with this Jarvis's servers, switches and bookkeeping.

Put this in the harness's MCP configuration (see jarvismcp/README.md):

    <repo>/JarvisVenv/Scripts/python.exe <repo>/scripts/jarvismcp_server.py [--writes ask]

The dashboard doesn't need to be running. What it changes is picked up while this runs.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Jarvis modules print while loading, and stdout is the MCP protocol.
with redirect_stdout(sys.stderr):
    from app.bookkeeping.service import bookkeeping_service
    from app.gateway_policy import READ_ONLY_TOOLS
    from app.mcp_adapter import reserved_names
    from app.workspace import FILESYSTEM_SERVER, TERMINAL_SERVER, workspace
    from config.settings import MCP_SERVERS, OLLAMA_HOST
    from jarvismcp import native_confirm
    from jarvismcp.hub import ConfigStore
    from jarvismcp.retrieval.semantic import OllamaEmbedder
    from jarvismcp.serve.runtime import ServeConfig
    from jarvismcp.serve.server import run

_METERED = ("exa", "tavily", "firecrawl")


def builtins() -> dict[str, dict]:
    servers = {name: dict(config) for name, config in MCP_SERVERS.items()}
    if FILESYSTEM_SERVER in servers:
        servers[FILESYSTEM_SERVER]["args"] = [*servers[FILESYSTEM_SERVER]["args"], str(workspace.path)]
    if TERMINAL_SERVER in servers:
        servers[TERMINAL_SERVER]["cwd"] = str(workspace.path)
    return servers


def record(call: dict) -> None:
    bookkeeping_service.record_tool_call(agent="external_harness", **call)
    # A duration means the provider was really called.
    if call["server"] in _METERED and call["duration_ms"] is not None and call["outcome"] in ("succeeded", "failed"):
        failed = call["outcome"] == "failed"
        bookkeeping_service.record_provider_usage(
            provider=call["server"],
            operation=call["tool"],
            success=not failed,
            request_count=1,
            estimated_count=1,
            duration_ms=call["duration_ms"],
            error_info=call["detail"] if failed else None,
            metadata=None,
        )


async def approve(text: str) -> bool:
    return await asyncio.to_thread(native_confirm.ask, text, native_confirm.TOOL_CALL_TITLE)


def _state_path(variable: str, default: str) -> Path:
    # A harness starts this in its own folder, so relative paths mean this repository.
    path = Path(os.environ.get(variable, default))
    return path if path.is_absolute() else ROOT / path


def serve_config(writes: str) -> ServeConfig:
    return ServeConfig(
        config_file=_state_path("JARVIS_MCP_SERVERS_FILE", "data/mcp_servers.json"),
        policy_file=_state_path("JARVIS_MCP_POLICY", "data/mcp_policy.json"),
        builtins=builtins(),
        reserved=frozenset(reserved_names(MCP_SERVERS)),
        read_only_tools=READ_ONLY_TOOLS,
        writes=writes,
        approve=approve,
        audit=record,
        embedder=OllamaEmbedder(host=OLLAMA_HOST),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="JarvisMCP with this Jarvis's servers, for another harness")
    parser.add_argument("--writes", choices=("refuse", "ask"), default="refuse")
    with redirect_stdout(sys.stderr):
        config = serve_config(parser.parse_args().writes)
        # So the jarvismcp command refuses these names in the same file.
        ConfigStore(config.config_file).declare_reserved(config.reserved)
    run(config)


if __name__ == "__main__":
    main()
