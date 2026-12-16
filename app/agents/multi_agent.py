"""
Jarvis Multi-Agent Architecture
===============================
Implements the Router → Orchestrator → Worker layer around the existing Jarvis ecosystem.

Hard Task Enforcement:
  Hard 1: Worker receives only resolved tools — enforced at Orchestrator level (ollama_agent.py)
  Hard 2: Disabled MCP enforcement — resolved_servers intersected with enabled_mcps
  Hard 3: Router hallucination protection — validate_decision() sanitises the Router's output
  Hard 4: Fallback — ROUTER_FAILED sentinel triggers single-agent execution in Orchestrator
  Hard 5: Multi-tool execution — allowed_tools can span multiple MCPs for a single capability
"""

import asyncio
import json
import logging
import re
import time
from app.llm import ProviderError, get_model_config, get_provider
from app.agents.context import canonical_jarvis_context

# Configure simple logging
logger = logging.getLogger("jarvis.multi_agent")

_CAPABILITY_INTENT_PATTERNS = {
    "memory": re.compile(r"\b(?:memory|remember|recollect|recall|forget|forgot|stored|save|saved)\b", re.IGNORECASE),
    "messaging": re.compile(r"\b(?:whatsapp|message|contact|send)\b", re.IGNORECASE),
    "browser_automation": re.compile(
        r"\b(?:navigate|click|type|fill|browse|website|webpage|youtube|url)\b",
        re.IGNORECASE,
    ),
    "filesystem": re.compile(r"\b(?:file|folder|directory|write|list)\b", re.IGNORECASE),
    "terminal": re.compile(r"\b(?:terminal|shell|cmd|command|run|execute|pytest|npm|git|install|pip|python)\b", re.IGNORECASE),
    "web_research": re.compile(r"\b(?:search|research|latest|current|news|price|prices)\b", re.IGNORECASE),
}

# This is an intent boundary, not a second router: external-world requests are
# delegated to the matching capability, while repository work remains native
# to the framework handling that task.
CAPABILITY_SELECTION_CONTRACT = (
    "For external-world actions (messaging, browser interaction, memory, or web "
    "research), delegate to the matching Jarvis capability and use its MCP tools. "
    "Do not inspect the repository to discover or simulate those capabilities. "
    "Repository files, shell commands, and code changes should remain native "
    "repository tasks unless the user explicitly asks for a Jarvis capability."
)

# ---------------------------------------------------------------------------
# Capability Registry (Easy 4)
# ---------------------------------------------------------------------------
# Maps high-level capability names → MCP server keys (as defined in settings.py)
CAPABILITY_REGISTRY = {
    "web_research": {
        "description": "Searching the web, extracting factual content from pages, and crawled summaries.",
        "mcps": ["exa", "tavily", "firecrawl"]
    },
    "browser_automation": {
        "description": "Controlling the web browser, interacting with web UI (clicking, typing, logging in).",
        "mcps": ["playwright"]
    },
    "messaging": {
        "description": "Reading and sending WhatsApp chats, searching WhatsApp contacts.",
        "mcps": ["whatsapp"]
    },
    "filesystem": {
        "description": "Reading, writing, listing, and inspecting files on the local filesystem.",
        "mcps": ["filesystem"]
    },
    "memory": {
        "description": "Retrieving past facts, saving entities, logging user observations.",
        "mcps": ["memory"]
    },
    "terminal": {
        "description": (
            "Executing shell commands, running tests (pytest, npm test), running scripts, "
            "package installation (pip, npm), system inspection, local git operations (git status, git diff, git log), "
            "checking Python/Node versions, running build commands. "
            "Uses a full PTY-based headless terminal. "
            "To run a command, use: type(command) → sendKey('Enter') → getContent(). "
            "For long-running commands, use createSession for an isolated session. "
            "DO NOT use for remote git push/pull or GitHub operations."
        ),
        "mcps": ["terminal"]
    }
}

# ---------------------------------------------------------------------------
# Sentinel — Hard 4 (Fallback)
# ---------------------------------------------------------------------------
# Returned by Router.route() when it fails entirely. The Orchestrator detects
# this and falls back to the original single-agent execution path.
ROUTER_FAILED = {"_router_failed": True}

# ---------------------------------------------------------------------------
# Hard 3: Decision Validator
# ---------------------------------------------------------------------------

