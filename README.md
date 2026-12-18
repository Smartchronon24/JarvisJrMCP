# Jarvis / Claudex Studio

A modular, multi-agent personal AI assistant and framework-neutral coding-agent runtime powered by **Model Context Protocol (MCP)**, featuring dynamic tool orchestration, a robust Tool Registry, and **Claudex Studio** — a split-screen dashboard for controlling external CLI coding agents (**Claude Code**, **OpenAI Codex**, and **GitHub Copilot CLI**).

---

## Overview

Jarvis combines a capability-based multi-agent system with a provider-neutral CLI orchestration engine:

1. **Track A (Tool Management Pipeline)**: Solves the large-catalog tool selection problem for ~120+ MCP tools. It uses a capability-based multi-agent architecture (Router → Orchestrator → Worker) backed by an immutable Tool Registry and snapshot system to avoid overwhelming LLM context windows.
2. **Track B (Neutral Runtime Engine & Claudex Studio)**: Provides a process-neutral execution stack to launch, observe, control, and terminate CLI coding agents (Claude Code, OpenAI Codex, GitHub Copilot) through a unified state machine, WebSocket transport bridge, and Xterm.js browser UI.

---

## Architecture

For how the system works, the known bugs and the next steps (start here if you are an agent), see
[docs/JARVISMCP_ARCHITECTURE.md](docs/JARVISMCP_ARCHITECTURE.md).

```mermaid
flowchart TB
  subgraph Frontend [Claudex Studio UI]
      UI[Browser Dashboard / Xterm.js Terminal]
  end

  subgraph TrackB [Track B — Neutral Runtime Engine]
      WS[B7 WebSocket Bridge ws://127.0.0.1:8765]
      RS[B8 Runtime Server & Framework Resolver]
      SM[B6 State Machine & Event Normalization]
      EX[B5 Async Process Executor]
      AD[B4 Framework Adapters]

      UI <-->|WebSocket JSON Protocol| WS
      WS <--> RS
      RS --> SM
      SM --> EX
      EX --> AD
  end

  subgraph Frameworks [CLI Frameworks]
      Claude[Claude Code CLI]
      Codex[OpenAI Codex CLI]
      Copilot[GitHub Copilot CLI]

      AD --> Claude
      AD --> Codex
      AD --> Copilot
  end

  subgraph TrackA [Track A — Tool Management Pipeline]
      API[HTTP Server http://127.0.0.1:8000]
      R[Router Agent]
      O[Orchestrator]
      TR[Tool Registry]
      TS[Tool Snapshot]
      W[Worker Agent]
      MCP[MCP Servers]

      UI <-->|HTTP / SSE| API
      API --> R
      R --> O
      O -->|Request Capabilities| TR
      TR -->|Enabled Tools| TS
      TS --> W
      W --> MCP
  end
```

---

## Track A — Tool Management & Multi-Agent Pipeline

Track A establishes a provider-agnostic tool pipeline capable of scaling to hundreds of MCP tools with high recall and precision:

```text
User Request → Router → Discovery → Selection → Tool Snapshot → Worker → Execution Gateway → MCP Tools
```

* **Router Agent**: Analyzes requests, answers simple queries directly, or delegates complex tasks requiring tools or web research.
* **Tool Registry (`jarvismcp/catalog/registry.py`)**: Centralized source of truth tracking MCP tool metadata, server origins, capability buckets, and availability states.
* **Discovery & Selection Engine (`jarvismcp/retrieval/discovery.py`, `jarvismcp/retrieval/selector.py`)**: Performs semantic and keyword-based tool retrieval to filter candidates deterministically before model invocation.
* **Immutable Tool Snapshots (`jarvismcp/catalog/models.py`)**: Guarantees workers operate strictly on an isolated, minimal subset of eligible tools for the given task.
* **Tool Search Evaluation Suite (`jarvismcp/retrieval/evaluation.py`)**: Built-in benchmark suite measuring discovery recall, selection precision, and overexposure rates across standard multi-step and ambiguous test cases.

### Supported MCP Capabilities

