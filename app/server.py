import os
import sys
import json
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from urllib.parse import urlsplit

from app import whatsapp_bridge
from app.workspace import workspace
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route, Mount
from starlette.staticfiles import StaticFiles
from sse_starlette.sse import EventSourceResponse
import uvicorn
from jarvismcp.access.gateway import JarvisToolGateway
from jarvismcp.access.transport import GatewayTransport

# Import our JarvisAgent and validation
from app.agents.ollama_agent import JarvisAgent, validate_provider
from app.gateway_policy import coding_agent_policy
from app.mcp_admin import McpAdmin
from config.settings import TOOL_APPROVAL_MODE

agent = None
startup_error = None
provider_warning = None
chat_lock = asyncio.Lock()
gateway_transport = GatewayTransport()
mcp_admin = McpAdmin(lambda: agent, chat_lock)

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class LocalOnlyMiddleware:
    """Stop other websites from driving Jarvis through the browser of the person using it.

    Any page can send requests to localhost. Without this, one could read files or send
    WhatsApp messages through the chat API. The Host check also stops DNS rebinding.
    """

    def __init__(self, app_):
        self.app = app_

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not self._allowed(scope):
            await JSONResponse({"error": "Only local pages can use this server."}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _allowed(scope) -> bool:
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]}
        host = urlsplit(f"//{headers.get('host', 'localhost')}").hostname
        if host not in LOCAL_HOSTS:
            return False
        origin = headers.get("origin")
        if origin is None or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return True
        return urlsplit(origin).hostname in LOCAL_HOSTS


async def startup():
    global agent, startup_error, provider_warning
    # A wrong or unreachable provider must not stop the app: the settings page is how it gets fixed.
    try:
        provider_ok = validate_provider()
    except ValueError as exc:
        provider_ok, provider_warning = False, str(exc)
    if not provider_ok:
        provider_warning = provider_warning or (
            "The default LLM provider is not reachable or its model is not available. Check Settings."
        )
        print(f"[WARNING] {provider_warning}")

    print("Connecting to MCP servers...")
    try:
        agent = JarvisAgent(tool_approval_mode=TOOL_APPROVAL_MODE)
        connected, failed = await agent.connect_servers()
        # From here on tools may only change between chat requests.
        agent.hub_host.gate = mcp_admin.exclusive
        print(f"Connected servers: {connected}")
        if failed:
            print(f"Failed servers: {failed}")
    except Exception as e:
        startup_error = f"Failed to initialize MCP servers: {e}"
        print(f"[FATAL] {startup_error}")


async def shutdown():
    global agent
    await mcp_admin.stop()
    if agent:
        await agent.shutdown()
    gateway_transport.clear_sessions()


def _gateway_token(request):
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _local_request(request) -> bool:
    client = request.client
    return client is None or client.host in {"127.0.0.1", "::1", "localhost"}


async def create_gateway_session(request):
    """Create a short-lived local worker credential for the active Jarvis agent."""
    if not _local_request(request):
        return JSONResponse({"error": "gateway is local-only"}, status_code=403)
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    session = gateway_transport.create_session(
        JarvisToolGateway(
            agent.execution_gateway.tool_registry, agent.execution_gateway, policy=coding_agent_policy
        )
    )
    return JSONResponse(session)


async def gateway_request(request):
    """Dispatch exactly one validated search or execute gateway operation."""
    if not _local_request(request):
        return JSONResponse({"error": "gateway is local-only"}, status_code=403)
    token = _gateway_token(request)
    if token is None:
        return JSONResponse({"error": "Bearer gateway token required"}, status_code=401)
    try:
        payload = await request.json()
        result = await gateway_transport.dispatch(token, payload)
        return JSONResponse(result)
    except PermissionError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=401)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def get_mcp_settings(request):
    """Return current MCP enable/disable policy from the agent."""
    if not agent:
        return JSONResponse({})
    return JSONResponse(agent.get_mcp_policy())


