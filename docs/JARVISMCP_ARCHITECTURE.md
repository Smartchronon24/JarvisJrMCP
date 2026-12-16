# JarvisMCP architecture

State of the `auto-indexer` branch, December 2026.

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
    HUB["mcp_hub: add, sync, restart, remove"]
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
| [mcp_hub/](../mcp_hub/README.md) | Process lifetime, config, confirmation, pagination, timeouts, sync | MCP SDK only |
| [app/mcp_adapter.py](../app/mcp_adapter.py) | Says what "publish a server" means in Jarvis | hub, registry, agent |
| [app/mcp_admin.py](../app/mcp_admin.py) | `/api/mcp` jobs and progress | hub |
| [app/native_confirm.py](../app/native_confirm.py) | Windows confirmation pop-up | standard library |
| [config/settings.py](../config/settings.py) | The eight built-in server definitions | also prompt, paths, `.env` |

### Layer 2: tool knowledge

| File | Responsibility |
|---|---|
| [app/tools/models.py](../app/tools/models.py) | `ToolMetadata`, the immutable `ToolSnapshot`, server-to-capability map |
| [app/tools/registry.py](../app/tools/registry.py) | The catalog: on/off, available, replace or remove a server, search entry points |
| [app/tools/semantic.py](../app/tools/semantic.py) | Semantic profiles (rules, no LLM), Ollama embedder, Qdrant index |
| [app/tools/discovery.py](../app/tools/discovery.py) | Deterministic scoring, hybrid search, rank fusion |
| [app/tools/selector.py](../app/tools/selector.py) | LLM selector, deterministic fallback, companion and prerequisite tools |

### Layer 3: tool access

| File | Responsibility |
|---|---|
| [app/tools/execution.py](../app/tools/execution.py) | The one place tools are called: state, schema check, timeout, normalized result |
| [app/tools/gateway.py](../app/tools/gateway.py) | `search`, `execute`, `external_action` for other harnesses |
| [app/gateway_policy.py](../app/gateway_policy.py) | Read-only rule for coding agents, injected into the gateway |
| [app/tools/transport.py](../app/tools/transport.py) | Token sessions for the gateway |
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
  participant H as mcp_hub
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

### The experiment

`app/tools` and `mcp_hub` were copied to an empty folder and the package was renamed.

| Step | Result |
|---|---|
| Copy unchanged | Fails to import: `No module named 'config'` |
| Replace two imports (listed first below) | Imports |
| Wrap it as an MCP server with a host of about 15 lines | Works |
| Drive it from a client that knows only MCP: add a server, search, execute | Works |
| Jarvis, LiteLLM or config modules loaded in that process | None |
| Apply the same two edits inside Jarvis (scratch copy) | Test suite still passed |

The edits are not applied on this branch. Extraction is your decision.

### What couples it today

| # | Coupling | Effect | Fix | Size |
|---|---|---|---|---|
| 1 | `semantic.py` imports `config.settings.OLLAMA_HOST` | Importing the registry loads settings, `.env` and the agents package | Constructor argument or environment | Tiny |
| 2 | `execution.py` imports `app.security.policy.redact_mapping` | Needs the app package | Move it into the tool package | Tiny |
| 3 | `selector.py` imports `app.llm` and bookkeeping when called | LLM selection works only inside Jarvis | Pass in `complete(messages)` and `on_usage` | Small |
| 4 | `app/tools/__init__.py` creates a global registry | Side effects, one registry per process | The application creates it | Small |
| 5 | `app/runtime/server.py` uses the global agent, port 8000 is fixed | Runtime needs the whole app | Pass in a gateway factory and URL | Small |
| 6 | Approval and workspace checks live in `JarvisAgent` | **Every other harness bypasses them** | Enforce them in the execution gateway | Medium |
| 7 | Built-in capability knowledge is repeated in about 10 places | Built-ins are hard to add, and names already differ (`communication`/`messaging`, `browser`/`browser_automation`) | One manifest per server | Medium |
| 8 | `JarvisAgent` has about eight jobs in 1,600 lines | Risky to edit | Split orchestration, approval, state, CLI | Large |

Where 7 lives: `SERVER_CAPABILITY_MAP` (models), `_SERVER_CAPABILITY_MAP` (registry),
`CAPABILITY_REGISTRY` and the intent patterns (multi_agent), selector terms, workflows
and companions, profile heuristics, discovery intent patterns, planner and system
prompts, frontend icons and placeholder data. Servers added from the dashboard need
none of these edits.

### Target layout

```
jarvismcp/                 installable, imports nothing from app/
  hub/                     today's mcp_hub
  catalog/                 models, registry
  retrieval/               semantic, discovery, selector
      ports: Embedder, VectorStore, SelectorModel
  access/                  execution, gateway
      ports: Policy, Approver, AuditSink
  manifests/               one file per server: capability, read-only tools, hints
  serve/                   MCP stdio/HTTP: search, execute

app/                       the Jarvis harness, one consumer
  agents/ llm/ bookkeeping/ workspace/ server/
  adapters that implement the ports
frontend/
```

Dependencies point one way, from `app` to `jarvismcp`. An import test like the one that
guards `mcp_hub` keeps it so. A new idea (another vector database, reranker or approval
channel such as a phone) is then a new implementation of one port.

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
| Medium | Servers with a url can't use browser sign-in, except through mcp-remote | OAuth in mcp_hub/remote.py |
| Low | No health check, so a crash shows at the next Sync | Periodic ping |
| Low | Built-in edits in `settings.py` need a restart | Manifests |
| Low | Startup is sequential, up to 90 seconds for each hung server | Connect in parallel |
| Low | `app/selection_engine.py` calls the selector with the wrong arguments | Delete it |
| Low | Unusual third-party schemas are untested with non-OpenAI providers | Test each provider |

## 8. Suggested order of work

1. **Approval and workspace policy at the execution boundary** (item 6). Every harness
   becomes safe, and coding agents can get writes back.
2. **Cut the small couplings** (items 1 to 5) and add the import test.
3. **One manifest per server** (item 7). Built-ins then behave like added servers.
4. **Package it and expose `search` and `execute` as an MCP server.** This is the
   "plug into any harness" milestone.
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
| Remote MCP transport | remote.py in mcp_hub | Everything else |
| What Add MCP understands when pasted | paste.py in mcp_hub | The UI |
| The Add and Sync UI | mcp-manager.js and mcp-manager.css | Other screens |