| Capability | MCP Servers | Description |
| --- | --- | --- |
| `web_research` | Exa, Tavily, Firecrawl | Web search, content extraction, and page scraping. |
| `browser_automation` | Playwright | Headless/visual browser automation. |
| `messaging` | WhatsApp | Read, search, and send WhatsApp messages. |
| `filesystem` | Filesystem | Local file reads, writes, directory listings, and edits. |
| `memory` | Memory | Long-term knowledge graph node creation and querying. |
| `terminal` | Terminal | Command-line execution in a `cmd` shell that starts in the workspace folder. |

The filesystem and terminal servers work in the **workspace folder**, which you choose in the UI. See [Workspace folder](#workspace-folder).

Switching a server off under **Settings > Capabilities** hides its tools from the model and from the Router, so Jarvis says the capability is off instead of trying to use it.

---

## Track B — Neutral Runtime Engine & Claudex Studio

Track B provides a provider-neutral, event-driven runtime stack that abstracts external coding-agent CLIs into a unified control plane.

### Core Components (`app/runtime/`)

* **B4 Neutral Runtime Contract (`contract.py`, `adapters/`)**: Abstract boundaries (`RuntimeConfig`, `FrameworkAdapter`) isolating framework-specific CLI flags, parameters, and environment overrides.
  * **Claude Adapter**: Maps non-interactive execution (`-p` / `--print`), model flags, and Anthropic API keys.
  * **Codex Adapter**: Manages `exec` subcommands, `--oss --local-provider ollama` local model routes, and TOML `-c` overrides.
  * **Copilot Adapter**: Maps non-interactive prompt flags (`-p` / `--prompt`), `--allow-all-tools`, and `COPILOT_GITHUB_TOKEN` propagation.
* **B5 Process Executor (`executor.py`)**: Asynchronous process management wrapper around `asyncio.subprocess` controlling stdin/stdout/stderr streaming, cancellation, and termination signals.
* **B6 Event Normalization & State Machine (`runtime.py`)**: Deterministic state machine managing execution states:
  $$\text{IDLE} \rightarrow \text{STARTING} \rightarrow \text{RUNNING} \rightarrow \{\text{WAITING\_FOR\_INPUT}, \text{WAITING\_FOR\_APPROVAL}\} \rightarrow \text{COMPLETED} \mid \text{FAILED} \mid \text{CANCELLED}$$
  Normalizes raw process signals into structured `RuntimeSessionEvent` JSON objects.
* **B7 WebSocket Bridge (`websocket.py`)**: Asynchronous, multi-client transport bridge (`ws://127.0.0.1:8765`) supporting session subscription, text input forwarding, user approval handling, and cancellation via stable `run_id` routing.
* **B8 Runtime Server (`server.py`)**: Local session manager, framework resolver, and terminal-state monitor ensuring clean process shutdown and event grace periods.
* **B10–B12 Claudex Studio UI (`claudex-studio/`)**: Split-screen web dashboard:
  * **Left Panel (40%)**: Framework identity, session status badge, model/provider info, execution timing metrics, line counts, and prompt input controls.
  * **Right Panel (60%)**: Interactive **Xterm.js** terminal emulator providing real-time ANSI stream rendering and keyboard input forwarding.

---

## Repository Structure

```text
JarvisMCP/
├── app/
│   ├── agents/            # Router, Orchestrator, Planner, & Worker agents
│   ├── bookkeeping/       # Usage tracking & token consumption monitoring
│   ├── llm/               # LLM provider adapters (OpenAI, OpenRouter, Ollama, Gemini, Anthropic)
│   ├── mcp/               # MCP client handlers
│   ├── runtime/           # Track B Neutral Runtime Engine
│   │   ├── adapters/      # Framework Adapters (Claude, Codex, Copilot)
│   │   ├── contract.py    # RuntimeConfig & FrameworkAdapter contract
│   │   ├── events.py      # Raw & normalized event models
│   │   ├── executor.py    # B5 Async Process Executor
│   │   ├── runtime.py     # B6 State Machine & Session Orchestrator
│   │   ├── server.py      # B8 Local Runtime Server
│   │   └── websocket.py   # B7 WebSocket Runtime Bridge
│   ├── tools/             # How Jarvis uses jarvismcp: its registry, selector model, bookkeeping
│   ├── server.py          # HTTP / SSE server entrypoint
│   ├── whatsapp_bridge.py # Starts, watches and stops the WhatsApp bridge
│   └── workspace.py       # Workspace folder and outside-path checks
├── jarvismcp/             # Standalone package: hub, registry, retrieval, policy, MCP server
├── claudex-studio/        # Claudex Studio browser frontend (HTML/CSS/JS + Xterm.js)
├── frontend/              # Jarvis web UI (HTML/CSS/JS)
├── Implementation_Reports/# Comprehensive design & validation reports (Track A & Track B)
├── main.py                # Combined application entrypoint
└── requirements.txt       # Python dependencies
```

---

## Quick Start

### 1. Prerequisites

* **Python 3.12+** (Python 3.14 supported)
* **Node.js** (required: the filesystem, memory, browser, terminal and web search MCP servers run through `npx`)
* **Go 1.26+** (only to rebuild the WhatsApp bridge; see [WhatsApp bridge](#whatsapp-bridge))
* **Ollama** with `nomic-embed-text` (for semantic tool search; without it, search falls back to keywords)
* **uv** (recommended Python package installer)

### 2. Environment Setup

Copy `.env.example` to `.env` and supply your API keys or local endpoint paths:

```env
# LLM Providers
OPENAI_API_KEY=your_openai_api_key

# MCP Servers Configuration
WHATSAPP_MCP_TRANSPORT=stdio
```

### 3. Running Jarvis & Claudex Studio

Launch the combined application server:

```bash
python main.py
```

This single command starts:
1. **HTTP Web Application**: `http://127.0.0.1:8000` (serves the Jarvis UI; Claudex Studio remains at `/claudex-studio/`).
2. **Runtime WebSocket Server**: `ws://127.0.0.1:8765`.
3. **WhatsApp bridge** (`whatsapp-client.exe`), stopped again when Jarvis exits.

Open `http://127.0.0.1:8000` in your web browser to access the Jarvis UI, or open `http://127.0.0.1:8000/claudex-studio/` to access **Claudex Studio**.

---

## Testing & Validation

### Run Runtime Engine Tests

```bash
python -m pytest app/runtime -q
```

### Run Full Application Test Suite

```bash
python -m pytest app/ jarvismcp/ -q
```

### Run Claudex Studio Frontend Tests

```bash
node --test claudex-studio/*.test.js
```

---

## License

MIT License

## Choosing the LLM provider

Jarvis uses OpenAI's `gpt-6-luna` by default. Switch every role with one command, run from
the project root. The previous settings are kept in `data/llm_config.backup.json`.

```
python -m scripts.set_llm openai gpt-6-luna
python -m scripts.set_llm openrouter openai/gpt-6-luna
python -m scripts.set_llm --show
```

You can also do this on the Settings page, which covers all five roles and API keys and
applies from the next request without a restart. Saved settings override the defaults, so a
role set to another provider stays there until you change it.

Add `--role worker` to change one role. Roles are `default`, `router`, `planner`, `worker`
and `selector`. To add another OpenAI-compatible service, subclass
`OpenAICompatibleProvider` in `app/llm/openai.py` and add it to `_PROVIDERS` in
`app/llm/config.py`.

## Checking it in the UI

- **Header:** shows the worker model and whether tool search is `hybrid` or `keyword`. A warning
  appears there for a missing API key, an unreachable provider or Ollama being down.
- **Tools page:** shows which MCP servers really connected. Hover over a failed server's badge
  for the reason.
- **Chat:** each reply shows a small "Used N tools" card. Expand it to see each call's
  arguments, result or error.
- **Activity page:** lists every tool call with its arguments and result.
- **Usage page:** includes the planner, router, selector and worker calls, and a **Tool calls**
  log of every call the model asked for: run, failed, denied by you, or blocked. It is kept in
  `data/bookkeeping/usage.db`.

MCP servers switched off in Settings stay off after a restart (`data/mcp_policy.json`).

Third-party MCP servers receive only their own API key. The server accepts browser requests
from local pages only, so other websites can't drive Jarvis.

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_MAX_HISTORY_MESSAGES` | `60` | Most recent messages sent to the model |
| `JARVIS_MAX_OLD_TOOL_RESULT_CHARS` | `4000` | Size limit for tool results from earlier turns |
| `JARVIS_MAX_TOOL_RESULT_CHARS` | `20000` | Size limit for tool results in the current turn |

## Tool call approval

Jarvis asks before it runs any MCP tool, the way Claude Code and GitHub Copilot do. When the
agent wants to call a tool, the chat pauses and a card above the message box shows the server,
the tool and its arguments, with **Deny** and **Approve** buttons. Esc also denies.

- **Deny:** the tool does not run, and the model is told you declined it.
- **Stop:** pressing Stop while a card is waiting cancels that call and any queued after it.
- **No answer:** after 5 minutes the call counts as denied.
- **Another page:** if you are on Settings or Activity, the Home menu item shows an
  *Approve* badge and the tab title starts with *(Approval needed)*.

The **Tool calls** switch in the chat header picks the mode. **Manual** asks for every call;
**Auto** runs them without asking. A change applies from the next tool call, even within a
running request. Jarvis always starts in Manual after a restart, so Auto is never left on by
accident. The Activity page and the tool card in the chat show whether each call was approved by
you or ran in Auto mode. Calls that reach outside the workspace folder ask even in Auto mode.

Waiting for an answer uses no model credits: the model's reply has already arrived, and the
next model call is made only after you answer.

The terminal chat and the gateway used by external coding agents run tools without this card.

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_TOOL_APPROVAL_MODE` | `manual` | Mode Jarvis starts in: `manual` or `auto` |
| `JARVIS_TOOL_APPROVAL_TIMEOUT` | `300` | Seconds before an unanswered card counts as denied |

## Workspace folder

The workspace is the one folder Jarvis's tools may use freely. The filesystem server can read
and write there, and the terminal starts there. It defaults to `data/FilesystemMCP`.

**Changing it:** click the folder button in the chat header (it shows the folder's name), or
use the Workspace card in Settings. **Browse…** opens the Windows folder picker. You can also
paste a path (quotes are fine) or pick a recent folder. The change applies at once, without a
restart, and is saved in `data/workspace.json`. It can't be changed while a request is running.

**Outside the workspace:** any tool call that reaches outside asks for your approval, even in
Auto mode. The card lists the outside paths. Approving lets that one call through and nothing
else.

- **Filesystem:** the server itself only allows the workspace (through MCP roots), so it
  refuses other paths on its own. For an approved call, Jarvis opens that folder for the one
  call and closes it again straight after. Relative paths mean "in the workspace".
- **Terminal:** commands that name another place ask first: a full path outside, `..`,
  another drive, a network path, or folders like `%USERPROFILE%`. When you switch folders,
  Jarvis runs `cd` in the terminal. If a program is still running there, the terminal stays
  where it is and the UI says so.
- **Other servers:** absolute file paths, such as a WhatsApp attachment, are checked the same way.

**Jarvis's own files** (`data/`, `.env` and the WhatsApp login in
`whatsapp-mcp/whatsapp-bridge/store/`) always ask, even if the workspace contains them, for
example when the workspace is the Jarvis project folder. These folders can't be chosen as the
workspace themselves.

> **The terminal is not a sandbox.** Jarvis checks the command text, so a program such as
> `python script.py` can still read other folders by itself. Switch the terminal off in
> Settings if you want file access limited to the filesystem tools.

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_WORKSPACE_FILE` | `data/workspace.json` | Where the chosen folder and recent folders are saved |

## WhatsApp bridge

`python main.py` starts the WhatsApp bridge (`whatsapp-mcp/whatsapp-bridge/whatsapp-client.exe`)
and stops it on exit; if a bridge is already running on port 8080, Jarvis uses that one. The
bridge's messages appear in the console with an explanation of known problems, and the Tools
page shows its state.

- **First run, or after being logged out:** scan the QR code printed in the console with
  WhatsApp > Linked devices.
- **"Client outdated (405)":** WhatsApp no longer accepts this build. Rebuild it with Go:

```
cd whatsapp-mcp/whatsapp-bridge
go get go.mau.fi/whatsmeow@latest
go mod tidy
set CGO_ENABLED=0
go build -o whatsapp-client.exe .
```

The bridge's databases use WAL mode with a busy timeout, so reads by the WhatsApp MCP server
do not fail with `SQLITE_BUSY`.

## JarvisMCP in another harness

`python main.py --dashboard` serves the JarvisMCP dashboard on http://127.0.0.1:8010
(`--port` changes it): add servers, set tool permissions, connect a harness and see what was
called. Its switches are kept in `data/mcp_policy_harness.json`, apart from the chat's.

`jarvismcp/` is a standalone package. It gives Claude Code, Copilot, OpenCode or any MCP
client three tools (`list_tools`, `find_tools`, `call_tool`) in front of every server of
this Jarvis, with the same bookkeeping and its own switches. It also installs and runs on its
own (`jarvismcp dashboard`), with Obsidian and WhatsApp built in. Setup and limits are in
[jarvismcp/README.md](jarvismcp/README.md).

## Hybrid tool retrieval

Each capability the router picks gets its own search, so a request spanning several (search
the web, then send on WhatsApp) keeps tools from all of them. Each search combines the top 5
semantic matches from a Qdrant index with the top 5 deterministic matches, and the selector
model narrows the result to what the worker gets. Embeddings run locally through Ollama, so
pull the model once:

```
ollama pull nomic-embed-text
```

If Ollama or the model is unavailable, Jarvis logs a warning, uses deterministic search,
and retries automatically.

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_EMBEDDING_MODEL` | `nomic-embed-text:latest` | Embedding model |
| `JARVIS_EMBEDDING_TIMEOUT` | `30` | Seconds allowed for one embedding call |
| `JARVIS_EMBEDDING_RETRY_SECONDS` | `60` | Wait after a failure before trying again |
| `JARVIS_QDRANT_PATH` | in memory | Folder for a persistent local index |
| `JARVIS_QDRANT_URL` | unset | Use a Qdrant server instead |
| `JARVIS_SEMANTIC_SCORE_THRESHOLD` | `0.25` | Minimum semantic similarity |

## Adding MCP servers while Jarvis runs

On the **Tools** page:

- **+ Add MCP** has one box. Paste any of these:
  - JSON from a README or an app's settings, with a `url` or a `command`
  - a web address such as `https://127.0.0.1:27124/mcp/`
  - a command such as `npx -y some-mcp-server`, or a `claude mcp add ...` line

  It asks only for what the text left blank, usually the API key. Windows asks you to
  confirm, then the server is connected, indexed and given to the Router. No restart.
- **Sync tools** re-reads every server's tools and `data/mcp_servers.json`, and indexes
  only what changed. New or hand-edited entries ask for confirmation first.
- **Restart** (on a card) is for a server whose own code changed.
- **Remove** (on a card) is for servers you added. Built-ins can be switched off in Settings.

An added server receives only the settings you give it, none of Jarvis's keys. It is
hidden from coding agents unless you share it. Through the gateway, coding agents can
only use read-only tools (`app/gateway_policy.py`). Sending, writing and deleting need
the Jarvis chat, which can ask you first.

Servers with a `url` (streamable HTTP, or the older SSE) need no npx or uvx. A self-signed
certificate is accepted only for apps on this computer. Browser sign-in (OAuth) isn't built
in: for such a service, paste `npx -y mcp-remote <its address>`.

**Obsidian:** keep Obsidian open, go to Settings, Local REST API with MCP, copy the sample
JSON (the key is already in it) and paste it into Add MCP.

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_MCP_SERVERS_FILE` | `data/mcp_servers.json` | Servers you added |
| `JARVIS_MCP_CONNECT_TIMEOUT` | `90` | Seconds allowed to start one server |