async def post_mcp_settings(request):
    """
    Update MCP enable/disable policy on the backend.
    Body: { "server_name": "tavily", "enabled": false }
    The backend is authoritative — this is the real enforcement point.
    """
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=500)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    server_name = data.get("server_name", "").strip()
    enabled = data.get("enabled")

    if not server_name:
        return JSONResponse({"error": "Missing server_name"}, status_code=400)
    if enabled is None or not isinstance(enabled, bool):
        return JSONResponse({"error": "enabled must be a boolean"}, status_code=400)
    if server_name not in agent.sessions:
        return JSONResponse({"error": f"Unknown server: {server_name}"}, status_code=404)

    agent.set_mcp_enabled(server_name, enabled)
    print(f"[Policy] MCP '{server_name}' set to {'enabled' if enabled else 'disabled'}")
    return JSONResponse(agent.get_mcp_policy())


@asynccontextmanager
async def lifespan(app_obj):
    await startup()
    yield
    await shutdown()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def root_redirect(request):
    return RedirectResponse(url="/html/index.html")


async def legacy_ui_redirect(request):
    return RedirectResponse(url="/html/index.html")


async def get_messages(request):
    if startup_error:
        return JSONResponse({"error": startup_error}, status_code=500)
    if not agent:
        return JSONResponse([], status_code=200)

    ui_messages = []
    for msg in agent.conversation:
        role = msg["role"]
        if role == "system":
            continue
        # Skip tool result messages and assistant tool_calls entries (no text content)
        if role == "tool":
            continue
        content = msg.get("content") or ""
        if not content:
            continue
        ui_messages.append({
            "id": len(ui_messages) + 1,
            "role": role,
            "content": content,
            "timestamp": None
        })
    return JSONResponse(ui_messages)


async def clear_messages(request):
    """Clear the active conversation history without deleting saved memories."""
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    agent.clear_conversation()
    return JSONResponse({"cleared": True})


async def get_status(request):
    if startup_error:
        return JSONResponse({"error": startup_error, "connected_servers": [], "mcp_servers": []})
    if not agent:
        return JSONResponse({"connected_servers": [], "mcp_servers": [], "provider_warning": provider_warning})

    connected_servers = list(agent.sessions.keys())
    mcp_servers_status = []

    for server_name in connected_servers:
        tools = [
            mcp_tool.name
            for key, (srv_name, mcp_tool) in agent.tool_map.items()
            if srv_name == server_name
        ]
        mcp_servers_status.append({
            "id": server_name,
            "connected": True,
            "tools": tools
        })

    return JSONResponse({
        "connected_servers": connected_servers,
        "mcp_servers": mcp_servers_status,
        "failed_servers": agent.failed_servers,
        "provider_warning": provider_warning,
        "tool_search": agent.execution_gateway.tool_registry.semantic_status(),
        "whatsapp_bridge": whatsapp_bridge.status(),
        "workspace": workspace.info(),
    })


async def post_chat(request):
    """Non-streaming chat — kept as fallback."""
    if startup_error:
        return JSONResponse({"error": startup_error}, status_code=500)
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=500)

    data = await request.json()
    message = data.get("message", "").strip()
    if not message:
        return JSONResponse({"error": "Empty message"}, status_code=400)

    if chat_lock.locked():
        return JSONResponse({"error": "Jarvis is still working on another request."}, status_code=409)
    try:
        async with chat_lock:
            reply = await agent.chat(message, enforce_approval=True)
        return JSONResponse({"role": "assistant", "content": reply})
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


def _should_emit_event_to_ui(event):
    """Keep internal orchestration details in CLI/server logs, not the user-facing SSE stream."""
    if not isinstance(event, dict):
        return True

    event_type = event.get("type")
    if event_type == "pipeline_state":
        return False

    # Router and worker lifecycle events are operational diagnostics, not actual tool calls.
    # Real tool calls also come from agent "worker", so only the server field tells them apart.
    if event_type in {"tool_call_start", "tool_call_result", "tool_call_error"}:
        if event.get("server") in {"router", "worker", "planner"}:
            return False

    return True