def validate_decision(
    decision: dict,
    unavailable: dict[str, str] | None = None,
    capabilities: dict[str, dict] | None = None,
) -> dict:
    """
    Sanitise and validate a Router decision before the Orchestrator uses it.

    Rules enforced:
    1. If not a dict, reject entirely → return ROUTER_FAILED.
    2. Fill in any missing required fields with safe defaults.
    3. Strip unknown capability names (not in ``capabilities``, which defaults to
       the built-in CAPABILITY_REGISTRY).
    4. Strip unknown MCP names in capability lists — not needed here because
       we only use capability names; MCPs come from CAPABILITY_REGISTRY.
    5. Strip capabilities listed in ``unavailable`` (switched off in Settings or
       not connected) and record them in ``unavailable_capabilities``.
    6. Log any corrections made for observability.

    Returns a clean, safe decision dict, or ROUTER_FAILED if it is irrecoverable.
    """
    if not isinstance(decision, dict):
        logger.warning("Router returned non-dict — falling back.")
        return ROUTER_FAILED

    # Don't mutate the original
    d = dict(decision)
    corrections = []

    if d.get("action") not in ("respond", "delegate"):
        d["action"] = "delegate"
        corrections.append("action defaulted to 'delegate'")

    if d["action"] == "respond" and not isinstance(d.get("response"), str):
        d["action"] = "delegate"
        corrections.append("invalid direct response changed to 'delegate'")

    # --- Fill missing required fields ---
    if "task_type" not in d or not isinstance(d.get("task_type"), str):
        d["task_type"] = "general_chat"
        corrections.append("task_type defaulted to 'general_chat'")

    if "capabilities" not in d or not isinstance(d.get("capabilities"), list):
        d["capabilities"] = []
        corrections.append("capabilities defaulted to []")

    if "worker_instruction" not in d or not isinstance(d.get("worker_instruction"), str):
        d["worker_instruction"] = ""
        corrections.append("worker_instruction defaulted to ''")

    if "reason" not in d or not isinstance(d.get("reason"), str):
        d["reason"] = "(no reason provided)"
        corrections.append("reason defaulted")

    if d["action"] == "respond":
        d["capabilities"] = []
        d["worker_instruction"] = ""

    # --- Strip unknown capability names (Hard 3) ---
    known = CAPABILITY_REGISTRY if capabilities is None else capabilities
    unknown_caps = [c for c in d["capabilities"] if not isinstance(c, str) or c not in known]
    if unknown_caps:
        d["capabilities"] = [c for c in d["capabilities"] if isinstance(c, str) and c in known]
        corrections.append(f"stripped unknown capabilities: {unknown_caps}")

    # --- Strip capabilities the user switched off or that are not connected ---
    unavailable = unavailable or {}
    blocked_caps = [c for c in d["capabilities"] if c in unavailable]
    d["unavailable_capabilities"] = blocked_caps
    if blocked_caps:
        d["capabilities"] = [c for c in d["capabilities"] if c not in unavailable]
        corrections.append(f"stripped unavailable capabilities: {blocked_caps}")

    if corrections:
        logger.warning(f"Router decision repaired — corrections: {corrections}")

    logger.info(f"Validated Router decision: {json.dumps(d, indent=2)}")
    return d


# ---------------------------------------------------------------------------
# Router (Easy 2)
# ---------------------------------------------------------------------------

