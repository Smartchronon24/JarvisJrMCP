# JarvisMCP: how the system works

For the next agent (or person) working on this repository. It describes the **working tree** of
the `jarvismcp-package` branch on 2026-12-16, which is ahead of the last commit.

- What changed, when and how it was tested: `Implementation_Reports/CHANGELOG.md`. Git ignores
  that folder, so search tools skip it and a fresh clone doesn't have it. Open it by path.
- Package usage: [jarvismcp/README.md](../jarvismcp/README.md).
  Hub contract: [jarvismcp/hub/README.md](../jarvismcp/hub/README.md).

Contents

1. [Start here](#1-start-here)
2. [The big picture](#2-the-big-picture)
3. [Code map](#3-code-map)
4. [Flows](#4-flows)
5. [How processes cooperate](#5-how-processes-cooperate)
6. [Retrieval](#6-retrieval)
7. [State and configuration](#7-state-and-configuration)
8. [Safety model](#8-safety-model)
9. [Known bugs and risks](#9-known-bugs-and-risks)
10. [Open decisions and next work](#10-open-decisions-and-next-work)
11. [Where to change what](#11-where-to-change-what)
12. [Testing](#12-testing)
13. [Pitfalls](#13-pitfalls)

## 1. Start here

### What the project is for

A personal assistant (messages, rides, finance later) with three aims: switch models easily,
add and remove tools easily, and be reachable from anywhere. **The current focus is tools.**
JarvisMCP is the part meant to outlive the rest: one MCP server that stands in front of any
number of MCP servers, so any harness gets hundreds of tools without tool dilution.

### The owner's standing requirements

| Requirement | What it means in practice |
|---|---|
| Planner, Router, Worker and tool selector use `gpt-6-luna` because it is cheap. Don't change that | Leave model defaults and `data/llm_config.json` alone |
| JarvisMCP is a separate, modular component | `jarvismcp/` never imports `app/` or `config/`. A test enforces it |
| No hand-written logic that works out what a prompt means | Don't fix retrieval by adding intent rules |
| Keep the dashboard and bookkeeping | Don't delete them while separating the package |
| The harness dashboard needs no chat | `python main.py --dashboard` has none |
| Adding, removing and updating tools is easy, from a UI, without restarts | Any change here has to keep working in sessions that are already open |

Committing, pushing, paid API calls and changes to the owner's harness configuration have each
been approved case by case. Ask before doing them.

### State at handoff

| Item | State |
|---|---|
| Default branch | `Book_Keeping` |
| Working branch | `jarvismcp-package`, based on `auto-indexer` (`495a321`) and pushed on 2026-12-18 |
| `c72831f` | Package extraction |
| `15cedae` | Five harness fixes |
| Dashboard mode | `3e3e622`. Replaced by the package's own dashboard |
| Package dashboard, permissions, built-in Obsidian and WhatsApp (0.2.1) | Committed with these docs. Not merged into `Book_Keeping` |
| Remote | Public GitHub repository. Nothing private may be committed |
| The owner's machine | Harness setup at handoff is in the top changelog entry, which stays local. This file is public |
| Processes already running | A Jarvis app or harness session started before these changes keeps the old Python code until it restarts |

Check `git status` and `git log` before trusting this table.

### Run it

In the repository folder, on Windows, using `JarvisVenv`:

| Command | What starts | Ports |
|---|---|---|
| `python main.py` | Full Jarvis: chat, agent, Studio, bridge | 8000, 8765, 8080 |
| `python main.py --dashboard [--port N]` | The JarvisMCP dashboard over this repo's servers | 8010 by default, and 8080 for the bridge |
| `python scripts/jarvismcp_server.py [--writes ask]` | JarvisMCP with this repo's servers. A harness runs this | stdio |
| `python -m jarvismcp serve` | The standalone package with its own config | stdio |
| `python -m jarvismcp dashboard` | The dashboard over that config | 8010 |

Ollama on 11434 with `nomic-embed-text` gives semantic search. Without it search is keyword-only.

## 2. The big picture

Three programs use one package. They are separate processes and cooperate only through files.

```mermaid
flowchart TB
  H["Harness: Copilot, Claude Code, OpenCode"] -->|stdio, 3 tools| L["scripts/jarvismcp_server.py"]
  B1[Browser] -->|:8010| D["Dashboard: jarvismcp/dashboard"]
  B2[Browser] -->|:8000| A["Full Jarvis: app/server.py + JarvisAgent"]

  L --> P
  D --> P
  A --> P
  subgraph P[jarvismcp package]
    HUB[hub: server lifecycle]
    CAT[catalog: registry]
    RET[retrieval: hybrid search]
    ACC[access: policy and execution]
  end
  HUB --> S[MCP servers]

  L <--> F[("data/: servers, switches, usage.db")]
  D <--> F
  A <--> F
```

| | Harness session | Dashboard mode | Full Jarvis |
|---|---|---|---|
| Who picks the tool | The harness's model | Nobody, it only manages | Planner, Router, Selector, Worker |
| LLM calls or keys needed by Jarvis | None | None | Yes |
| MCP server processes | Its own set, only those switched on | Each runs just long enough to list tools | Its own set, including switched-off ones |
| Vector index | Its own, in memory | None | Its own, in memory by default |
| Intent rules in search | Off | Not applicable | On |
| Switch file | `data/mcp_policy_harness.json` | The same | `data/mcp_policy.json` |
| Writes | Refused, or a Windows prompt per call with `--writes ask` | Not applicable | Approval card, or Auto |

A fourth, older path exists for Claudex Studio. See [flow F](#f-claudex-studio-the-older-path).

Five layers, where 1 to 3 are the product:

1. **Tool supply:** `jarvismcp/hub`
2. **Tool knowledge:** `jarvismcp/catalog`, `jarvismcp/retrieval`
3. **Tool access:** `jarvismcp/access`, `jarvismcp/serve`
4. **Brains, replaceable:** an external harness, or `app/agents`
5. **Interfaces:** `frontend/`, `claudex-studio/`, the CLI

## 3. Code map

### The package, `jarvismcp/`

| File | Responsibility |
|---|---|
| [hub/hub.py](../jarvismcp/hub/hub.py) | `McpHub`: start, sync, add, remove, restart, `apply_switches`. One operation at a time |
| [hub/store.py](../jarvismcp/hub/store.py) | Servers file, approvals, reserved names, restart marks |
| [hub/spec.py](../jarvismcp/hub/spec.py) | Validation, fingerprint, confirmation text |
| [hub/connection.py](../jarvismcp/hub/connection.py) | One process or HTTP connection, owned by one task |
| [hub/paste.py](../jarvismcp/hub/paste.py) | Understands pasted JSON, addresses and commands. `describe_entry` and `load_settings` are also used to read other apps' settings |
| [gallery.py](../jarvismcp/gallery.py) | The list of well-known servers the dashboard adds from a form. One dictionary per entry; `entry_config` builds the settings |
| [dashboard/importing.py](../jarvismcp/dashboard/importing.py) | Finds servers already set up in Claude Code, Copilot CLI, OpenCode and VS Code. Read only |
| [hub/remote.py](../jarvismcp/hub/remote.py) | Streamable HTTP and SSE |
| [hub/launch.py](../jarvismcp/hub/launch.py) | Environment and folder of an added process server |
| [hub/files.py](../jarvismcp/hub/files.py) | Atomic JSON writes, reads that tolerate Windows locking and BOMs |
| [catalog/models.py](../jarvismcp/catalog/models.py) | `ToolMetadata`, `ToolSnapshot`, `SERVER_CAPABILITY_MAP` |
| [catalog/registry.py](../jarvismcp/catalog/registry.py) | The catalog. `replace_server` embeds only what changed |
| [retrieval/semantic.py](../jarvismcp/retrieval/semantic.py) | Semantic profiles, Ollama embedder, Qdrant index |
| [retrieval/cache.py](../jarvismcp/retrieval/cache.py) | Keeps profile embeddings on disk between harness sessions |
| [retrieval/discovery.py](../jarvismcp/retrieval/discovery.py) | Deterministic scoring, hybrid merge, `intent_rules` flag |
| [retrieval/selector.py](../jarvismcp/retrieval/selector.py) | LLM and deterministic selectors. Not used by harness sessions |
| [access/policy.py](../jarvismcp/access/policy.py) | Decides whether a tool only reads |
| [access/switches.py](../jarvismcp/access/switches.py) | The on/off file |
| [access/permissions.py](../jarvismcp/access/permissions.py) | Allow, Ask or Block per tool. Dashboard and harness sessions, not the chat |
| [access/execution.py](../jarvismcp/access/execution.py) | The one place tools are called |
| [access/gateway.py](../jarvismcp/access/gateway.py) | Search and execute behind a policy |
| [access/transport.py](../jarvismcp/access/transport.py) | Token sessions for the Studio gateway |
| [serve/runtime.py](../jarvismcp/serve/runtime.py) | One harness session: wiring, file watching, approval, audit |
| [serve/server.py](../jarvismcp/serve/server.py) | The three MCP tools |
| [native_confirm.py](../jarvismcp/native_confirm.py) | Windows confirmation window. Other systems answer No |
| [cli.py](../jarvismcp/cli.py) | `serve`, `dashboard`, `add`, `sync`, `remove`, `list` |
| [calllog.py](../jarvismcp/calllog.py) | Call log of the standalone setup |
| [presets.py](../jarvismcp/presets.py) | Built-in Obsidian and WhatsApp, and the packaged bridge (start, stop, status) |
| [vendor/whatsapp/](../jarvismcp/vendor/whatsapp/NOTICE.txt) | Copy of the WhatsApp MCP server. The bridge exe in `bin/` is built, not in git |
| [dashboard/app.py](../jarvismcp/dashboard/app.py) | The dashboard's API and a hub that keeps nothing running. A `Profile` says what it manages |
| [dashboard/connect.py](../jarvismcp/dashboard/connect.py) | Writes the `jarvismcp` entry into harness settings |
| [dashboard/admin.py](../jarvismcp/dashboard/admin.py) | `/api/mcp` jobs, also used by the full app |
| [dashboard/local.py](../jarvismcp/dashboard/local.py) | Host and Origin checks, also used by the full app |
| [dashboard/static/](../jarvismcp/dashboard/static/app.js) | The page. Plain JavaScript, no build step |

### Where this repo plugs into it

| File | Responsibility |
|---|---|
| [scripts/jarvismcp_server.py](../scripts/jarvismcp_server.py) | Launcher for harnesses. Adds built-ins, policy and bookkeeping |
| [app/harness_profile.py](../app/harness_profile.py) | Files and built-ins that the launcher and dashboard share |
| [scripts/build_jarvismcp.py](../scripts/build_jarvismcp.py) | Builds the bridge (needs Go) and the wheel to give to others |
| [app/dashboard.py](../app/dashboard.py) | The dashboard's `Profile` for this repo: built-ins, bookkeeping, quotas, the WhatsApp bridge |
| [app/mcp_adapter.py](../app/mcp_adapter.py) | What publishing a server means inside full Jarvis |
| [app/tools/](../app/tools/__init__.py) | Creates full Jarvis's registry and selector |
| [app/gateway_policy.py](../app/gateway_policy.py) | The read-only tool list for the eight built-ins |
| [config/settings.py](../config/settings.py) | Built-in server definitions, prompts, `.env` loading |

### The Jarvis app

| File | Responsibility |
|---|---|
| [main.py](../main.py) | Entry point for both modes |
| [app/server.py](../app/server.py) | Full app's HTTP and SSE API |
| [app/usage_api.py](../app/usage_api.py) | The full app's usage API |
| [app/agents/ollama_agent.py](../app/agents/ollama_agent.py) | `JarvisAgent`. Works with every provider despite the file name |
| [app/agents/multi_agent.py](../app/agents/multi_agent.py) | Router, capabilities, intent guard, Worker |
| [app/agents/planner.py](../app/agents/planner.py) | Advisory plan |
| [app/llm/](../app/llm) | Providers and the model of each role |
| [app/bookkeeping/](../app/bookkeeping) | Usage, quotas and tool-call log |
| [app/workspace.py](../app/workspace.py) | Workspace folder and outside-path checks |
| [app/whatsapp_bridge.py](../app/whatsapp_bridge.py) | Starts, watches and stops the Go bridge |
| [app/runtime/](../app/runtime) | Claudex Studio's engine for CLI agents |
| [frontend/src/](../frontend/src) | The chat UI, one JS file per screen. The dashboard has its own page |

### Built-in servers

`memory`, `filesystem`, `playwright`, `exa`, `tavily`, `firecrawl` and `terminal` run through
`npx.cmd`. `whatsapp` is a Python server in `whatsapp-mcp/` with its own venv, and needs the Go
bridge on port 8080.

## 4. Flows

### A. A harness session starts

```
harness starts scripts/jarvismcp_server.py
 ├─ declares the reserved names beside the servers file
 ├─ answers the MCP handshake at once, with the server names known then
 └─ in the background: hub.start()
      for each built-in and each confirmed, shared, added server:
        switched off → not started
        otherwise    → start → tools/list → profile → embed → Qdrant (memory)
```

A tool request waits up to 50 seconds for startup, then says some servers are still starting.

### B. A harness uses a tool

```
the harness's model
 ├─ list_tools(server?)    exact inventory or status, no search
 ├─ find_tools(query)      semantic top 5 + keyword top 5 → merged, with schemas
 └─ call_tool(name, args)  switched on? shared? → read-only, or approval
                           → schema check → MCP session → result (50,000 chars at most)
                           → usage.db as agent "external_harness"
```

Nothing shortlists tools ahead of the model. It searches for itself and can search again.

### C. A tool server is added, changed or removed

```mermaid
sequenceDiagram
  participant U as Dashboard or CLI
  participant W as Windows prompt
  participant F as Files in data/
  participant S as Each open harness session
  U->>W: confirm a new or edited definition
  W-->>U: Yes
  U->>U: start it once and list its tools
  U->>F: save only if that worked
  S->>F: poll every 2 seconds
  S->>S: start it, profile, embed what changed, swap, stop the old one
```

| Change | How it reaches open sessions |
|---|---|
| Add or remove in the dashboard or CLI | Automatically |
| Switch on or off | Automatically. Off is refused on the next request |
| The server announces `tools/list_changed` | Automatically |
| The server's code changed | Sync: restarts every added server that tested OK. A built-in needs Restart by name |
| The config was edited by hand | Sync, which asks for confirmation |
| The JarvisMCP code changed | Restart the harness |

From a terminal, point the CLI at this repo's file, because its default is `~/.jarvismcp`:

```powershell
python -m jarvismcp add --config data\mcp_servers.json
python -m jarvismcp sync --config data\mcp_servers.json
```

### D. The dashboard

1. Checks the port, then serves the page at once.
2. In the background, starts each switched-on server once to read its tools, then stops it.
   "Ready" means that check passed. It doesn't describe any harness session.
3. Writes switches, permissions and servers to the files, and notices servers added by the CLI.
   Every server added here is shared with harnesses.
4. Shows tool calls from the profile's log: `usage.db` here, `<name>.calls.db` standalone.
5. Connect writes one `jarvismcp` entry into a harness's settings, after a Windows prompt and a backup.
6. Here, starts the WhatsApp bridge if WhatsApp is on and none is running, and stops only that one.

The standalone dashboard also offers Obsidian and WhatsApp as cards that add ordinary servers.
Its WhatsApp bridge is separate from this repo's: port 8790, store in `whatsapp/` beside the
servers file, webhooks off, silent by default, and it keeps running until Stop bridge or a restart.

It has no chat, agent, LLM settings, key endpoints or Studio gateway. Anything that gives a
harness more (a new server, a looser permission, a connection) is confirmed outside the
browser, because a browser tool could click the page.

### E. Full Jarvis chat

```
POST /api/chat/stream                      one request at a time
 1. Planner      advisory                               LLM
 2. Router       answer, or delegate with capabilities  LLM
                 a regex guard can force delegation
 3. Retrieve     one hybrid search per capability       local, intent rules on
 4. Select       at most 15 tools                       LLM, deterministic fallback
 5. Snapshot     the allowed set is frozen
 6. Worker loop  each call: workspace check → approval → execution → bookkeeping
 7. Answer, streamed
```

Routing comes before retrieval, so a server the Router can't route to is invisible here. That is
why the app's Sync also updates Router capabilities. Harness sessions don't have this problem.

### F. Claudex Studio, the older path

```
Studio → runtime :8765 → CLI adapter → app/tools/mcp_compat_stdio.py
       → POST :8000/api/jarvis/gateway (token) → the full app's registry
```

It needs the full app running, is read-only, and still has `external_action`, which picks a
tool from free text. Plugging into a harness doesn't use this path.

## 5. How processes cooperate

There is no RPC between the dashboard and harness sessions. These files are the contract.

| File in `data/` | Written by | Read by | Meaning |
|---|---|---|---|
| `mcp_servers.json` | Add, Remove, or by hand | All | `{"mcpServers": {...}}`, with keys in clear text. `coding_agents: true` means shared |
| `mcp_servers.approved.json` | On confirmation | All | Fingerprint per server. A changed definition doesn't start |
| `mcp_servers.reserved.json` | Launcher, dashboard, full app | CLI and stores | Built-in names that can't be added |
| `mcp_servers.restart.json` | Sync, Restart | Harness sessions | A mark per server. A new mark means restart it |
| `mcp_policy_harness.json` | Dashboard, or by hand | Sessions, dashboard | `{"disabled": ["name"]}` |
| `mcp_servers.permissions.json` | Dashboard, or by hand. Remove drops Allow entries | Sessions, dashboard | `{"tools": {"server__tool": "allow"}}`, or `ask`, `block`. Loosening on the dashboard needs the Windows prompt |
| `mcp_servers.calls.db` | Standalone sessions | Standalone dashboard | The call log. This repo uses `bookkeeping/usage.db` instead |
| `mcp_servers.embeddings.db` | Harness sessions | Harness sessions | Cache of profile vectors. Safe to delete |
| `mcp_policy.json` | Full app's Settings | Full app | The same format, for the chat only |

Switch file rules:

- **No file:** everything is on.
- **Damaged, never read successfully:** everything is off.
- **Damaged later:** the last known switches apply.

Write these only through `hub/files.py`, `ConfigStore` or `Switches`. A plain write can be read
half-finished, and Windows refuses a replace while another process reads the file.

## 6. Retrieval

**Indexing**

1. `build_semantic_profile` turns name, server, description and parameters into text, plus roles
   inferred by rules. No LLM, no cost, the same code for built-in and added servers. Roles fit
   built-ins much better: 93 of 109 built-in tools got a specific one, against 6 of 59 added.
2. `nomic-embed-text` embeds it through local Ollama: 768 dimensions, batches of 64.
3. Qdrant runs inside the Python process. There is no Qdrant server to start. Harness sessions
   always use memory. Full Jarvis can use `JARVIS_QDRANT_PATH` or `JARVIS_QDRANT_URL`.

**Searching**

1. Keep servers that are enabled, available and, for harnesses, shared.
2. Semantic top 5 (score at least 0.25) and deterministic top 5.
3. Merge by reciprocal rank fusion (k=10).

`Runtime` uses `HybridToolDiscovery(intent_rules=False)`. Full Jarvis keeps the rules because
it searches with the user's raw words.

**Measured on the development machine**

| Measure | Result |
|---|---|
| Agent-written searches, 168 tools | 27/30, with or without intent rules |
| Casually worded searches, 168 tools | 9/16 with rules, 8/16 without |
| Repo benchmark, chat path with rules | 42/45 |
| Repo benchmark with rules removed | 35/45, which is why the chat keeps them |
| Keyword-only (Ollama down), agent-written | 23/30 with rules, 21/30 without |
| Indexing 168 tools | 2.9 s on GPU, 57 s on CPU |
| One query embedding | 17 ms on GPU, 33 ms on CPU |
| Keyword half at 168, 1,000 and 5,000 tools | 23, 182 and 994 ms. It becomes the bottleneck before Qdrant does |

The 168-tool cases were a temporary harness and are not in the repo. The 45-case benchmark is
`benchmarks/retrieval/bench.py`. Don't add `--llm` without approval: it calls a paid model.

When Ollama is down search is keyword-only, and missing vectors are retried after 60 seconds
or on Sync.

## 7. State and configuration

| State | Where | Survives restart |
|---|---|---|
| Tool calls, provider usage, quotas, LLM usage | SQLite, `data/bookkeeping/usage.db` | Yes, it is not in memory |
| Chat | SQLite, `data/jarvis_state.db` | Yes |
| Models per role | `data/llm_config.json` | Yes |
| API keys | `.env`, `data/credentials.json` | Yes |
| Workspace | `data/workspace.json` | Yes |
| Servers and switches | The files in section 5 | Yes |
| Registry, sessions, vectors | Memory of each process | Rebuilt at startup |

`usage.db` has four tables: `llm_usage`, `provider_usage`, `provider_quotas` and `tool_calls`.
Argument values that look like credentials are redacted. The first 1,000 characters of each
result are stored in clear text, so the file can contain private messages.

The standalone CLI records nothing. Only the repo's launcher passes an `audit` function.

| Variable | Default | Used by |
|---|---|---|
| `JARVIS_MCP_SERVERS_FILE` | `data/mcp_servers.json` | Launcher, dashboard, full app |
| `JARVIS_MCP_POLICY` | Harness: `data/mcp_policy_harness.json`. Chat: `data/mcp_policy.json` | **All three read this one variable.** Setting it globally or in `.env` merges the two files |
| `JARVISMCP_CONFIG` | `~/.jarvismcp/mcp_servers.json` | Standalone CLI only |
| `OLLAMA_HOST` | Local Ollama | Embeddings |
| `JARVIS_EMBEDDING_MODEL` | `nomic-embed-text:latest` | Embeddings |
| `JARVIS_MCP_CONNECT_TIMEOUT` | `90` | Full app |
| `JARVIS_MAX_SELECTED_TOOLS` | `15` | Chat's selector |
| `JARVIS_STATE_DB`, `JARVIS_WORKSPACE_FILE` | Under `data/` | Useful for isolated tests |

## 8. Safety model

| Boundary | What enforces it | What it doesn't cover |
|---|---|---|
| Running a new program | Windows prompt and fingerprint | Software that controls the desktop |
| Secrets given to servers | Filtered environment per server | A server runs as the user and can read files |
| Harness writes | Refused, or a prompt per call showing the arguments | Reads run without asking |
| What is a read | An explicit list for built-ins. The name's verbs for added servers | A `get_` tool that deletes would pass |
| Hidden servers | Not started, not searchable, refused. A hand edit waiting for confirmation doesn't change this | |
| Chat calls | Approval card and workspace check | Auto mode inside the workspace |
| Both web servers | 127.0.0.1, Host and Origin checks | No login, so any local process can use them |
| The harness itself | Nothing here | Its own shell can edit every file above. JarvisMCP is not a sandbox |

Confirmation must stay outside what a model can trigger: `serve` can never approve a new
server, and `confirm` is a native window, not an HTTP parameter.

## 9. Known bugs and risks

### Bugs reproduced on 2026-12-16, fixed on 2026-12-21

The table keeps what each bug was. All three are fixed, with tests in `jarvismcp/tests/test_open_bugs.py`.

| ID | Bug | Cause |
|---|---|---|
| B1 | Hand-edit a running server, don't confirm, then switch it off: calls are refused but **its process keeps running** | `apply_switches` skipped names in `_waiting`, and `_sync_one` returned before its switch check. Fixed: the running (confirmed) copy always follows its switch |
| B4 | A server added after a session started works, but isn't named in that session's handshake text or cached tool descriptions | The handshake is built once, and tool descriptions refresh only if the harness re-lists. Fixed: the session sends `tools/list_changed` within about 2 s of a server being added, removed or switched, and the handshake text says the list can change. The handshake text itself can't change mid-session |
| B5 | After an unconfirmed hand edit, status says `needs_confirmation` while the old definition still answers calls | The status showed only the edit. Fixed: the status is the running copy's, with `pending_edit` true and a warning on the dashboard card. `needs_confirmation` now means a server never confirmed |

### Risks

| Priority | Risk | Direction |
|---|---|---|
| High | No switch file means all eight built-ins are on for a harness | Decide on a safer default for a first run |
| High | Reads can leak: private data can leave through a read-only fetch or navigate after a prompt injection | Per-tool policy, egress rules |
| High | `playwright.browser_navigate` counts as a read and can open localhost, including the usage log and chat APIs | Block self-access, add authentication |
| High | Studio's `external_action` picks from keywords and ignores negation. Writes are blocked, wrong reads are not | Search, then execute by name |
| High | No login on the local APIs | Needed before access from other devices |
| Medium | Read-only metered tools (Exa, Tavily, Firecrawl) spend credits without asking | Per-tool policy |
| Medium | Each session starts its own servers. Three sessions mean three sets, which can collide on a browser profile or the memory file | A shared local daemon |
| Medium | The chat and dashboard don't watch each other's server changes | Press Sync in the other one |
| Medium | Simultaneous writers can lose an update (writes are atomic, read-modify-write isn't locked) | A file lock |
| Medium | Chat only: the Router prompt grows with each server, and the intent guard misroutes | Retrieve capabilities first |
| Medium | No OAuth for remote servers | `hub/remote.py`. Until then `npx -y mcp-remote <url>` |
| Low | An existing unshared server can't be shared from the dashboard | Remove and add it again |
| Low | No health check. Failed servers retry every 60 s, silent crashes wait for a sync | Periodic ping |
| Low | Servers start one after another, up to 90 s for each hung one | Connect in parallel |
| Low | Windows only for confirmation and built-in commands | Other confirm backends |
| Low | `app/selection_engine.py` calls the selector with the wrong arguments | Delete it |
| Low | Built-in edits need a restart | Manifests |
| Low | Unusual third-party schemas are untested with providers other than OpenAI | Test each provider |

## 10. Open decisions and next work

The owner's requirements and roadmap are in `Implementation_Reports/REQUIREMENTS.md` (ignored by
git, so open it by path). The top priority is making JarvisMCP usable by other people.

**Waiting on the owner**

1. Whether to merge `jarvismcp-package` into `Book_Keeping`.
2. Which built-ins stay on for harnesses, since harnesses bring their own shell and file tools.
   The preference so far is in the top changelog entry.

**Suggested order**

1. B1, B4 and B5 are fixed (2026-12-21).
2. Test with a real model in Copilot or Claude Code: does it call `find_tools` unprompted, and
   does it pick well? All harness tests so far used a scripted model.
3. Per-tool policy and approval at the execution boundary, before any tool that spends money.
4. One manifest per server. Built-in knowledge is repeated in about ten places: two capability
   maps, `CAPABILITY_REGISTRY` and its patterns, selector terms, profile heuristics, discovery
   patterns, prompts, frontend icons and placeholder data.
5. Rides and finance. Researched in December 2026, so check again: Swiggy signs in with phone
   and OTP in supported clients, and building an app needs its Builders Club. Uber needs
   approval, and its official MCP was an invite-only preview limited to estimates.
6. Access from any device: login, then a private tunnel, then remote approval.
7. Split `JarvisAgent` gradually. The Studio runtime still depends on the global agent.

**Can JarvisMCP be separated?** It is: the package installs and serves without the app. What
remains in the app by design is bookkeeping, built-in definitions and the agent.
B2 and B3 (the dashboard not noticing CLI changes) are fixed by the new dashboard.

## 11. Where to change what

| To change | Edit | Leave alone |
|---|---|---|
| Add a tool server | Nothing. Use the dashboard or CLI | Code |
| A built-in server | `config/settings.py`, plus its read-only list in `app/gateway_policy.py` | Hub |
| What harnesses may run | `access/policy.py`, `app/gateway_policy.py` | Execution |
| Where harness state lives | `app/harness_profile.py` | Launcher and dashboard separately |
| What the three MCP tools say | `serve/server.py` | Runtime |
| Live-update behaviour | `serve/runtime.py`, `hub/hub.py` | UI |
| Profiles | `build_semantic_profile` | Discovery |
| Ranking | `retrieval/discovery.py` | Hub, execution |
| The vector store | `QdrantToolIndex` | Hub, agent |
| The embedder | `ServeConfig(embedder=...)` | Registry |
| The chat's final tool choice | `retrieval/selector.py` | Discovery |
| A role's model | The Settings page, with the owner's approval | Code |
| How changes are confirmed | `native_confirm.py` or the host's `confirm` | Hub |
| What Add MCP understands | `hub/paste.py` | UI |
| The dashboard | `jarvismcp/dashboard/`. Repo-only facts go in its `Profile` in `app/dashboard.py` | The chat UI |
| Connect another harness | `dashboard/connect.py` | Other harnesses' formats |
| Use it from another program | `HubHost`, `ServeConfig` | Package internals |

## 12. Testing

`pytest` is not installed in `JarvisVenv`. Install `pytest` and `pytest-asyncio` in the venv
(with the owner's OK) or in a temporary `--target` folder on `PYTHONPATH`.

```powershell
# main suite, about 2 minutes
python -m pytest app jarvismcp -q --ignore=app/runtime --ignore=app/test_b11_ui_migration.py

# runtime suites
python -m pytest app/runtime/test_jarvis_mcp.py app/runtime/test_claude_gateway.py app/runtime/test_runtime.py app/runtime/test_websocket.py app/runtime/test_server.py -q

# package alone
python -m pytest jarvismcp -q

# Studio frontend
node --test claudex-studio/*.test.js
```

Excluded on purpose: `test_b11_ui_migration.py` starts every real MCP server including WhatsApp,
and `test_b9_integration.py` has hard-coded CLI paths from another machine.

What the suites can't catch:

- **Harness compatibility:** run the real CLI with an isolated home and a scripted model.
- **UI:** a real browser, in **both** modes, because they share scripts.
- **Process leaks:** count child processes of the launcher and dashboard.

Never test against the real `data/`. Point `JARVIS_MCP_SERVERS_FILE`, `JARVIS_MCP_POLICY`,
`JARVIS_STATE_DB` and `JARVIS_WORKSPACE_FILE` at a temporary folder. `usage.db` has no variable,
so run from a copy of the repository.

## 13. Pitfalls

- **`.gitignore` hides `*.json`, `*.svg` and `Implementation_Reports/`.** A new file of that
  kind won't appear in `git status`. A clean status doesn't prove nothing was written.
- **Secrets and private data:** `.env`, `data/credentials*.json`, `data/mcp_servers.json`, the
  bridge store and `usage.db`. Don't print or commit them.
- **The launcher's stdout is the MCP protocol.** Anything printed there breaks the session.
- **The working tree is live.** The next harness session loads it, and :8000 serves frontend
  files from disk at once. Develop risky changes in a clone.
- **CRLF files:** `sed -i` in Git Bash strips the CRs.
- **PowerShell 5 writes BOMs or UTF-16.** The readers accept both, so use them.
- **`pip install ./jarvismcp`** leaves `build/` and egg-info inside the package. Install from a copy.
- **`pytest.ini` at the root matters.** Without it pytest roots at `jarvismcp/` and tests use
  real user data.
- **`mcp_hub/` at the root is a stale cache folder** from before the package move, not code.
- **Closing the process that started the WhatsApp bridge stops the bridge** for everyone. The
  packaged bridge in silent mode is the exception.
- **`jarvismcp/vendor/whatsapp/` is a copy.** Change `whatsapp-mcp/` first, then copy; a test
  fails if they differ.
- **This repo's bridge posts webhooks to port 8769**, where nothing listens, which floods the
  terminal.