async def stream_chat(request):
    """
    SSE streaming endpoint.

    POST /api/chat/stream  { "message": "..." }

    Returns an SSE stream of structured events:
      request_start, assistant_start, assistant_delta, assistant_complete,
      tool_approval_required, tool_approval_resolved,
      tool_call_start, tool_call_result, tool_call_error,
      request_complete, request_error
    """
    if startup_error:
        async def err_gen():
            yield {"data": json.dumps({"type": "request_error", "error": startup_error})}
        return EventSourceResponse(err_gen())

    if not agent:
        async def no_agent_gen():
            yield {"data": json.dumps({"type": "request_error", "error": "Agent not initialized"})}
        return EventSourceResponse(no_agent_gen())

    try:
        body = await request.body()
        data = json.loads(body)
    except Exception:
        async def bad_req():
            yield {"data": json.dumps({"type": "request_error", "error": "Invalid JSON body"})}
        return EventSourceResponse(bad_req())

    data = data if isinstance(data, dict) else {}
    message = str(data.get("message") or "").strip()
    planning_mode = str(data.get("planning_mode") or "AUTO").strip().upper()
    if not message:
        async def empty_msg():
            yield {"data": json.dumps({"type": "request_error", "error": "Empty message"})}
        return EventSourceResponse(empty_msg())

    # An MCP change holds the lock only for a moment, so wait for that one.
    if chat_lock.locked() and not mcp_admin.publishing:
        async def busy():
            yield {"data": json.dumps({"type": "request_error", "error": "Jarvis is still working on another request."})}
        return EventSourceResponse(busy())

    async def event_generator():
        try:
            async with chat_lock:
                async for event in agent.chat_stream(message, planning_mode=planning_mode):
                    if not _should_emit_event_to_ui(event):
                        continue
                    yield {"data": json.dumps(event)}
        except Exception as exc:
            yield {"data": json.dumps({"type": "request_error", "error": str(exc)})}
            yield {"data": json.dumps({"type": "request_complete", "agent": "jarvis"})}

    return EventSourceResponse(event_generator())


async def cancel_chat(request):
    """Signal the current streaming generation to stop."""
    if agent:
        agent.request_cancel()
        return JSONResponse({"cancelled": True})
    return JSONResponse({"cancelled": False})


async def answer_tool_approval(request):
    """
    POST /api/chat/approval  { "id": "exec-...", "approved": true }

    Answers the approval card for one waiting tool call. LocalOnlyMiddleware
    already refuses other websites, so only a page served here can approve.
    """
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    approval_id = data.get("id")
    approved = data.get("approved")
    if not isinstance(approval_id, str) or not approval_id:
        return JSONResponse({"error": "id must be a non-empty string"}, status_code=400)
    if not isinstance(approved, bool):
        return JSONResponse({"error": "approved must be a boolean"}, status_code=400)

    if not agent.resolve_tool_approval(approval_id, approved):
        # Already answered, timed out, stopped, or never asked.
        return JSONResponse({"error": "This tool call is no longer waiting for approval."}, status_code=409)
    return JSONResponse({"id": approval_id, "approved": approved})


async def get_tool_approval_mode(request):
    """GET /api/settings/tool-approval -> { "mode": "manual" | "auto" }"""
    if not agent:
        return JSONResponse({"mode": TOOL_APPROVAL_MODE, "available": False})
    return JSONResponse({"mode": agent.tool_approval_mode, "available": True})


async def set_tool_approval_mode(request):
    """
    POST /api/settings/tool-approval  { "mode": "auto" }

    Applies from the next tool call, including later calls in a request that is
    already running. Not saved: a restart returns to TOOL_APPROVAL_MODE.
    """
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    mode = data.get("mode") if isinstance(data, dict) else None
    if not isinstance(mode, str):
        return JSONResponse({"error": "mode must be a string"}, status_code=400)
    try:
        mode = agent.set_tool_approval_mode(mode)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    print(f"[Policy] Tool approval mode set to '{mode}'")
    return JSONResponse({"mode": mode, "available": True})


# ---------------------------------------------------------------------------
# Workspace: the folder the tools may use without asking
# ---------------------------------------------------------------------------

_browse_lock = asyncio.Lock()


async def get_workspace(request):
    """GET /api/workspace -> { path, name, exists, default, recent }"""
    return JSONResponse(workspace.info())


async def set_workspace(request):
    """POST /api/workspace  { "path": "C:\\\\Users\\\\me\\\\Projects" }"""
    if not agent:
        return JSONResponse({"error": "Agent not initialized"}, status_code=503)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    path = data.get("path") if isinstance(data, dict) else None
    if not isinstance(path, str):
        return JSONResponse({"error": "path must be a string"}, status_code=400)
    # A request in progress may be in the middle of using the old folder.
    if chat_lock.locked():
        return JSONResponse(
            {"error": "Jarvis is working on a request. Change the folder when it finishes."},
            status_code=409,
        )
    try:
        async with chat_lock:
            info = await agent.set_workspace(path)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(info)