class Router:
    def __init__(
        self,
        model: str | None = None,
        provider: str | None = None,
        capabilities: dict[str, dict] | None = None,
    ):
        self.capabilities = CAPABILITY_REGISTRY if capabilities is None else capabilities
        config = get_model_config("router")
        self.model = model or config.model
        self.provider = get_provider(provider or config.provider)

    def _build_system_prompt(self, unavailable: dict[str, str] | None = None) -> str:
        unavailable = unavailable or {}
        capabilities_desc = ""
        installed = []
        for cap, info in self.capabilities.items():
            if cap in unavailable:
                continue
            if cap not in CAPABILITY_REGISTRY:
                installed.append(cap)
            capabilities_desc += f"- {cap}: {info['description']} (MCP servers: {', '.join(info['mcps'])})\n"
        if not capabilities_desc:
            capabilities_desc = "(none: every capability is switched off or not connected)\n"

        unavailable_desc = ""
        if unavailable:
            lines = "".join(f"- {cap}: {reason}\n" for cap, reason in unavailable.items())
            unavailable_desc = (
                "\nUnavailable Capabilities (never select these):\n"
                f"{lines}"
                "If the request needs one of these, use action \"respond\" and tell the user "
                "that this capability is unavailable and why. For a capability switched off "
                "in Settings, tell them they can turn it back on under Settings > Capabilities. "
                "Do not pretend to do the task.\n"
            )

        installed_rule = (
            f"- The capabilities {', '.join(installed)} were installed by the user and are available now, "
            "even if earlier messages say otherwise. Requests matching one of their descriptions MUST "
            "use action \"delegate\" with that capability.\n"
            if installed else ""
        )
        prompt = f"""{canonical_jarvis_context()}

You are the Router for Jarvis.
Your job is to either answer a simple request directly or delegate it to the Worker.

Available Capabilities:
{capabilities_desc}{unavailable_desc}

You MUST return a JSON object with the following fields:
- action: Either "respond" for a simple request you can answer reliably without tools, current information, or external actions, or "delegate" for everything else.
- response: The complete answer when action is "respond". Use an empty string when action is "delegate".
- task_type: A short string identifying the task category (e.g., "web_research", "browser_task", "messaging_task", "filesystem_task", "memory_task", or "general_chat").
- capabilities: A JSON array of capability names from the list above only. Can be empty [] if no specialist tool is needed (e.g. for simple chat).
- worker_instruction: A clear, actionable directive for the Worker LLM to execute. Do not include your internal planning.
- reason: A brief explanation of why you chose these capabilities.

STRICT RULES:
- {CAPABILITY_SELECTION_CONTRACT}
- Only use capability names exactly as listed above. Do not invent new capability names.
- Use action "respond" only for greetings, casual conversation, simple factual questions, basic explanations, and other requests comfortably within your capabilities.
- Use action "delegate" if the request needs any MCP tool, external action, web search, current or time-sensitive information, specialized or deep reasoning, multi-step execution, or if you are uncertain.
- Any request involving Jarvis memory, including "remember me", "recollect your memory", "use your memory", recalling stored facts, or saving information, MUST use action "delegate" with capability "memory", unless memory is listed under Unavailable Capabilities. Do not answer these from general knowledge or claim that memory is unavailable when it is listed as available.
- Requests involving WhatsApp, files, websites, messages, rides, or searching MUST also use action "delegate" with the matching capability, unless that capability is listed under Unavailable Capabilities.
{installed_rule}- Never answer a request for latest, current, recent, live, or externally verified information from model knowledge. Delegate it.
- For action "respond", set capabilities to [], worker_instruction to "", and put only the user-facing answer in response.
- For action "delegate", set response to "" and provide the required capability names and worker_instruction.
- Do not output any markdown code blocks, explanations, or text outside the JSON object. Return ONLY valid JSON.

Example output:
{{
    "action": "delegate",
    "response": "",
  "task_type": "web_research",
  "capabilities": ["web_research"],
  "worker_instruction": "Compare current RTX 5070 listings in India and identify the best options.",
  "reason": "The user is asking for current external web information."
}}
"""
        return prompt

    async def route(
        self,
        user_message: str,
        context: list[dict],
        planner_result: dict | None = None,
        unavailable_capabilities: dict[str, str] | None = None,
    ) -> dict:
        """
        Analyze user message and context to produce a structured routing decision.

        ``unavailable_capabilities`` maps a capability name to the reason it cannot
        be used (switched off in Settings, or not connected). Those capabilities are
        left out of the prompt and stripped from the decision.

        Returns ROUTER_FAILED (Hard 4 sentinel) if the Router model is unavailable,
        times out, or returns unrecoverable output. The Orchestrator handles the fallback.
        """
        messages = [
            {"role": "system", "content": self._build_system_prompt(unavailable_capabilities)}
        ]

        # Add a slice of recent conversation context (last 6 turns)
        for msg in context[-6:]:
            if msg["role"] in ("user", "assistant") and msg.get("content"):
                messages.append({"role": msg["role"], "content": msg["content"]})

        if planner_result:
            messages.append({
                "role": "system",
                "content": (
                    "Advisory Planner result follows. Use it as additional context, "
                    "but verify it against the user request and do not treat it as authoritative:\n"
                    + json.dumps(planner_result, ensure_ascii=True)
                ),
            })
        messages.append({"role": "user", "content": user_message})

        logger.info(f"Routing request with model '{self.model}'...")

        try:
            # response_format="json" asks the provider to guarantee a JSON response
            t0 = time.time()
            response = await asyncio.to_thread(
                self.provider.chat,
                model=self.model,
                messages=messages,
                response_format="json",
            )
            duration_ms = int((time.time() - t0) * 1000)

            # Extract token counts if exposed by the provider
            p_tokens = getattr(response, "prompt_eval_count", None)
            c_tokens = getattr(response, "eval_count", None)
            t_tokens = (p_tokens + c_tokens) if (p_tokens is not None and c_tokens is not None) else None

            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_llm_usage(
                model=self.model,
                role="router",
                provider=self.provider.name,
                success=True,
                prompt_tokens=p_tokens,
                completion_tokens=c_tokens,
                total_tokens=t_tokens,
                duration_ms=duration_ms,
            )

            raw_content = response.message.content or ""
            raw_content = raw_content.strip()

            if not raw_content:
                logger.warning("Router returned empty content — falling back.")
                return ROUTER_FAILED

            decision = json.loads(raw_content)
            # Hard 3: validate and sanitise before returning
            decision = validate_decision(decision, unavailable_capabilities, self.capabilities)
            return self._enforce_capability_intent(
                decision, user_message, unavailable_capabilities
            )

        except json.JSONDecodeError as e:
            logger.error(f"Router returned invalid JSON: {e}")
            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_llm_usage(
                model=self.model,
                role="router",
                provider=self.provider.name,
                success=False,
                error_info=f"JSONDecodeError: {e}"
            )
            return ROUTER_FAILED

        except ProviderError as e:
            # Hard 4: Model unavailable, network error, timeout, etc.
            logger.error(f"Router failed with exception: {e}")
            from app.bookkeeping.service import bookkeeping_service
            bookkeeping_service.record_llm_usage(
                model=self.model,
                role="router",
                provider=self.provider.name,
                success=False,
                error_info=str(e)
            )
            return ROUTER_FAILED

    @staticmethod
    def _enforce_capability_intent(
        decision: dict,
        user_message: str,
        unavailable: dict[str, str] | None = None,
    ) -> dict:
        """Prevent an overconfident direct answer from bypassing an obvious MCP request.

        A capability the user switched off is never forced back in: the Router's
        direct answer is what tells the user it is off.
        """
        if decision.get("action") != "respond":
            return decision

        unavailable = unavailable or {}
        matched_caps = [
            capability
            for capability, pattern in _CAPABILITY_INTENT_PATTERNS.items()
            if pattern.search(user_message) and capability not in unavailable
        ]
        if matched_caps:
            return {
                **decision,
                "action": "delegate",
                "response": "",
                "task_type": f"{matched_caps[0]}_task" if len(matched_caps) == 1 else "multi_capability_task",
                "capabilities": matched_caps,
                "worker_instruction": user_message,
                "reason": (
                    f"The request matches {', '.join(matched_caps)} and must be handled with MCP tools."
                ),
            }

        return decision


