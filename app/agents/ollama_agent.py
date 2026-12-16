"""
Jarvis MCP Test Harness
=======================
A reusable interactive CLI that connects to one or more MCP servers,
discovers their tools dynamically, and uses the configured LLM provider as the reasoning layer.

To add a new MCP server later, just add an entry to MCP_SERVERS in config/settings.py.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Optional

# Ensure UTF-8 output on Windows so unicode characters in banners work correctly.
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')


from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp import types as mcp_types
from app.workspace import FILESYSTEM_SERVER, TERMINAL_SERVER, workspace
from app.llm import ProviderError, get_model_config, get_provider
from app.llm.config import provider_requires_api_key
from app.tools import tool_registry
from app.tools.discovery import DiscoveryRequest, tool_discovery
from app.tools.execution import ExecutionResult, ToolExecutionGateway
from app.tools.models import ToolSnapshot
from app.tools.selector import selector, with_companions
from app.state import ConversationMessage, PersistentStateStore, SharedSession

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
from config.settings import (
    LLM_STREAM,
    MCP_SERVERS,
    SYSTEM_PROMPT,
    TOOL_APPROVAL_MODES,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
)

# ---------------------------------------------------------------------------
# Tool name collision prevention:
# If two servers expose a tool with the same name, we prefix with server name.
# e.g.  memory__create_entities
# ---------------------------------------------------------------------------

def _tool_key(server_name: str, tool_name: str) -> str:
    """Create a unique tool identifier scoped to a server."""
    return f"{server_name}__{tool_name}"


def _parse_tool_key(tool_key: str):
    """Split a scoped tool key back into (server_name, tool_name)."""
    parts = tool_key.split("__", 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return None, tool_key


# ---------------------------------------------------------------------------
# Core agent
# ---------------------------------------------------------------------------

_STREAM_END = object()

_NO_ONE_TO_ASK = (
    "[Denied] This tool call needs the user's approval, and this endpoint has no way to ask, "
    "so it did not run. Tell the user to send the request from the Jarvis chat page."
)


async def _stream_chunks(response):
    """Read a provider's blocking stream without freezing the server between chunks."""
    chunks = iter(response)
    while True:
        chunk = await asyncio.to_thread(next, chunks, _STREAM_END)
        if chunk is _STREAM_END:
            return
        yield chunk


_DENIED_TOOL_RESULT = {
    "denied": (
        "[Denied] The user declined this tool call, so it did not run. Do not retry it. "
        "Tell the user it was not done, or ask how they want to proceed."
    ),
    "timed_out": (
        "[Denied] The user did not approve this tool call in time, so it did not run. "
        "Do not retry it. Tell the user it was not done."
    ),
    "cancelled": "[Cancelled] The user stopped the request before this tool call ran.",
}


_TERMINAL_PROMPT_MARKER = "⚡ mcp"  # what @ellery/terminal-mcp puts before cmd's prompt


def _workspace_note() -> str:
    return (
        f"\nWorkspace folder: {workspace.path}\n"
        "Files and terminal commands belong in this folder. Use full paths inside it. "
        "Anything outside it needs the user's approval for each call, so only go "
        "outside when the user asked for that place.\n"
    )


def _new_exec_id() -> str:
    # Approvals are matched by this id, so it must never repeat. id(tc) could:
    # a late click on an old card would then approve a different call.
    return f"exec-{uuid.uuid4().hex}"


def _unavailable_capability_message(capabilities: list[str], reasons: dict[str, str]) -> str:
    """Tell the user which capabilities are off and how to turn them back on."""
    parts = [
        f"{cap.replace('_', ' ')} ({reasons.get(cap, 'unavailable')})"
        for cap in capabilities
    ]
    message = "I can't do that right now: " + "; ".join(parts) + "."
    if any(reasons.get(cap, "").startswith("switched off") for cap in capabilities):
        message += " You can turn it back on under Settings > Capabilities."
    return message