def _ask_for_folder(initial: str) -> str:
    """Show the system's folder picker on this computer. Returns "" if cancelled."""
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # otherwise it can open behind the browser
    try:
        return filedialog.askdirectory(
            parent=root, initialdir=initial, mustexist=True, title="Choose Jarvis's workspace folder"
        ) or ""
    finally:
        root.destroy()


async def browse_workspace(request):
    """POST /api/workspace/browse -> { path } or { cancelled: true }.

    Opens a folder picker on the machine running Jarvis, which is also where the
    browser is (LocalOnlyMiddleware). The folder is only returned, not applied.
    """
    if _browse_lock.locked():
        return JSONResponse({"error": "A folder picker is already open."}, status_code=409)
    async with _browse_lock:
        try:
            chosen = await asyncio.to_thread(_ask_for_folder, str(workspace.path))
        except Exception as exc:
            return JSONResponse({"error": f"Could not open a folder picker: {exc}"}, status_code=500)
    if not chosen:
        return JSONResponse({"cancelled": True})
    return JSONResponse({"path": str(Path(chosen))})


# ---------------------------------------------------------------------------
# LLM Provider & Model Configuration API (Phase C.1)
# ---------------------------------------------------------------------------

async def get_llm_config(request):
    """
    GET /api/settings/llm
    Returns current provider/model config for all roles.
    """
    from app.llm import (
        MODEL_ROLES,
        get_model_config,
        provider_default_model,
        provider_requires_api_key,
        supported_providers,
    )
    from app.llm.credentials import get_provider_api_key
    providers = {
        name: {
            "configured": not provider_requires_api_key(name) or bool(get_provider_api_key(name)),
            "requires_api_key": provider_requires_api_key(name),
            "local": not provider_requires_api_key(name),
            "default_model": provider_default_model(name),
        }
        for name in supported_providers()
    }
    return JSONResponse({
        role: {"provider": get_model_config(role).provider, "model": get_model_config(role).model}
        for role in MODEL_ROLES
    } | {"providers": providers})


async def patch_llm_config(request):
    """
    PATCH /api/settings/llm/{role}
    Update provider and/or model for a given role at runtime.
    Body: { "provider": "gemini", "model": "gemini-2.0-flash" }
    """
    from app.llm import MODEL_ROLES, set_model_config, get_model_config
    role = request.path_params.get("role", "default")
    if role not in MODEL_ROLES:
        return JSONResponse({"error": f"Unknown role '{role}'. Must be one of: {', '.join(MODEL_ROLES)}"}, status_code=400)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    current = get_model_config(role)
    provider = data.get("provider", current.provider)
    model = data.get("model", current.model)

    try:
        updated = set_model_config(role, provider=provider, model=model)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    print(f"[Config] LLM role '{role}' updated → provider={updated.provider}, model={updated.model}")
    return JSONResponse({"role": role, "provider": updated.provider, "model": updated.model})


async def get_provider_key_status(request):
    """
    GET /api/settings/keys
    Returns which providers have API keys set (boolean — never returns the key itself).
    """
    from app.llm import provider_requires_api_key, supported_providers
    from app.llm.credentials import get_provider_api_key
    providers = [name for name in supported_providers() if provider_requires_api_key(name)]
    return JSONResponse({
        p: bool(get_provider_api_key(p))
        for p in providers
    })


async def set_provider_key(request):
    """
    POST /api/settings/keys/{provider}
    Store an API key for a provider. Body: { "key": "sk-..." }
    Key is written to the local credentials file — never logged.
    """
    from app.llm import provider_requires_api_key, supported_providers
    from app.llm.credentials import set_provider_api_key
    provider = request.path_params.get("provider", "").strip().lower()
    allowed = {name for name in supported_providers() if provider_requires_api_key(name)}
    if provider not in allowed:
        return JSONResponse({"error": f"Unknown provider '{provider}'. Allowed: {sorted(allowed)}"}, status_code=400)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    key = str(data.get("key") or "").strip()
    if not key:
        return JSONResponse({"error": "key must not be empty"}, status_code=400)

    set_provider_api_key(provider, key)
    print(f"[Config] API key for '{provider}' updated.")  # intentionally do NOT log the key value
    return JSONResponse({"provider": provider, "key_set": True})


