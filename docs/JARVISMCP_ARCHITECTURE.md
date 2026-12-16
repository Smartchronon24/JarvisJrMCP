# JarvisMCP architecture

State of the `jarvismcp-package` branch, December 2026. Layers 1 to 3 are now the `jarvismcp` package.

1. [The big picture](#1-the-big-picture)
2. [Components](#2-components)
3. [Flows](#3-flows)
4. [Hybrid retrieval in detail](#4-hybrid-retrieval-in-detail)
5. [State and trust boundaries](#5-state-and-trust-boundaries)
6. [Can JarvisMCP be separated?](#6-can-jarvismcp-be-separated)
7. [Known problems](#7-known-problems)
8. [Suggested order of work](#8-suggested-order-of-work)
9. [Where to change what](#9-where-to-change-what)

## 1. The big picture

JarvisMCP is five layers. Two different "brains" share the lower three.

```mermaid
flowchart TB
  subgraph L5[5. Interfaces]
    UI[Dashboard]
    ST[Claudex Studio]
  end
  subgraph L4[4. Brains, replaceable]
    AG["Jarvis agent: Planner, Router, Selector, Worker"]
    EXT["External harness: Claude Code, Codex, Copilot"]
  end
  subgraph L3[3. Tool access]
    GW["JarvisToolGateway + policy"]
    EX[ToolExecutionGateway]
  end
  subgraph L2[2. Tool knowledge]
    RG[ToolRegistry]
    RET["Hybrid retrieval: Qdrant + deterministic"]
  end
  subgraph L1[1. Tool supply]
    HUB["jarvismcp.hub: add, sync, restart, remove"]
    SRV[MCP servers]
  end
  UI -->|HTTP and SSE :8000| AG
  ST -->|WebSocket :8765| EXT
  EXT -->|stdio bridge, then HTTP and token| GW
  AG --> RG
  AG --> EX
  GW --> RG
  GW --> EX
  RG --- RET
  HUB -->|publishes tools through mcp_adapter| RG
  HUB --- SRV
  EX -->|MCP sessions| SRV
```

**Layers 1 to 3 are the product to carry into any harness.** Layers 4 and 5 are one
consumer of it.

## 2. Components

### Layer 1: tool supply

| File | Responsibility | Depends on |
|---|---|---|
| [jarvismcp/hub/](../jarvismcp/hub/README.md) | Process lifetime, config, confirmation, pagination, timeouts, sync | MCP SDK only |
| [app/mcp_adapter.py](../app/mcp_adapter.py) | Says what "publish a server" means in Jarvis | hub, registry, agent |
| [app/mcp_admin.py](../app/mcp_admin.py) | `/api/mcp` jobs and progress | hub |
| [jarvismcp/native_confirm.py](../jarvismcp/native_confirm.py) | Windows confirmation pop-up | standard library |
| [config/settings.py](../config/settings.py) | The eight built-in server definitions | also prompt, paths, `.env` |

### Layer 2: tool knowledge

| File | Responsibility |
|---|---|
| [jarvismcp/catalog/models.py](../jarvismcp/catalog/models.py) | `ToolMetadata`, the immutable `ToolSnapshot`, server-to-capability map |
| [jarvismcp/catalog/registry.py](../jarvismcp/catalog/registry.py) | The catalog: on/off, available, replace or remove a server, search entry points |
| [jarvismcp/retrieval/semantic.py](../jarvismcp/retrieval/semantic.py) | Semantic profiles (rules, no LLM), Ollama embedder, Qdrant index |
| [jarvismcp/retrieval/discovery.py](../jarvismcp/retrieval/discovery.py) | Deterministic scoring, hybrid search, rank fusion |
| [jarvismcp/retrieval/selector.py](../jarvismcp/retrieval/selector.py) | LLM selector, deterministic fallback, companion and prerequisite tools |

### Layer 3: tool access

| File | Responsibility |
|---|---|
| [jarvismcp/access/execution.py](../jarvismcp/access/execution.py) | The one place tools are called: state, schema check, timeout, normalized result |
| [jarvismcp/access/gateway.py](../jarvismcp/access/gateway.py) | `search`, `execute`, `external_action` for other harnesses |
| [app/gateway_policy.py](../app/gateway_policy.py) | Read-only rule for coding agents, injected into the gateway |
| [jarvismcp/access/transport.py](../jarvismcp/access/transport.py) | Token sessions for the gateway |
| [app/tools/mcp_compat_stdio.py](../app/tools/mcp_compat_stdio.py) | Makes the gateway look like an MCP server to a CLI |
| [app/gateway_server.py](../app/gateway_server.py) | A gateway-only server without the UI |

### Layer 4: brains

| File | Responsibility |
|---|---|
| [app/agents/planner.py](../app/agents/planner.py) | Advisory plan |
| [app/agents/multi_agent.py](../app/agents/multi_agent.py) | Router, capability list, intent guard, Worker |
| [app/agents/ollama_agent.py](../app/agents/ollama_agent.py) | `JarvisAgent`: orchestration, approval, workspace checks, state, CLI. Despite the file name it works with every provider |
| [app/llm/](../app/llm) | Providers and the model for each role |
| [app/runtime/](../app/runtime) | Starts Claude, Codex and Copilot CLIs and normalizes their events |

### Layer 5 and cross-cutting

| File | Responsibility |
|---|---|
| [app/server.py](../app/server.py) | HTTP and SSE API, static UI, wiring |
| [frontend/src/js/](../frontend/src/js) | Dashboard, one file per screen. `mcp-manager.js` is Add and Sync |
| [app/workspace.py](../app/workspace.py) | Workspace folder and outside-path detection |
| [app/bookkeeping/](../app/bookkeeping) | Usage, cost and tool-call log |
| [app/state/](../app/state) | Persistent conversation |
| [app/security/policy.py](../app/security/policy.py) | Redaction, failure classes |

## 3. Flows

### A. Startup

```
main.py
 ├─ WhatsApp bridge
 ├─ runtime WebSocket server :8765 (separate thread)
 └─ app.server :8000
     └─ JarvisAgent.connect_servers()
         └─ hub.start()
             for each built-in + each confirmed user server:
               start process → initialize → tools/list, every page
               → adapter.publish → registry.replace_server → profile → embed → Qdrant
                                 → tool_map, session, on/off policy
                                 → Router capability (user servers)
             unconfirmed user servers wait for Sync and never start by themselves
```

### B. Add MCP and Sync tools

```mermaid
sequenceDiagram
  participant U as You
  participant A as mcp_admin
  participant H as jarvismcp.hub
  participant W as Windows pop-up
  participant J as mcp_adapter
  participant R as Registry and Qdrant
  U->>A: Add or Sync
  A->>H: start a job (the page follows its progress)
  H->>W: only for a new or edited definition
  W-->>H: Yes
  H->>H: start the new process, list its tools
  H->>H: wait until no chat request is running
  H->>J: publish(server, session, tools)
  J->>R: replace_server, embedding only what is new or changed
  J->>J: update execution map and Router capabilities
  H->>H: stop the old process
```

- **Add** saves only after the server has connected.
- **Sync** re-reads the file, connects new servers, drops removed ones and re-lists the rest.
- **Restart** is for a server whose own code changed, which re-listing can't see.
- A server that announces `tools/list_changed` is refreshed automatically.

### C. A chat request

```
POST /api/chat/stream                        one request at a time (chat_lock)
 1. Planner      advisory, skipped for short requests in Auto     LLM
 2. Router       respond, or delegate with capability names       LLM
                 built-in + installed capabilities
                 regex guard can turn "respond" into "delegate"
 3. Resolve      capability names → MCP servers
 4. Retrieve     one hybrid search per capability                 local
 5. Select       shortlist → at most 15 tools                     LLM, with fallback
 6. Snapshot     freeze the allowed tool set
 7. Worker loop  at most 20 rounds                                LLM
      each call: allowed name → workspace check → approval card
                 → ToolExecutionGateway → MCP session → result → bookkeeping
 8. Answer, streamed
```

If the Router fails, the fallback path searches all enabled tools without routing.

**Routing happens before retrieval.** A tool the Router can't route to is invisible,
however well it is indexed. This is why Sync updates the Router as well as Qdrant.

### D. An external harness

```
Studio → runtime :8765 → CLI adapter → temporary MCP config
  → mcp_compat_stdio.py → POST /api/jarvis/gateway (token)
  → JarvisToolGateway
       search           exposed servers only
       execute          exposed + read-only policy → ToolExecutionGateway
       external_action  free text → search → deterministic pick → execute
```

This path uses no Planner, Router, LLM selector, approval card or workspace check.
Servers added from the dashboard are hidden from it unless shared.

## 4. Hybrid retrieval in detail

**Indexing**
1. `build_semantic_profile` turns name, description and parameters into a profile using
   rules. It costs no tokens.
2. `nomic-embed-text` embeds it through local Ollama.
3. Qdrant stores the vector with server, capability, enabled and available. It is in
   memory unless `JARVIS_QDRANT_PATH` or `JARVIS_QDRANT_URL` is set.

**Searching, per routed capability**
1. Filter to that capability's servers, enabled and available.
2. Take the semantic top 5 (score at least 0.25).
3. Take the deterministic top 5.
4. Merge with reciprocal rank fusion (k=10), which also removes duplicates.

**Selecting**
1. The selector model narrows the union. If it fails, the deterministic selector is used.
2. Companion and prerequisite tools are added.
3. At most 15 tools result.

**When Ollama is down**, search is keyword-only. Missing vectors are retried after a
60 second cooldown or immediately on Sync.

## 5. State and trust boundaries

| State | Where | Survives restart |
|---|---|---|
| Servers you added, with their settings (unencrypted) | `data/mcp_servers.json` | Yes |
| Confirmed definitions (fingerprints) | `data/mcp_servers.approved.json` | Yes |
| Server on/off | `data/mcp_policy.json` | Yes |
| Model per role | `data/llm_config.json` | Yes |
| API keys | `data/credentials.json`, environment | Yes |
| Conversation | `data/jarvis_state.db` | Yes |
| Usage and tool calls | `data/bookkeeping/usage.db` | Yes |
| Registry, sessions, capabilities of added servers | memory | Rebuilt at startup |
| Vectors | Qdrant, in memory by default | Rebuilt at startup |

| Boundary | What enforces it | What it doesn't cover |
|---|---|---|
| Running a new program | Native pop-up, fingerprint | Software that controls the desktop |
| Secrets to MCPs | Filtered environment | An MCP can still read your files: it runs as you |
| Chat tool calls | Manual or Auto approval, workspace check | Auto mode |
| `/api/chat` (no stream) | Refuses calls that need a card | |
| Coding agents | Per-server sharing, read-only policy | No per-call approval. Reads can still leak data |
| HTTP API | Localhost only | No login, so any local process can call it |

## 6. Can JarvisMCP be separated?

**Yes, without a rewrite.** This was tested, not estimated.

### Done

`jarvismcp/` installs from its own folder and imports nothing from `app/` or `config/`
(`jarvismcp/tests/test_boundary.py`). Jarvis and any other harness are both consumers:

```
dashboard + Jarvis agent ── app/tools, app/mcp_adapter ──┐
                                                         ├── jarvismcp ── MCP servers
Claude Code, Copilot, ... ── jarvismcp serve ────────────┘
```

### What coupled it, and what is left

| # | Coupling | State |
|---|---|---|
| 1 | `semantic.py` imported Jarvis settings | Done: the host is passed in |
| 2 | `execution.py` imported app redaction | Done: `jarvismcp/redact.py` |
| 3 | The selector imported LLM and bookkeeping | Done: `complete` is passed in |
| 4 | The package created a global registry | Done: `app/tools` creates it |
| 5 | The Studio runtime uses the global agent and port 8000 | Open. It doesn't affect `jarvismcp serve` |
| 6 | Approval and workspace checks live in `JarvisAgent` | Partly: `serve` enforces read-only or ask. The app's path is unchanged |
| 7 | Built-in capability knowledge is repeated in about 10 places | Open |
| 8 | `JarvisAgent` has about eight jobs in 1,600 lines | Open |

Where 7 lives: `SERVER_CAPABILITY_MAP` (models), `_SERVER_CAPABILITY_MAP` (registry),
`CAPABILITY_REGISTRY` and the intent patterns (multi_agent), selector terms, workflows
and companions, profile heuristics, discovery intent patterns, planner and system
prompts, frontend icons and placeholder data. Servers added from the dashboard need
none of these edits.

### Layout

```
jarvismcp/                 installable, imports nothing from app/
  hub/                     server lifecycle, paste, launch
  catalog/                 models, registry
  retrieval/               semantic, discovery, selector
  access/                  execution, gateway, policy
  serve/                   MCP over stdio: list_tools, find_tools, call_tool
  cli.py                   the jarvismcp command
  tests/

app/                       the Jarvis harness, one consumer
  tools/__init__.py        creates the registry and selector with Jarvis's ports
  agents/ llm/ bookkeeping/ workspace/ server/
frontend/
```

### What carries over to another harness, and what doesn't

| Carries over | Stays with the harness |
|---|---|
| Add, sync, remove MCPs | Planner, Router, Worker |
| Registry and hybrid retrieval | Choice of models |
| Execution, result format, policy | Conversation, streaming UI |
| Approval, once item 6 is done | How an approval is displayed |

Another harness doesn't need the Router: its own model calls `search`, then `execute`.

## 7. Known problems

| Priority | Problem | Direction |
|---|---|---|
| High | `external_action` picks a tool from keywords and ignores negation. Writes are now blocked, so it can no longer send or delete, but it can still pick the wrong read | Let the calling model choose: search, then execute by name |
| High | Coding agents can't write at all now | Approval at the execution boundary, then relax the policy |
| High | The agent's browser and terminal can reach Jarvis's own settings and approval APIs | Authentication, and block self-access |
| Medium | The Router prompt grows with every MCP and will blur at a few dozen | Retrieve candidate capabilities first, then route |
| Medium | The intent guard can send "list my pods" to filesystem when the Router doesn't delegate | Remove it or derive it from manifests |
| Medium | Retrieval found 42 of 45 benchmark cases, and deterministic selection kept 30 | Improve selection before adding a reranker |
| Medium | Servers with a url can't use browser sign-in, except through mcp-remote | OAuth in jarvismcp/hub/remote.py |
| Low | No health check, so a crash shows at the next Sync | Periodic ping |
| Low | Built-in edits in `settings.py` need a restart | Manifests |
| Low | Startup is sequential, up to 90 seconds for each hung server | Connect in parallel |
| Low | `app/selection_engine.py` calls the selector with the wrong arguments | Delete it |
| Low | Unusual third-party schemas are untested with non-OpenAI providers | Test each provider |

## 8. Suggested order of work

1. **Approval and workspace policy at the execution boundary** (item 6). Every harness
   becomes safe, and coding agents can get writes back.
2. ~~Cut the small couplings and add the import test.~~ Done, except item 5.
3. **One manifest per server** (item 7). Built-ins then behave like added servers.
4. ~~Package it and expose it as an MCP server.~~ Done.
5. **Finance and rides**, as MCPs with per-tool policy. Not before step 1, because these
   tools spend money.
6. **Access from any device:** login, then HTTPS or a private tunnel, then remote approval.
7. **Split `JarvisAgent`** gradually, as you touch it.

## 9. Where to change what

| To change | Edit | Leave alone |
|---|---|---|
| Add a tool server | Nothing: Tools, Add MCP | Code |
| The embedding model | `JARVIS_EMBEDDING_MODEL` | Registry |
| The vector store | `QdrantToolIndex` in semantic.py | Hub, agent |
| How profiles are written | `build_semantic_profile` | Discovery |
| Ranking | discovery.py | Hub, execution |
| Final tool choice | selector.py | Discovery |
| A role's model | Settings page | Code |
| What coding agents may do | gateway_policy.py | Gateway |
| How changes are confirmed | native_confirm.py, or `confirm` in the adapter | Hub |
| Remote MCP transport | remote.py in jarvismcp/hub | Everything else |
| What Add MCP understands when pasted | paste.py in jarvismcp/hub | The UI |
| The Add and Sync UI | mcp-manager.js and mcp-manager.css | Other screens |