# ---------------------------------------------------------------------------
# Worker (Easy 5)
# ---------------------------------------------------------------------------

class Worker:
    def __init__(
        self,
        model: str | None = None,
        tools: list[dict] = None,
        provider: str | None = None,
    ):
        config = get_model_config("worker")
        self.model = model or config.model
        self.provider = get_provider(provider or config.provider)
        # tools is the RESTRICTED set of provider-format tool defs passed by the Orchestrator
        self.tools = tools or []
        # Build a fast lookup set of allowed scoped tool names (Hard 1 enforcement helper)
        self.allowed_tool_names: set[str] = {
            t["function"]["name"] for t in self.tools
        }

    def build_system_prompt(self, router_instruction: str) -> str:
        """Build a focused system prompt scoped to the Router's instruction."""
        tool_list = "\n".join(f"  - {n}" for n in sorted(self.allowed_tool_names)) or "  (none)"
        prompt = f"""{canonical_jarvis_context()}

You are a Jarvis Worker agent. Your sole purpose is to complete the following specific instruction.

Specific Task:
"{router_instruction}"

Guidelines:
- You have access ONLY to the tools listed below. Do not attempt to call any tool not on this list.
- For a delegated task that requires information or actions available through these tools, call the relevant tool before answering.
- If the task cannot be completed with the available tools, say so clearly.
- If a discovered capability exists but execution fails, report that execution failure;
  do not describe it as a missing capability.
- Keep your final output concise and directly address the user's objective.
- Decide whether the task is simple enough to complete directly. Do not create a plan for a single-step task.
- For a genuinely multi-step task, form a concise working plan before acting. Keep only the necessary steps and use it to track what remains.
- When you create a multi-step plan, expose only its concise user-visible steps once, before acting, using exactly this format (omit it for single-step tasks):
    <jarvis_plan>
    1. First step
    2. Second step
    </jarvis_plan>
- Execute the plan incrementally with the available tools. After each tool result, assess what it establishes, mark the relevant step complete, and adapt the remaining steps when results are missing, contradictory, or unexpected.
- Treat tool results as evidence for subsequent steps. Do not claim a step or the overall task is complete unless the available results support it.
- Do not reveal private chain-of-thought. If useful, communicate only a brief user-facing summary of the current step or plan.

Your available tools:
{tool_list}
"""
        return prompt

    @staticmethod
    def extract_plan(content: str) -> tuple[str, list[str]]:
        """Extract the Worker's concise display plan without exposing the marker in chat."""
        match = re.search(r"<jarvis_plan>\s*(.*?)\s*</jarvis_plan>", content, re.DOTALL | re.IGNORECASE)
        if not match:
            return content, []

        steps = []
        for line in match.group(1).splitlines():
            step = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", line).strip()
            if step:
                steps.append(step)
        clean_content = (content[:match.start()] + content[match.end():]).strip()
        return clean_content, steps
