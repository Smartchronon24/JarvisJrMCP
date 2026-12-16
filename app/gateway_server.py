"""Minimal Jarvis MCP gateway server – no UI, no static assets.

Run with:
    uvicorn app.gateway_server:app --host 127.0.0.1 --port 8000

Only the two essential endpoints are exposed:
* POST /api/jarvis/gateway/session   – creates a short‑lived bearer token.
* POST /api/jarvis/gateway           – handles 'search', 'execute', and 'external_action'.

All UI routes, static‑file mounts, and bookkeeping endpoints are omitted to keep the process lightweight.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.agents.ollama_agent import JarvisAgent, validate_provider
from app.gateway_policy import coding_agent_policy
from jarvismcp.access.gateway import JarvisToolGateway, GatewaySearchRequest
from jarvismcp.access.transport import GatewayTransport

# Global objects – created during startup
agent: JarvisAgent | None = None
startup_error: str | None = None
gateway_transport = GatewayTransport()

async def startup() -> None:
    """Initialize the Jarvis agent and connect to MCP servers.
    This mirrors the logic in ``app.server`` but without any UI side‑effects.
    """
    global agent, startup_error
    # The gateway only runs tools, so an unreachable LLM provider must not stop it.
    try:
        if not validate_provider():
            print("[WARNING] The default LLM provider is not reachable.")
    except ValueError as exc:
        print(f"[WARNING] {exc}")
    agent = JarvisAgent()
    try:
        connected, failed = await agent.connect_servers()
        print(f"Connected MCP servers: {connected}")
        if failed:
            print(f"Failed MCP servers: {failed}")
    except Exception as exc:
        startup_error = f"Failed to initialize MCP servers: {exc}"
        print(f"[FATAL] {startup_error}")

async def shutdown() -> None:
    """Gracefully shut down the agent and clear gateway sessions."""
    global agent
    if agent:
        await agent.shutdown()
    gateway_transport.clear_sessions()

def _gateway_token(request) -> str | None:
    """Extract a Bearer token from the Authorization header."""
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()

async def create_gateway_session(request) -> JSONResponse:
    """Create a short‑lived local session for the active Jarvis agent.
    Only local requests (127.0.0.1 / localhost) are allowed – this mirrors the original server's security model.
    """
    client = request.client
    if client is None or client.host not in {"127.0.0.1", "::1", "localhost"}:
        return JSONResponse({"error": "gateway is local-only"}, status_code=403)
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    session = gateway_transport.create_session(
        JarvisToolGateway(
            agent.execution_gateway.tool_registry, agent.execution_gateway, policy=coding_agent_policy
        )
    )
    return JSONResponse(session)

async def gateway_request(request) -> JSONResponse:
    """Dispatch a single validated gateway operation (search / execute / external_action)."""
    client = request.client
    if client is None or client.host not in {"127.0.0.1", "::1", "localhost"}:
        return JSONResponse({"error": "gateway is local-only"}, status_code=403)
    token = _gateway_token(request)
    if token is None:
        return JSONResponse({"error": "Bearer token required"}, status_code=401)
    try:
        payload: Any = await request.json()
        result = await gateway_transport.dispatch(token, payload)
        return JSONResponse(result)
    except PermissionError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=401)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

@asynccontextmanager
async def lifespan(app_obj: Starlette):
    await startup()
    yield
    await shutdown()

# ---------------------------------------------------------------------------
# Minimal route set – only the gateway API.
# ---------------------------------------------------------------------------
routes = [
    Route("/api/jarvis/gateway/session", endpoint=create_gateway_session, methods=["POST"]),
    Route("/api/jarvis/gateway", endpoint=gateway_request, methods=["POST"]),
]

app = Starlette(routes=routes, lifespan=lifespan)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.gateway_server:app", host="127.0.0.1", port=8000, log_level="info")