async def list_llm_models(request):
    """
    GET /api/settings/llm/models?provider=openai
    List available models for a given provider (default: the configured one).
    """
    from app.llm import get_model_config, get_provider, ProviderError
    provider_name = request.query_params.get("provider") or get_model_config("default").provider
    try:
        provider = get_provider(provider_name)
        # A network call: in a thread, so a slow provider does not freeze the server.
        models = await asyncio.to_thread(provider.list_models)
        return JSONResponse({"provider": provider_name, "models": models})
    except ProviderError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


# ---------------------------------------------------------------------------
# Bookkeeping REST API (Phase 6.2 — Hard Tasks)
# Future UI plugs into these endpoints. No SQLite knowledge required.
# ---------------------------------------------------------------------------


async def get_usage_providers(request):
    """
    GET /api/usage/providers
    Returns quota status for all known providers in one call.
    """
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_all_providers_quota_status())


async def get_usage_provider(request):
    """
    GET /api/usage/providers/{provider}
    Returns quota status for a single provider with auto-period-advancement.
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    return JSONResponse(bookkeeping_service.get_provider_usage(provider))


async def patch_usage_provider(request):
    """
    PATCH /api/usage/providers/{provider}
    Update quota_limit and/or period_start at runtime — no code change required.
    Body: { "quota_limit": 1000, "period_start": "2026-09-10", "baseline_used": 16 }
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    quota_limit = data.get("quota_limit")
    period_start = data.get("period_start")
    baseline_used = data.get("baseline_used")

    if quota_limit is not None and not isinstance(quota_limit, int):
        return JSONResponse({"error": "quota_limit must be an integer"}, status_code=400)
    if baseline_used is not None and (not isinstance(baseline_used, int) or baseline_used < 0):
        return JSONResponse({"error": "baseline_used must be a non-negative integer"}, status_code=400)

    result = bookkeeping_service.update_provider_quota(
        provider=provider,
        quota_limit=quota_limit,
        period_start=period_start,
        baseline_used=baseline_used,
    )
    if "error" in result:
        return JSONResponse(result, status_code=500)
    return JSONResponse(result)