class JarvisAgent:
    def __init__(self, tool_approval_mode: str = "auto"):
        model_config = get_model_config("default")
        self.model = model_config.model
        self.provider = get_provider(model_config.provider)
        self.sessions: dict[str, ClientSession] = {}   # server_name → session
        self.tool_map: dict[str, tuple[str, any]] = {} # scoped_tool_key → (server_name, mcp_tool)
        self.llm_tools: list[dict] = []                # full provider-formatted tools
        self.enabled_mcps: set[str] = set()            # which servers are currently enabled
        self.state_store = PersistentStateStore(
            os.environ.get("JARVIS_STATE_DB", "data/jarvis_state.db")
        )
        self.shared_session = SharedSession(
            user_id=os.environ.get("JARVIS_USER_ID", "default-user"),
            conversation_id=os.environ.get("JARVIS_CONVERSATION_ID", "default-conversation"),
            active_framework="jarvis",
        )
        self.state_store.save_session(self.shared_session)
        persisted = self.state_store.list_messages(self.shared_session.conversation_id)
        self.conversation: list[dict] = [
            {"role": message.role, "content": message.content}
            for message in persisted
        ] or [{"role": "system", "content": SYSTEM_PROMPT}]
        if not persisted:
            self.state_store.append_message(
                ConversationMessage(self.shared_session.conversation_id, "system", SYSTEM_PROMPT)
            )
        # A saved chat keeps its messages but always uses the current system prompt.
        if self.conversation[0].get("role") == "system":
            self.conversation[0]["content"] = SYSTEM_PROMPT
        self.failed_servers: dict[str, str] = {}
        self._mcp_policy_path = Path(os.environ.get("JARVIS_MCP_POLICY", "data/mcp_policy.json"))
        self._exit_stack = AsyncExitStack()
        self._cancel_requested = False  # set True to stop current generation

        # "auto" by default: only the web server has a UI to answer with. The
        # terminal chat and the tests run tools directly.
        self.tool_approval_mode = "auto"
        self.set_tool_approval_mode(tool_approval_mode)
        self.tool_approval_timeout = TOOL_APPROVAL_TIMEOUT_SECONDS
        self._pending_approvals: dict[str, asyncio.Future] = {}
        # Folders outside the workspace opened for the one approved call running now.
        self._granted_folders: list[Path] = []

        # A8: Create execution gateway with optional bookkeeping callback
        self.execution_gateway = ToolExecutionGateway(
            tool_registry=tool_registry,
            sessions=self.sessions,
            tool_map=self.tool_map,
            on_tool_executed=self._record_tool_usage,
        )

    def _append_message(self, message: dict) -> None:
        """Keep the in-memory provider transcript and durable transcript aligned."""
        self.conversation.append(message)
        content = message.get("content")
        if isinstance(content, str) and content:
            self.state_store.append_message(
                ConversationMessage(
                    self.shared_session.conversation_id,
                    str(message.get("role", "assistant")),
                    content,
                    framework=self.shared_session.active_framework,
                    runtime_session_id=self.shared_session.runtime_session_id,
                )
            )

    def clear_conversation(self) -> None:
        """Clear persisted and in-memory conversation history while keeping its system prompt."""
        system_message = next(
            (message for message in self.conversation if message.get("role") == "system"),
            {"role": "system", "content": SYSTEM_PROMPT},
        )
        self.state_store.clear_messages(self.shared_session.conversation_id)
        self.conversation = [system_message]
        self.state_store.append_message(
            ConversationMessage(
                self.shared_session.conversation_id,
                "system",
                system_message["content"],
                framework=self.shared_session.active_framework,
                runtime_session_id=self.shared_session.runtime_session_id,
            )
        )

    def request_cancel(self):
        """Signal the current streaming generation to stop after the next token."""
        self._cancel_requested = True
        # A tool waiting for approval must not run after Stop, and must not keep waiting.
        for future in self._pending_approvals.values():
            if not future.done():
                future.set_result("cancelled")

    def clear_cancel(self):
        self._cancel_requested = False

    # ------------------------------------------------------------------
    # Tool call approval
    # ------------------------------------------------------------------

    def pending_tool_approvals(self) -> list[str]:
        return [key for key, future in self._pending_approvals.items() if not future.done()]

    def resolve_tool_approval(self, approval_id: str, approved: bool) -> bool:
        """Answer a waiting approval. False if nothing is waiting under that id."""
        future = self._pending_approvals.get(approval_id)
        if future is None or future.done():
            return False
        future.set_result("approved" if approved else "denied")
        return True

    # ------------------------------------------------------------------
    # Workspace
    # ------------------------------------------------------------------

    async def _list_roots(self, _context) -> mcp_types.ListRootsResult:
        """The folders the filesystem server may use: the workspace and any one-call grant."""
        folders = [workspace.path, *self._granted_folders]
        return mcp_types.ListRootsResult(roots=[
            mcp_types.Root(uri=folder.as_uri(), name=folder.name or str(folder))
            for folder in folders
        ])

    async def _roots_changed(self) -> None:
        """Tell the filesystem server to fetch its folders again.

        The server holds every tool call that arrives during a refresh until the
        new folders are in force, so the next call already sees them.
        """
        session = self.sessions.get(FILESYSTEM_SERVER)
        if session is None:
            return
        try:
            await session.send_roots_list_changed()
        except Exception as exc:
            print(f"[WORKSPACE] Could not update the filesystem server's folders: {exc}")

    async def set_workspace(self, path: str) -> dict:
        """Point the tools at a new workspace folder. Raises ValueError for a bad path."""
        new_path = workspace.set(path)
        print(f"[WORKSPACE] Now {new_path}")
        await self._roots_changed()
        info = workspace.info()
        info["terminal"] = await self._move_terminal(new_path)
        return info

    async def _move_terminal(self, new_path: Path) -> str:
        """cd the terminal's shell into the workspace: "moved", "busy" or "unavailable".

        The shell stays open between requests, so it is moved as a user would. If
        a program is still running in it (a dev server, say), typing would go to
        that program instead, so the terminal is left where it is.
        """
        terminal = self.sessions.get(TERMINAL_SERVER)
        if terminal is None:
            return "unavailable"
        try:
            screen = await terminal.call_tool("getContent", {"visibleOnly": True})
            text = "".join(getattr(part, "text", "") for part in screen.content or [])
            lines = [line.rstrip() for line in text.splitlines() if line.strip()]
            last = lines[-1] if lines else ""
            # terminal-mcp starts cmd's prompt with this marker, then "$P$G" (path and ">").
            at_prompt = not lines or text.strip() == "(empty terminal)" or last.endswith(">")
            half_typed = last.startswith(_TERMINAL_PROMPT_MARKER) and ">" in last and not at_prompt
            if not (at_prompt or half_typed):
                print("[WORKSPACE] The terminal is running something; it stays in the old folder.")
                return "busy"
            if half_typed:
                # A command was typed but never sent; Escape clears cmd's input line.
                await terminal.call_tool("sendKey", {"key": "Escape"})
            await terminal.call_tool("type", {"text": f'cd /d "{new_path}"'})
            await terminal.call_tool("sendKey", {"key": "Enter"})
            return "moved"
        except Exception as exc:
            print(f"[WORKSPACE] Could not move the terminal to the new folder: {exc}")
            return "unavailable"

    def set_tool_approval_mode(self, mode: str) -> str:
        """Switch between "manual" (ask first) and "auto". Takes effect at the next tool call."""
        mode = str(mode).strip().lower()
        if mode not in TOOL_APPROVAL_MODES:
            raise ValueError(f"Tool approval mode must be one of: {', '.join(TOOL_APPROVAL_MODES)}")
        self.tool_approval_mode = mode
        return mode

    async def _approve_tool_call(self, exec_id: str, agent_name: str, server_name: str,
                                 tool_name: str, arguments: dict, outcome: dict,
                                 outside: Optional[list[str]] = None):
        """Ask the user before a tool runs. Yields the events; sets outcome["approved"]
        and outcome["decision"].

        The mode is read here, at each call, so switching to Auto mid-request lets
        the remaining calls run. A card already on screen still needs an answer.
        A call that reaches outside the workspace (``outside``) always asks.

        Waiting costs no model credits: the model's reply has been fully received
        before this point, and the next model call is made only after the answer.

        A denied, timed-out or cancelled call is recorded in the conversation so the
        model knows the tool did not run and does not claim it did.
        """
        if self.tool_approval_mode == "auto" and not outside:
            outcome["approved"], outcome["decision"] = True, "auto"
            return

        if self._cancel_requested:
            decision = "cancelled"
        else:
            # Registered before the event goes out, so even an instant click finds it.
            asked_at = time.time()
            future = asyncio.get_running_loop().create_future()
            self._pending_approvals[exec_id] = future
            try:
                yield {
                    "type": "tool_approval_required",
                    "agent": agent_name,
                    "id": exec_id,
                    "server": server_name,
                    "tool": tool_name,
                    "arguments": arguments,
                    "timeout_seconds": self.tool_approval_timeout,
                    "outside_workspace": list(outside or []),
                    "workspace": str(workspace.path),
                }
                where = f" (outside the workspace: {', '.join(outside)})" if outside else ""
                print(f"[APPROVAL] Waiting for the user: {server_name}__{tool_name}{where}")
                try:
                    decision = await asyncio.wait_for(future, self.tool_approval_timeout)
                except asyncio.TimeoutError:
                    decision = "timed_out"
            finally:
                self._pending_approvals.pop(exec_id, None)
                outcome["wait_ms"] = int((time.time() - asked_at) * 1000)

        approved = decision == "approved"
        outcome["approved"], outcome["decision"] = approved, decision
        print(f"[APPROVAL] {server_name}__{tool_name}: {decision}")
        yield {
            "type": "tool_approval_resolved",
            "agent": agent_name,
            "id": exec_id,
            "server": server_name,
            "tool": tool_name,
            "approved": approved,
            "decision": decision,
        }
        if not approved:
            message = _DENIED_TOOL_RESULT[decision]
            if outside and decision != "cancelled":
                message += (
                    f" It reached outside the workspace folder ({workspace.path}): "
                    f"{', '.join(outside)}. Work inside the workspace instead."
                )
            self._append_message({"role": "tool", "content": message})

    def _needs_approval(self, scoped_name: str, arguments: dict) -> bool:
        if self.tool_approval_mode != "auto":
            return True
        server, tool = _parse_tool_key(scoped_name)
        server = server or ""
        arguments = workspace.normalize_arguments(server, arguments)
        return bool(workspace.outside_paths(server, tool, arguments))

    def _record_tool_call(self, call: dict, outcome: str, **fields) -> None:
        """Log one tool call in bookkeeping. Logging must never break the call it describes."""
        try:
            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_tool_call(
                conversation_id=self.shared_session.conversation_id,
                outcome=outcome,
                **call,
                **fields,
            )
        except Exception as exc:
            print(f"[BOOKKEEPING] Could not record tool call {call.get('tool')}: {exc}")

    async def _run_tool_call(self, agent_name: str, scoped_name: str, arguments: dict,
                             allowed: Optional[set[str]] = None):
        """Everything that happens to one tool call the model asked for. Yields UI events.

        Each call ends in exactly one bookkeeping record: blocked, rejected,
        failed or succeeded. The conversation gets a tool message every time,
        so the model always learns what became of its request.
        """
        parts = scoped_name.split("__", 1)
        server_name = parts[0] if len(parts) == 2 else scoped_name
        real_tool_name = parts[1] if len(parts) == 2 else scoped_name
        exec_id = _new_exec_id()
        call = {"call_id": exec_id, "agent": agent_name, "server": server_name,
                "tool": real_tool_name, "arguments": arguments}
        label = "[WORKER]" if agent_name == "worker" else "[JARVIS] Fallback"

        # A tool outside the snapshot (hallucinated or unavailable) never reaches the user.
        if allowed is not None and scoped_name not in allowed:
            error_msg = (
                f"Tool '{scoped_name}' is not in the Worker's allowed tool list. "
                f"Allowed: {sorted(allowed)}. "
                "This call has been blocked by the tool-isolation guard."
            )
            print(f"\n{label} Tool call BLOCKED (Tool isolation guard): {scoped_name}")
            self._append_message({"role": "tool", "content": f"[Blocked] {error_msg}"})
            self._record_tool_call(call, "blocked", error_type="not_allowed", detail=error_msg)
            yield {"type": "tool_call_error", "agent": agent_name, "id": exec_id,
                   "server": server_name, "tool": real_tool_name, "error": error_msg}
            return

        # Relative filesystem paths mean "in the workspace"; the server would read them
        # against its own folder. Then find anything outside the workspace.
        arguments = workspace.normalize_arguments(server_name, arguments)
        call["arguments"] = arguments
        outside = workspace.outside_paths(server_name, real_tool_name, arguments)

        approval: dict = {}
        async for event in self._approve_tool_call(
            exec_id, agent_name, server_name, real_tool_name, arguments, approval, outside
        ):
            yield event
        if not approval["approved"]:
            self._record_tool_call(call, "rejected", approval=approval["decision"],
                                   wait_ms=approval.get("wait_ms"))
            return

        recorded = {"approval": approval["decision"], "wait_ms": approval.get("wait_ms")}
        yield {"type": "tool_call_start", "agent": agent_name, "id": exec_id, "server": server_name,
               "tool": real_tool_name, "arguments": arguments, "approval": approval["decision"]}
        print(f"\n{label} Tool call:")
        print(f"        {scoped_name} with args: {arguments}")

        try:
            result = await self._execute_with_grant(scoped_name, server_name, arguments, outside)
        except asyncio.CancelledError:
            # The browser went away mid-call. The tool may or may not have finished.
            self._record_tool_call(call, "failed", error_type="interrupted",
                                   detail="The request was closed while the tool was running.", **recorded)
            raise
        except Exception as exc:
            error_msg = str(exc) or type(exc).__name__
            print(f"\n{label} Tool execution failed: {scoped_name} - {error_msg}")
            self._append_message({"role": "tool", "content": f"[Error] {error_msg}"})
            self._record_tool_call(call, "failed", error_type="crashed", detail=error_msg, **recorded)
            yield {"type": "tool_call_error", "agent": agent_name, "id": exec_id,
                   "server": server_name, "tool": real_tool_name, "error": error_msg}
            return

        content = result.content if isinstance(result.content, str) else str(result.content)
        self._append_message({"role": "tool", "content": content})
        preview = content if len(content) <= 200 else content[:200] + "... [truncated]"
        print(f"{label} Tool result:")
        print(f"        {preview}")
        duration_ms = (result.metadata or {}).get("duration_ms")

        if result.is_error:
            self._record_tool_call(call, "failed", error_type=result.error_type or result.status,
                                   detail=content, result_chars=len(content),
                                   duration_ms=duration_ms, **recorded)
            yield {"type": "tool_call_error", "agent": agent_name, "id": exec_id,
                   "server": server_name, "tool": real_tool_name, "error": content}
            return

        self._record_tool_call(call, "succeeded", detail=content, result_chars=len(content),
                               duration_ms=duration_ms, **recorded)
        yield {"type": "tool_call_result", "agent": agent_name, "id": exec_id,
               "server": server_name, "tool": real_tool_name, "result": content}

    async def _execute_with_grant(self, scoped_name: str, server_name: str,
                                  arguments: dict, outside: list[str]) -> ExecutionResult:
        """Run a tool. An approved filesystem call outside the workspace gets its
        folders opened for this call only; they are closed again whatever happens."""
        if not outside or server_name != FILESYSTEM_SERVER:
            return await self.execute_tool_result(scoped_name, arguments)
        self._granted_folders = workspace.grant_folders(outside)
        print(f"[WORKSPACE] Opened for this call: {[str(f) for f in self._granted_folders]}")
        await self._roots_changed()
        try:
            return await self.execute_tool_result(scoped_name, arguments)
        finally:
            self._granted_folders = []
            # Shielded: even if the request is cancelled now, the folders still close.
            await asyncio.shield(self._roots_changed())

    # ------------------------------------------------------------------
    # MCP enable/disable policy
    # ------------------------------------------------------------------

    def _disabled_mcps(self) -> set[str]:
        try:
            return set(json.loads(self._mcp_policy_path.read_text(encoding="utf-8")).get("disabled", []))
        except (OSError, ValueError, AttributeError, TypeError):
            return set()

    def _save_mcp_policy(self, server_name: str, enabled: bool) -> None:
        disabled = self._disabled_mcps()
        (disabled.discard if enabled else disabled.add)(server_name)
        self._mcp_policy_path.parent.mkdir(parents=True, exist_ok=True)
        self._mcp_policy_path.write_text(json.dumps({"disabled": sorted(disabled)}), encoding="utf-8")

    def set_mcp_enabled(self, server_name: str, enabled: bool, save: bool = True):
        """
        Enable or disable an MCP server at runtime.
        This is the authoritative policy layer — disabled MCPs have their
        tools removed from the LLM's tool list entirely. The LLM cannot
        call, see, or infer the existence of disabled tools.
        """
        if enabled:
            self.enabled_mcps.add(server_name)
        else:
            self.enabled_mcps.discard(server_name)
        # TR-1: keep registry in sync with runtime policy
        tool_registry.set_server_enabled(server_name, enabled)
        if save:
            self._save_mcp_policy(server_name, enabled)

    def get_active_tools(self) -> list[dict]:
        """
        Return only the tool definitions for currently-enabled MCP tools.
        This uses the deterministic selector to narrow tools based on the latest user request.
        """
        # If there is no prior user message, fall back to returning all enabled tools.
        if len(self.conversation) < 2:
            snapshot = tool_registry.create_snapshot()
            active = []
            for meta in snapshot.tools:
                entry = self.tool_map.get(meta.name)
                if entry:
                    server_name, mcp_tool = entry
                    active.append(self.provider.format_tool(server_name, mcp_tool))
            return active or None

        # Extract the last user message (role == "user")
        last_user_msg = next(
            (msg["content"] for msg in reversed(self.conversation) if msg["role"] == "user"),
            "",
        )
        discovery_request = DiscoveryRequest(
            query=last_user_msg,
            enabled_only=True,
            available_only=True,
        )
        discovery_result = tool_discovery.discover(tool_registry, discovery_request)
        candidate_tools = discovery_result.candidates or tool_registry.get_tools(
            enabled_only=True,
            available_only=True,
        )
        selected_names = selector.select(last_user_msg, candidates=candidate_tools)
        # If selector could not narrow (empty list), fall back to capability‑filtered set.
        if not selected_names:
            # Fallback: use all enabled tools (same as earlier fallback).
            snapshot = tool_registry.create_snapshot()
            active = []
            for meta in snapshot.tools:
                entry = self.tool_map.get(meta.name)
                if entry:
                    server_name, mcp_tool = entry
                    active.append(self.provider.format_tool(server_name, mcp_tool))
            return active or None
        active = []
        for name in selected_names:
            entry = self.tool_map.get(name)
            if entry:
                server_name, mcp_tool = entry
                active.append(self.provider.format_tool(server_name, mcp_tool))
        return active or None

    def unavailable_capabilities(self) -> dict[str, str]:
        """Return {capability: reason} for each capability the model must not use.

        A capability is usable when at least one of its MCP servers is connected
        and switched on. The reason tells the user what to do about it.
        """
        from app.agents.multi_agent import CAPABILITY_REGISTRY

        unavailable: dict[str, str] = {}
        for capability, info in CAPABILITY_REGISTRY.items():
            servers = info["mcps"]
            if any(server in self.enabled_mcps for server in servers):
                continue
            if any(server in self.sessions for server in servers):
                unavailable[capability] = "switched off by the user in Settings"
            elif any(server in self.failed_servers for server in servers):
                unavailable[capability] = "its MCP server failed to start"
            else:
                unavailable[capability] = "no MCP server for it is connected"
        return unavailable

    def get_mcp_policy(self) -> dict[str, bool]:
        """Return a dict of {server_name: enabled} for all known servers."""
        all_servers = set(self.sessions.keys())
        return {srv: (srv in self.enabled_mcps) for srv in all_servers}

    def resolve_capability_tools(self, capabilities: list[str]) -> tuple[set[str], list]:
        """Compatibility helper mirroring the TR-2 orchestrator path."""
        capability_registry = {
            "web_research": {"mcps": ["exa", "tavily", "firecrawl"]},
            "browser_automation": {"mcps": ["playwright"]},
            "messaging": {"mcps": ["whatsapp"]},
            "filesystem": {"mcps": ["filesystem"]},
            "memory": {"mcps": ["memory"]},
            "terminal": {"mcps": ["terminal"]},
        }
        resolved_servers: set[str] = set()
        for capability in capabilities:
            if capability in capability_registry:
                resolved_servers.update(capability_registry[capability]["mcps"])

        allowed_servers = resolved_servers.intersection(self.enabled_mcps)
        eligible_meta = tool_registry.get_tools_for_servers(allowed_servers, enabled_only=True)
        return allowed_servers, eligible_meta

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    async def connect_servers(self):
        """Start all configured MCP servers and discover their tools."""
        await self._exit_stack.__aenter__()

        connected = []
        failed = []

        for server_name, config in MCP_SERVERS.items():
            try:
                server_cwd = config.get("cwd")
                args = list(config.get("args", []))
                session_options = {}
                if server_name == FILESYSTEM_SERVER:
                    # The workspace is its only folder, from the start and through
                    # roots afterwards, so a new workspace needs no restart.
                    args.append(str(workspace.path))
                    session_options["list_roots_callback"] = self._list_roots
                elif server_name == TERMINAL_SERVER:
                    server_cwd = str(workspace.path)
                if server_cwd:
                    Path(server_cwd).mkdir(parents=True, exist_ok=True)

                params = StdioServerParameters(
                    command=config["command"],
                    args=args,
                    env=config.get("env"),
                    cwd=server_cwd,
                )
                read, write = await self._exit_stack.enter_async_context(
                    stdio_client(params)
                )
                session = await self._exit_stack.enter_async_context(
                    ClientSession(read, write, **session_options)
                )
                await session.initialize()
                self.sessions[server_name] = session
                connected.append(server_name)
            except Exception as exc:
                print(f"  [ERROR] Failed to start '{server_name}': {exc}")
                failed.append(server_name)
                self.failed_servers[server_name] = str(exc) or type(exc).__name__
                # TR-1: mark any pre-existing registry entries as unavailable
                tool_registry.set_server_available(server_name, False)

        # Discover tools from every connected server and populate Qdrant semantic index
        discovered_mcp_pairs: list[tuple[str, object]] = []
        for server_name in connected:
            try:
                result = await self.sessions[server_name].list_tools()
                for tool in result.tools:
                    key = _tool_key(server_name, tool.name)
                    self.tool_map[key] = (server_name, tool)
                    self.llm_tools.append(self.provider.format_tool(server_name, tool))
                    discovered_mcp_pairs.append((server_name, tool))
            except Exception as exc:
                print(f"  [ERROR] Failed to list tools for '{server_name}': {exc}")

        if discovered_mcp_pairs:
            # Embedding is blocking network I/O; keep the event loop responsive.
            await asyncio.to_thread(
                tool_registry.register_mcp_tools, discovered_mcp_pairs, available=True
            )

        # All connected servers are enabled by default
        self.enabled_mcps = set(connected)

        # Keep what the user switched off switched off across restarts.
        for server_name in self._disabled_mcps():
            if server_name in self.enabled_mcps:
                self.set_mcp_enabled(server_name, False, save=False)

        return connected, failed

    async def shutdown(self):
        await self._exit_stack.__aexit__(None, None, None)

    # ------------------------------------------------------------------
    # Bookkeeping / Usage tracking
    # ------------------------------------------------------------------

    def _record_tool_usage(self, scoped_tool_name: str, real_tool_name: str, duration_ms: int, success: bool, error_info: Optional[str]) -> None:
        """
        Callback from ExecutionGateway to record tool usage for bookkeeping.
        This isolates bookkeeping concerns from the gateway abstraction.
        """
        # Only record usage for specific providers that need it
        server_name, _ = _parse_tool_key(scoped_tool_name)
        if server_name not in ("exa", "tavily", "firecrawl"):
            return

        from app.bookkeeping.service import bookkeeping_service

        # Try to extract actual usage count from result if available
        # This would normally come from the execution result, but since
        # we're in a callback with just the tool info, we use a default
        actual_count = 1

        bookkeeping_service.record_provider_usage(
            provider=server_name,
            operation=real_tool_name,
            success=success,
            request_count=actual_count,
            estimated_count=1,
            duration_ms=duration_ms,
            error_info=error_info,
            metadata=None,
        )

    # ------------------------------------------------------------------
    # Tool execution
    # ------------------------------------------------------------------

    async def execute_tool(self, scoped_name: str, arguments: dict) -> str:
        """Run a tool and return only its text (terminal chat)."""
        return (await self.execute_tool_result(scoped_name, arguments)).content

    async def execute_tool_result(self, scoped_name: str, arguments: dict) -> ExecutionResult:
        """
        Execute a tool using the gateway abstraction.

        The gateway handles:
        - Tool identity resolution
        - Enabled/available state checking
        - Server connection validation
        - Input validation
        - MCP execution
        - Result normalization

        This method adds console logging for observability.
        """
        # Parse the scoped name to extract server
        server_name, real_tool_name = _parse_tool_key(scoped_name)

        print(f"  [MCP] Server  : {server_name}")
        print(f"  [MCP] Tool    : {real_tool_name}")
        print(f"  [MCP] Args    : {json.dumps(arguments, indent=2)}")

        # Execute through the gateway
        result = await self.execution_gateway.execute(scoped_name, arguments)

        # Log result status
        if result.status == "success":
            print(f"  [MCP] Status  : completed")
            print(f"  [MCP] Result  : {result.content[:200]}{'...' if len(result.content) > 200 else ''}")
        elif result.is_error:
            print(f"  [MCP] Status  : {result.error_type or 'ERROR'}")
            print(f"  [MCP] Result  : {result.content}")
        else:
            print(f"  [MCP] Status  : {result.status}")
            print(f"  [MCP] Result  : {result.content}")

        return result

    # ------------------------------------------------------------------
    # LLM turn
    # ------------------------------------------------------------------

    def _messages_with_workspace(self) -> list[dict]:
        """The conversation with the workspace folder added to the system prompt."""
        first = self.conversation[0]
        if first.get("role") != "system":
            return self.conversation
        return [{**first, "content": first["content"] + "\n" + _workspace_note()}, *self.conversation[1:]]

    async def chat(self, user_message: str, *, enforce_approval: bool = False) -> str:
        """Send a message, handle any tool calls, stream the reply to stdout.

        ``enforce_approval`` is for callers that can't show an approval card: a call
        that would need one is refused instead of run.
        """
        self._append_message({"role": "user", "content": user_message})

        print("\n  [LLM] Processing request...")

        first_reply = True   # print the "Jarvis: " prefix once before streaming

        # Agentic loop: keep calling the configured provider until it returns a plain reply
        while True:
            tools_payload = self.get_active_tools()
            try:
                response = await asyncio.to_thread(
                    self.provider.chat,
                    model=self.model,
                    messages=self.conversation,
                    tools=tools_payload,
                    stream=LLM_STREAM,
                )
            except ProviderError as exc:
                # Some models (e.g. vision models) reject requests that include
                # a tools field entirely. Detect this and retry without tools.
                if not exc.supports_tools and tools_payload:
                    print("  [LLM] Model does not support tools — retrying without tool definitions.")
                    try:
                        response = await asyncio.to_thread(
                            self.provider.chat,
                            model=self.model,
                            messages=self.conversation,
                            tools=None,
                            stream=LLM_STREAM,
                        )
                    except ProviderError as exc2:
                        print(f"  [LLM] [{self.provider.name} error] {exc2}")
                        return ""
                else:
                    print(f"  [LLM] [{self.provider.name} error] {exc}")
                    return ""

            content = ""
            tool_calls = []

            if LLM_STREAM:
                # Streaming: iterate over chunks
                try:
                    async for chunk in _stream_chunks(response):
                        if chunk.message.content:
                            if first_reply and not tool_calls:
                                print("\nJarvis: ", end="", flush=True)
                                first_reply = False
                            print(chunk.message.content, end="", flush=True)
                            content += chunk.message.content
                        if chunk.message.tool_calls:
                            for tc in chunk.message.tool_calls:
                                tool_calls.append(tc)
                except Exception as exc:
                    print(f"\n  [LLM] [{self.provider.name} error] {exc}")
                    return ""
                if content:
                    print()  # newline after streamed content
            else:
                # Non-streaming: single response object
                content = response.message.content or ""
                tool_calls = response.message.tool_calls or []
                if content and not tool_calls:
                    print(f"\nJarvis: {content}")

            # --- Tool calls requested? ---
            if tool_calls:
                # Build the assistant entry; only include content if non-empty
                assistant_entry: dict = {"role": "assistant"}
                if content:
                    assistant_entry["content"] = content
                assistant_entry["tool_calls"] = [
                    {
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        }
                    }
                    for tc in tool_calls
                ]
                self._append_message(assistant_entry)
                # Execute each tool and append results
                for tc in tool_calls:
                    scoped_name = tc.function.name
                    arguments = tc.function.arguments or {}

                    print(f"\n  [LLM] Requesting tool: {scoped_name}")
                    if enforce_approval and self._needs_approval(scoped_name, arguments):
                        tool_result = _NO_ONE_TO_ASK
                    else:
                        tool_result = await self.execute_tool(scoped_name, arguments)

                    self._append_message({
                        "role": "tool",
                        "content": tool_result,
                    })
                # Reset flag so the final reply also gets the prefix
                first_reply = True
                print("\n  [LLM] Generating response...")
                continue

            # --- Plain reply ---
            reply = content.strip()
            self._append_message({"role": "assistant", "content": reply})
            return reply

    # ------------------------------------------------------------------
    # Hard 4: Fallback stream — original single-agent execution path
    # Used when the Router is unavailable or returns an irrecoverable error
    # ------------------------------------------------------------------

    async def _fallback_stream(self):
        """
        Original single-agent execution path.
        Uses all currently-enabled MCPs (via get_active_tools()) and the
        configured default model, bypassing the Router/Worker layer entirely.
        This preserves existing Jarvis functionality when the Router fails.
        """
        print(f"\n[JARVIS] Running in single-agent fallback mode with {self.provider.name} model: {self.model}")
        loop_index = 0
        MAX_LOOPS = 20

        while loop_index < MAX_LOOPS:
            loop_index += 1
            if self._cancel_requested:
                yield {"type": "request_complete", "agent": "jarvis", "cancelled": True}
                return
            tools_payload = self.get_active_tools()
            print(f"[JARVIS] Available tools for fallback: {[t['function']['name'] for t in tools_payload] if tools_payload else []}")

            try:
                response = await asyncio.to_thread(
                    self.provider.chat,
                    model=self.model,
                    messages=self._messages_with_workspace(),
                    tools=tools_payload,
                    stream=True,
                )
            except ProviderError as exc:
                if not exc.supports_tools and tools_payload:
                    try:
                        response = await asyncio.to_thread(
                            self.provider.chat,
                            model=self.model,
                            messages=self._messages_with_workspace(),
                            tools=None,
                            stream=True,
                        )
                    except Exception as exc2:
                        yield {"type": "request_error", "agent": "jarvis", "error": str(exc2)}
                        return
                else:
                    yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                    return
            except Exception as exc:
                yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                return

            content = ""
            tool_calls = []
            emitted_assistant_start = False

            cancelled = False
            t0 = time.time()
            p_tokens, c_tokens = None, None

            try:
                async for chunk in _stream_chunks(response):
                    if self._cancel_requested:
                        cancelled = True
                        break
                
                    # Extract tokens from chunk if available
                    p_eval = getattr(chunk, "prompt_eval_count", None)
                    if p_eval is not None:
                        p_tokens = p_eval
                    c_eval = getattr(chunk, "eval_count", None)
                    if c_eval is not None:
                        c_tokens = c_eval

                    delta = chunk.message.content or ""
                    if delta:
                        if not emitted_assistant_start:
                            yield {"type": "assistant_start", "agent": "jarvis"}
                            emitted_assistant_start = True
                        content += delta
                        yield {"type": "assistant_delta", "agent": "jarvis", "content": delta}
                    if chunk.message.tool_calls:
                        for tc in chunk.message.tool_calls:
                            tool_calls.append(tc)
            except Exception as exc:
                # Streams can fail after they start: dropped connection, upstream error.
                from app.bookkeeping.service import bookkeeping_service
                bookkeeping_service.record_llm_usage(
                    model=self.model,
                    role="fallback",
                    provider=self.provider.name,
                    success=False,
                    error_info=str(exc),
                )
                if emitted_assistant_start:
                    yield {"type": "assistant_complete", "agent": "jarvis"}
                yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                return

            duration_ms = int((time.time() - t0) * 1000)
            t_tokens = (p_tokens + c_tokens) if (p_tokens is not None and c_tokens is not None) else None

            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_llm_usage(
                model=self.model,
                role="fallback",
                provider=self.provider.name,
                success=True,
                prompt_tokens=p_tokens,
                completion_tokens=c_tokens,
                total_tokens=t_tokens,
                duration_ms=duration_ms
            )

            if cancelled:
                reply = content.strip()
                if reply:
                    self._append_message({"role": "assistant", "content": reply})
                if emitted_assistant_start:
                    yield {"type": "assistant_complete", "agent": "jarvis"}
                yield {"type": "request_complete", "agent": "jarvis", "cancelled": True}
                return

            if tool_calls:
                assistant_entry: dict = {"role": "assistant"}
                if content:
                    assistant_entry["content"] = content
                assistant_entry["tool_calls"] = [
                    {"function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in tool_calls
                ]
                self._append_message(assistant_entry)

                for tc in tool_calls:
                    if self._cancel_requested:
                        break  # Stop pressed: don't run the tools still waiting.
                    async for event in self._run_tool_call("jarvis", tc.function.name, tc.function.arguments or {}):
                        yield event

                continue

            reply = content.strip()
            self._append_message({"role": "assistant", "content": reply})
            if emitted_assistant_start:
                yield {"type": "assistant_complete", "agent": "jarvis"}
            yield {"type": "request_complete", "agent": "jarvis"}
            print(f"\n[JARVIS] Fallback stream completed")
            print(f"[JARVIS] Final response generated")
            print("="*50 + "\n")
            return

        print(f"\n[JARVIS] Fallback stream completed (Max loops exceeded)")
        print("="*50 + "\n")
        yield {"type": "request_error", "agent": "jarvis", "error": "Max tool-call loops exceeded."}
        yield {"type": "request_complete", "agent": "jarvis"}


    # ------------------------------------------------------------------
    # Streaming LLM turn — yields structured events for SSE delivery
    # ------------------------------------------------------------------

    async def chat_stream(self, user_message: str, planning_mode: str = "AUTO"):
        """
        Async generator that yields structured event dicts.

        Event types emitted:
          request_start
          assistant_start
          assistant_delta   { content: str }
          tool_approval_required { id, server, tool, arguments, timeout_seconds }
          tool_approval_resolved { id, server, tool, approved, decision }
          tool_call_start   { id, server, tool, arguments, approval: auto|approved }
          tool_call_result  { id, server, tool, result }
          tool_call_error   { id, server, tool, error }
          assistant_complete
          request_complete
          request_error     { error: str }
        """
        from app.agents.multi_agent import Router, CAPABILITY_REGISTRY, Worker, ROUTER_FAILED
        from app.agents.planner import Planner

        print("\n" + "="*50)
        print("[JARVIS] New request")
        print(f"[JARVIS] User: {user_message!r}")

        self.clear_cancel()
        # Settings changes apply to the next request, including the fallback path.
        default_config = get_model_config("default")
        self.model = default_config.model
        self.provider = get_provider(default_config.provider)

        self._append_message({"role": "user", "content": user_message})
        yield {"type": "request_start", "agent": "jarvis"}

        planner = Planner()
        needs_plan = True
        if planning_mode == "OFF":
            needs_plan = False
        elif planning_mode == "AUTO":
            words = user_message.split()
            if len(words) < 5 and not any(kw in user_message.lower() for kw in ["find", "search", "create", "analyze", "plan"]):
                needs_plan = False
                
        if not needs_plan:
            print(f"[PLANNER] Skipped (mode={planning_mode})")
            planner_result = None
        else:
            try:
                planner_result = await asyncio.to_thread(planner.plan, user_message)
                if planner_result:
                    print(f"[PLANNER] Goal: {planner_result.goal}")
                    print(f"[PLANNER] Steps: {planner_result.steps}")
                    print(f"[PLANNER] Hints: {planner_result.hints}")
                else:
                    print("[PLANNER] Plan returned no actionable steps.")
            except (ProviderError, ValueError) as exc:
                print(f"[PLANNER] Failed: {exc}")
                planner_result = None

        # -----------------------------------------------------------------------
        # Medium 1: Run Router to classify the request
        # -----------------------------------------------------------------------
        router = Router()

        print(f"\n[ROUTER] Starting")
        print(f"[ROUTER] Model: {router.model}")
        unavailable_caps = self.unavailable_capabilities()
        if unavailable_caps:
            print(f"[ROUTER] Unavailable capabilities: {unavailable_caps}")
        decision = await router.route(
            user_message,
            self.conversation,
            planner_result.to_dict() if planner_result else None,
            unavailable_capabilities=unavailable_caps,
        )

        # -----------------------------------------------------------------------
        # Hard 4: Fallback — if Router failed, run single-agent with all enabled tools
        # -----------------------------------------------------------------------
        if decision is ROUTER_FAILED or decision.get("_router_failed"):
            print(f"\n[ROUTER] Decision: ROUTER_FAILED (fallback triggered)")
            # Fall back to full single-agent execution (original behaviour)
            async for event in self._fallback_stream():
                yield event
            return

        print(f"[ROUTER] Decision:")
        print(f"        task_type: {decision.get('task_type')}")
        print(f"        action: {decision.get('action')}")
        print(f"        capabilities: {decision.get('capabilities')}")
        print(f"        response: {decision.get('response')}")
        print(f"        worker_instruction: {decision.get('worker_instruction')}")
        print(f"        reason: {decision.get('reason')}")

        blocked_caps = [
            cap for cap in decision.get("unavailable_capabilities", [])
            if cap in unavailable_caps
        ]
        if decision.get("action") == "delegate" and blocked_caps and not decision.get("capabilities"):
            # Every capability the Router picked is off: say so instead of running
            # a Worker that has no tools and might pretend to do the task.
            decision = {
                **decision,
                "action": "respond",
                "response": _unavailable_capability_message(blocked_caps, unavailable_caps),
            }
            print("[ROUTER] Requested capabilities are unavailable; answering directly.")

        if decision.get("action") == "respond":
            response_text = decision["response"]
            print("[ROUTER] Decision: direct_response")
            self._append_message({"role": "assistant", "content": response_text})
            yield {"type": "assistant_start", "agent": "jarvis"}
            if response_text:
                yield {"type": "assistant_delta", "agent": "jarvis", "content": response_text}
            yield {"type": "assistant_complete", "agent": "jarvis"}
            yield {"type": "request_complete", "agent": "jarvis"}
            return

        # -----------------------------------------------------------------------
        # TR-3: Resolve capabilities → Tool Snapshot → Worker tools
        #
        # Step 1: capability names → server names  (CAPABILITY_REGISTRY, unchanged)
        # Step 2: Create a ToolSnapshot from the Registry. The registry inherently
        #         filters out disabled tools and disabled servers.
        # Step 3: Map snapshot back to provider-formatted tools using tool_map.
        #         (MCP execution paths remain completely unchanged)
        # -----------------------------------------------------------------------
        if self._cancel_requested:
            yield {"type": "request_complete", "agent": "jarvis", "cancelled": True}
            return

        requested_caps = decision.get("capabilities", [])
        resolved_servers: set[str] = set()
        for cap in requested_caps:
            if cap in CAPABILITY_REGISTRY:
                for mcp in CAPABILITY_REGISTRY[cap]["mcps"]:
                    resolved_servers.add(mcp)

        # TR-3: Create the immutable snapshot representing enabled tools for these servers
        search_query = decision.get("worker_instruction") or user_message
        if planner_result:
            search_query = " ".join([
                search_query,
                planner_result.goal,
                " ".join(planner_result.steps),
                " ".join(planner_result.hints),
            ])
        if not resolved_servers:
            candidate_snapshot = ToolSnapshot(tools=[])
        else:
            discovered_tools = await asyncio.to_thread(
                tool_registry.search_tools_by_group,
                search_query,
                [
                    CAPABILITY_REGISTRY[cap]["mcps"]
                    for cap in requested_caps
                    if cap in CAPABILITY_REGISTRY
                ],
                enabled_only=True,
                available_only=True,
            )
            if not discovered_tools:
                print("[TOOL SEARCH] No metadata matches; using capability candidates.")
                candidates = tool_registry.get_tools(
                    servers=resolved_servers,
                    enabled_only=True,
                    available_only=True,
                )
                candidate_snapshot = ToolSnapshot(tools=candidates)
            else:
                candidate_snapshot = ToolSnapshot(tools=discovered_tools)
        selected_names = await asyncio.to_thread(
            selector.select,
            search_query,
            candidates=candidate_snapshot.tools,
        )
        if candidate_snapshot.tools and not selected_names:
            print("[TOOL SEARCH] Selector found no confident matches; using capability candidates.")
            selected_names = candidate_snapshot.tool_names
        # Add tools the selected ones depend on (e.g. terminal type → sendKey),
        # even when retrieval did not return them as candidates.
        server_tools = {
            meta.name: meta
            for meta in tool_registry.get_tools(
                servers=resolved_servers, enabled_only=True, available_only=True
            )
        } if resolved_servers else {}
        pool = {meta.name: meta for meta in candidate_snapshot.tools}
        for name, meta in server_tools.items():
            pool.setdefault(name, meta)
        selected_names = with_companions(selected_names, pool)
        snapshot = ToolSnapshot(
            tools=[pool[name] for name in selected_names if name in pool]
        )

        # Boundary: ToolSnapshot -> provider format (using self.tool_map for raw tools)
        # tool_map is the execution-side lookup; we only reach through it here
        # to format tools for the LLM — actual MCP calls still use tool_map directly.
        worker = Worker(tools=[])
        allowed_tools: list[dict] = []
        for meta in snapshot.tools:
            entry = self.tool_map.get(meta.name)
            if entry is None:
                continue
            server_name, mcp_tool = entry
            allowed_tools.append(worker.provider.format_tool(server_name, mcp_tool))
            
        worker.tools = allowed_tools
        worker.allowed_tool_names = snapshot.tool_names

        print(f"\n[ORCHESTRATOR] Processing router decision")
        print(f"[ORCHESTRATOR] Selected capabilities: {requested_caps}")
        print(f"[ORCHESTRATOR] Enabled MCPs considered: {sorted(self.enabled_mcps)}")
        print(f"[ORCHESTRATOR] Selected MCPs: {sorted(resolved_servers)}")
        print(f"[ORCHESTRATOR] Registry-eligible tools: {len(snapshot)} (enabled_only=True)")
        print(f"[ORCHESTRATOR] Selected tools:")
        for t_def in allowed_tools:
            print(f"        - {t_def['function']['name']}")
        print(f"[ORCHESTRATOR] Creating worker")

        # -----------------------------------------------------------------------
        # Medium 3: Build Worker with restricted tools
        # Hard 1: Worker.allowed_tool_names provides the enforcement lookup
        # -----------------------------------------------------------------------
        print(f"\n[WORKER] Starting")
        print(f"[WORKER] Model: {worker.model}")
        print(f"[WORKER] Available tools:")
        for t_name in sorted(worker.allowed_tool_names):
            print(f"        - {t_name}")

        worker_sys_prompt = worker.build_system_prompt(
            decision.get("worker_instruction") or user_message
        )
        worker_sys_prompt += _workspace_note()
        if blocked_caps:
            worker_sys_prompt += (
                "\nUnavailable for this task: "
                + _unavailable_capability_message(blocked_caps, unavailable_caps)
                + " Do the rest of the task, and tell the user which part you could not do.\n"
            )

        loop_index = 0
        MAX_LOOPS = 20  # guard against runaway tool loops
        first_worker_turn = True
        tool_retry_attempted = False

        while loop_index < MAX_LOOPS:
            loop_index += 1
            if self._cancel_requested:
                yield {"type": "request_complete", "agent": "jarvis", "cancelled": True}
                return
            # Medium 3 / Hard 1: use ONLY the Worker's restricted tool list
            tools_payload = allowed_tools if allowed_tools else None

            # Inject Worker system prompt into a scoped conversation copy
            scoped_conversation = [
                {"role": "system", "content": self.conversation[0]["content"] + "\n\n" + worker_sys_prompt}
            ]
            scoped_conversation.extend(self.conversation[1:])
            if tool_retry_attempted and first_worker_turn:
                scoped_conversation.append({
                    "role": "user",
                    "content": (
                        "Your previous response did not call a tool. This delegated task requires "
                        "using the available tools before answering. Call the most relevant tool now; "
                        "do not claim the tools are unavailable."
                    ),
                })

            # --- Call the LLM (stream=True for real-time token delivery) ---
            tools_supported = bool(tools_payload)
            try:
                response = await asyncio.to_thread(
                    worker.provider.chat,
                    model=worker.model,
                    messages=scoped_conversation,
                    tools=tools_payload,
                    stream=True,
                )
            except ProviderError as exc:
                if not exc.supports_tools and tools_payload:
                    tools_supported = False
                    try:
                        response = await asyncio.to_thread(
                            worker.provider.chat,
                            model=worker.model,
                            messages=scoped_conversation,
                            tools=None,
                            stream=True,
                        )
                    except Exception as exc2:
                        yield {"type": "request_error", "agent": "jarvis", "error": str(exc2)}
                        return
                else:
                    yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                    return
            except Exception as exc:
                yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                return

            content = ""
            tool_calls = []
            emitted_assistant_start = False
            buffered_first_turn = first_worker_turn

            # --- Consume the streaming response synchronously (provider clients are sync) ---
            cancelled = False
            t0 = time.time()
            p_tokens, c_tokens = None, None

            try:
                async for chunk in _stream_chunks(response):
                    if self._cancel_requested:
                        cancelled = True
                        break
                
                    # Extract tokens from chunk if available
                    p_eval = getattr(chunk, "prompt_eval_count", None)
                    if p_eval is not None:
                        p_tokens = p_eval
                    c_eval = getattr(chunk, "eval_count", None)
                    if c_eval is not None:
                        c_tokens = c_eval

                    delta = chunk.message.content or ""
                    if delta:
                        content += delta
                        if not buffered_first_turn:
                            if not emitted_assistant_start:
                                yield {"type": "assistant_start", "agent": "jarvis"}
                                emitted_assistant_start = True
                            yield {"type": "assistant_delta", "agent": "jarvis", "content": delta}
                    if chunk.message.tool_calls:
                        for tc in chunk.message.tool_calls:
                            tool_calls.append(tc)
            except Exception as exc:
                # Streams can fail after they start: dropped connection, upstream error.
                from app.bookkeeping.service import bookkeeping_service
                bookkeeping_service.record_llm_usage(
                    model=worker.model,
                    role="worker",
                    provider=worker.provider.name,
                    success=False,
                    error_info=str(exc),
                )
                if emitted_assistant_start:
                    yield {"type": "assistant_complete", "agent": "jarvis"}
                yield {"type": "request_error", "agent": "jarvis", "error": str(exc)}
                return

            duration_ms = int((time.time() - t0) * 1000)
            t_tokens = (p_tokens + c_tokens) if (p_tokens is not None and c_tokens is not None) else None

            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_llm_usage(
                model=worker.model,
                role="worker",
                provider=worker.provider.name,
                success=True,
                prompt_tokens=p_tokens,
                completion_tokens=c_tokens,
                total_tokens=t_tokens,
                duration_ms=duration_ms
            )

            if cancelled:
                reply = content.strip()
                if reply:
                    self._append_message({"role": "assistant", "content": reply})
                if emitted_assistant_start:
                    yield {"type": "assistant_complete", "agent": "jarvis"}
                yield {"type": "request_complete", "agent": "jarvis", "cancelled": True}
                return

            if first_worker_turn and tools_supported and not tool_calls:
                if not tool_retry_attempted:
                    tool_retry_attempted = True
                    print("[WORKER] No tool call on delegated request; retrying with tool-use instruction.")
                    continue

                # Asked twice and it still answered in words, usually a question back to the
                # user ("which number?"). Show that. Only a blank reply is a failure.
                if not content.strip():
                    error_msg = (
                        "The worker did not call any available tools, so this request could not be completed. "
                        "Please retry."
                    )
                    print(f"[WORKER] {error_msg}")
                    yield {"type": "request_error", "agent": "jarvis", "error": error_msg}
                    yield {"type": "request_complete", "agent": "jarvis"}
                    return

            if buffered_first_turn:
                first_worker_turn = False
                content, plan_steps = worker.extract_plan(content)
                if plan_steps:
                    print(f"[WORKER PLAN] {' -> '.join(plan_steps)}")
                    yield {
                        "type": "plan_created",
                        "agent": "worker",
                        "id": "worker_plan_1",
                        "steps": plan_steps,
                    }
                if content:
                    yield {"type": "assistant_start", "agent": "jarvis"}
                    emitted_assistant_start = True
                    yield {"type": "assistant_delta", "agent": "jarvis", "content": content}

            # --- Tool calls ---
            if tool_calls:
                # Save assistant turn with tool_calls
                assistant_entry: dict = {"role": "assistant"}
                if content:
                    assistant_entry["content"] = content
                assistant_entry["tool_calls"] = [
                    {"function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in tool_calls
                ]
                self._append_message(assistant_entry)

                for tc in tool_calls:
                    if self._cancel_requested:
                        break  # Stop pressed: don't run the tools still waiting.
                    # Hard 1: only tools in the Worker's snapshot may run.
                    async for event in self._run_tool_call(
                        "worker", tc.function.name, tc.function.arguments or {},
                        allowed=worker.allowed_tool_names,
                    ):
                        yield event

                # Loop again to get the post-tool reply
                continue

            # --- Plain assistant reply, loop ends ---
            reply = content.strip()
            if not reply:
                yield {"type": "request_error", "agent": "jarvis", "error": "The model returned an empty reply. Please retry."}
                yield {"type": "request_complete", "agent": "jarvis"}
                return
            self._append_message({"role": "assistant", "content": reply})

            if emitted_assistant_start:
                yield {"type": "assistant_complete", "agent": "jarvis"}
            yield {"type": "request_complete", "agent": "jarvis"}
            print(f"\n[WORKER] Completed")
            print(f"\n[JARVIS] Final response generated")
            print("="*50 + "\n")
            return

        # Exceeded loop guard
        print(f"\n[WORKER] Completed (Max loops exceeded)")
        print(f"\n[JARVIS] Final response generated with error")
        print("="*50 + "\n")
        yield {"type": "request_error", "agent": "jarvis", "error": "Max tool-call loops exceeded."}
        yield {"type": "request_complete", "agent": "jarvis"}



# ---------------------------------------------------------------------------
# Startup banner & validation
# ---------------------------------------------------------------------------

def validate_provider():
    """
    Check the configured default provider is reachable.

    For Ollama: verifies the model is present in the local model list.
    For providers that need an API key: just verifies the key is set. We skip
    list_models() because they do not need a local model pull, and an invalid
    model name fails clearly at the first chat() call.
    """
    model_config = get_model_config("default")
    provider = get_provider(model_config.provider)

    # For paid providers, check the API key is present and skip list_models()
    if provider_requires_api_key(provider.name):
        from app.llm.credentials import get_provider_api_key
        key = get_provider_api_key(provider.name)
        if not key:
            print(f"\n[WARNING] No API key found for provider '{provider.name}'.")
            print(f"          Set {provider.name.upper()}_API_KEY in .env or configure it via the UI.")
            print(f"          Jarvis will start but LLM calls will fail until a key is set.\n")
        else:
            print(f"[OK] Provider '{provider.name}' API key is set.")
        return True  # Allow startup even without a key — user may set it via UI

    # For Ollama: check model is available locally
    try:
        available = provider.list_models()
    except ProviderError as exc:
        print(f"\n[FATAL] Cannot reach {provider.name} provider: {exc}")
        return False

    if not any(model_config.model in model for model in available):
        print(f"\n[FATAL] Model '{model_config.model}' is not available from {provider.name}.")
        print(f"        Available models: {available}")
        print(f"        Configure an available {provider.name} model in app.llm.config.")
        return False

    return True


def print_banner(connected: list, failed: list, tool_map: dict):
    model_config = get_model_config("default")
    print("\n" + "=" * 50)
    print("         Jarvis MCP Test Harness")
    print("=" * 50)
    print(f"\n  Provider: {model_config.provider}")
    print(f"  Model  : {model_config.model}\n")

    print("  Connected MCP Servers:")
    for name in connected:
        print(f"    ✓ {name}")
    for name in failed:
        print(f"    ✗ {name}  (failed to start)")

    print("\n  Available MCP Tools:")
    for key, (server_name, mcp_tool) in tool_map.items():
        _, tool_name = _parse_tool_key(key)
        print(f"    ✓ {tool_name}  [{server_name}]")

    print("\n  Type your message and press Enter.")
    print("  Type  'exit'  or  'quit'  to stop.\n")
    print("=" * 50 + "\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def run_agent():
    # 1. Validate the provider before doing anything else
    if not validate_provider():
        return

    agent = JarvisAgent()

    print("\nStarting MCP servers...")
    connected, failed = await agent.connect_servers()

    if not connected:
        print("[FATAL] No MCP servers connected. Exiting.")
        await agent.shutdown()
        return

    print_banner(connected, failed, agent.tool_map)

    # 2. Interactive loop
    try:
        while True:
            try:
                user_input = input("Jarvis> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue

            if user_input.lower() in {"exit", "quit"}:
                print("Goodbye!")
                break

            await agent.chat(user_input)
            print()  # blank line after each reply for readability

    finally:
        await agent.shutdown()


if __name__ == "__main__":
    asyncio.run(run_agent())