async def get_usage_providers_recent(request):
    """
    GET /api/usage/providers/{provider}/recent?limit=50
    Recent individual operations for a provider (timeline view).
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params.get("provider")
    try:
        limit = int(request.query_params.get("limit", 50))
    except ValueError:
        limit = 50
    return JSONResponse(bookkeeping_service.get_recent_provider_usage(provider=provider, limit=limit))


async def get_usage_providers_period(request):
    """
    GET /api/usage/providers/{provider}/period?from=YYYY-MM-DD&to=YYYY-MM-DD
    Arbitrary date-range usage query for a provider.
    """
    from app.bookkeeping.service import bookkeeping_service
    provider = request.path_params["provider"]
    from_date = request.query_params.get("from")
    to_date = request.query_params.get("to")

    if not from_date:
        return JSONResponse({"error": "Missing 'from' query parameter"}, status_code=400)

    return JSONResponse(bookkeeping_service.get_usage_for_period(provider, from_date, to_date))


async def get_usage_llm(request):
    """
    GET /api/usage/llm
    Aggregate summary of LLM usage by role (router/worker/fallback) and model.
    """
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_llm_usage_summary())


async def get_usage_llm_recent(request):
    """
    GET /api/usage/llm/recent?role=router&limit=50
    Recent individual LLM invocations, optionally filtered by role.
    """
    from app.bookkeeping.service import bookkeeping_service
    role = request.query_params.get("role")
    try:
        limit = int(request.query_params.get("limit", 50))
    except ValueError:
        limit = 50
    return JSONResponse(bookkeeping_service.get_recent_llm_usage(role=role, limit=limit))


async def get_usage_tool_calls(request):
    """
    GET /api/usage/tools?outcome=rejected&limit=100
    Tool calls the model asked for, newest first: succeeded, rejected, failed or blocked.
    """
    from app.bookkeeping.service import TOOL_CALL_OUTCOMES, bookkeeping_service
    outcome = request.query_params.get("outcome") or None
    if outcome is not None and outcome not in TOOL_CALL_OUTCOMES:
        return JSONResponse(
            {"error": f"outcome must be one of: {', '.join(TOOL_CALL_OUTCOMES)}"}, status_code=400
        )
    try:
        limit = int(request.query_params.get("limit", 100))
    except ValueError:
        limit = 100
    return JSONResponse(bookkeeping_service.get_tool_calls(outcome=outcome, limit=limit))


async def get_usage_tool_summary(request):
    """GET /api/usage/tools/summary — totals by outcome and per tool."""
    from app.bookkeeping.service import bookkeeping_service
    return JSONResponse(bookkeeping_service.get_tool_call_summary())




# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent
LEGACY_FRONTEND_DIR = BASE_DIR / "frontend" / "src"
CLAUDEX_STUDIO_DIR = BASE_DIR / "claudex-studio"

routes = [
    Route("/", endpoint=root_redirect),
    Route("/index.html", endpoint=root_redirect),
    Route("/html", endpoint=legacy_ui_redirect),
    Route("/legacy", endpoint=legacy_ui_redirect),
    Route("/legacy/{path:path}", endpoint=legacy_ui_redirect),
    Route("/api/messages", endpoint=get_messages, methods=["GET"]),
    Route("/api/messages", endpoint=clear_messages, methods=["DELETE"]),
    Route("/api/status", endpoint=get_status, methods=["GET"]),
    Route("/api/chat", endpoint=post_chat, methods=["POST"]),
    Route("/api/chat/stream", endpoint=stream_chat, methods=["POST"]),
    Route("/api/chat/cancel", endpoint=cancel_chat, methods=["POST"]),
    Route("/api/chat/approval", endpoint=answer_tool_approval, methods=["POST"]),
    Route("/api/settings/tool-approval", endpoint=get_tool_approval_mode, methods=["GET"]),
    Route("/api/settings/tool-approval", endpoint=set_tool_approval_mode, methods=["POST"]),
    Route("/api/workspace", endpoint=get_workspace, methods=["GET"]),
    Route("/api/workspace", endpoint=set_workspace, methods=["POST"]),
    Route("/api/workspace/browse", endpoint=browse_workspace, methods=["POST"]),
    Route("/api/jarvis/gateway/session", endpoint=create_gateway_session, methods=["POST"]),
    Route("/api/jarvis/gateway", endpoint=gateway_request, methods=["POST"]),
    Route("/api/settings/mcp", endpoint=get_mcp_settings, methods=["GET"]),
    Route("/api/settings/mcp", endpoint=post_mcp_settings, methods=["POST"]),
    *mcp_admin.routes(),
    # LLM Provider & Model Configuration (Phase C.1)
    Route("/api/settings/llm", endpoint=get_llm_config, methods=["GET"]),
    Route("/api/settings/llm/models", endpoint=list_llm_models, methods=["GET"]),
    Route("/api/settings/llm/{role}", endpoint=patch_llm_config, methods=["PATCH"]),
    Route("/api/settings/keys", endpoint=get_provider_key_status, methods=["GET"]),
    Route("/api/settings/keys/{provider}", endpoint=set_provider_key, methods=["POST"]),
    # Bookkeeping API (Phase 6.2)
    Route("/api/usage/providers", endpoint=get_usage_providers, methods=["GET"]),
    Route("/api/usage/providers/{provider}", endpoint=get_usage_provider, methods=["GET"]),
    Route("/api/usage/providers/{provider}", endpoint=patch_usage_provider, methods=["PATCH"]),
    Route("/api/usage/providers/{provider}/recent", endpoint=get_usage_providers_recent, methods=["GET"]),
    Route("/api/usage/providers/{provider}/period", endpoint=get_usage_providers_period, methods=["GET"]),
    Route("/api/usage/llm", endpoint=get_usage_llm, methods=["GET"]),
    Route("/api/usage/llm/recent", endpoint=get_usage_llm_recent, methods=["GET"]),
    Route("/api/usage/tools", endpoint=get_usage_tool_calls, methods=["GET"]),
    Route("/api/usage/tools/summary", endpoint=get_usage_tool_summary, methods=["GET"]),
    Mount("/claudex-studio", app=StaticFiles(directory=str(CLAUDEX_STUDIO_DIR), html=True), name="claudex-studio"),
    Mount("/", app=StaticFiles(directory=str(LEGACY_FRONTEND_DIR), html=True), name="legacy-frontend"),
]



app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(LocalOnlyMiddleware)])

if __name__ == "__main__":
    uvicorn.run("app.server:app", host="127.0.0.1", port=8000, log_level="info")
