# JarvisMCP

One MCP server in front of all your MCP servers. A harness (Claude Code, Copilot, OpenCode
or any MCP client) sees three tools, whether five or a thousand tools are behind them:

| Tool | What it does |
|---|---|
| `list_tools(server?)` | The servers, or the exact tool list of one server |
| `find_tools(query, server?)` | Hybrid search. Returns names, descriptions and input schemas |
| `call_tool(name, arguments)` | Runs one tool, under the policy below |

The harness's model decides what to look for and can search again. There is no router or
selector model in this path, no rule guesses what a search means, and JarvisMCP makes no
LLM calls. Rules do write a short profile of each tool, which is what gets embedded.

## With Jarvis's servers

`scripts/jarvismcp_server.py` uses the same servers, workspace and bookkeeping as Jarvis.
Its switches are its own, in `data/mcp_policy_harness.json` (or `JARVIS_MCP_POLICY`).
To manage it on a web page, run this in the repository folder:

```powershell
python main.py --dashboard              # http://127.0.0.1:8010
python main.py --dashboard --port 8020
```

It has Add, Sync, Remove, a switch per server and the tool calls harnesses made, and no
chat or model. Harnesses work whether it is open or closed. If it started the WhatsApp
bridge, closing it stops the bridge.

In the examples, replace `C:\path\to\JarvisMCP` with the folder of the repository.

**Claude Code**, in PowerShell (keep the quotes around `--`):

```powershell
claude mcp add --scope user jarvismcp '--' C:\path\to\JarvisMCP\JarvisVenv\Scripts\python.exe C:\path\to\JarvisMCP\scripts\jarvismcp_server.py
```

**GitHub Copilot CLI**, in `~/.copilot/mcp-config.json`:

```json
{
  "mcpServers": {
    "jarvismcp": {
      "type": "local",
      "command": "C:\\path\\to\\JarvisMCP\\JarvisVenv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\JarvisMCP\\scripts\\jarvismcp_server.py"],
      "tools": ["*"]
    }
  }
}
```

**OpenCode**, in `opencode.json`:

```json
{
  "mcp": {
    "jarvismcp": {
      "type": "local",
      "command": [
        "C:\\path\\to\\JarvisMCP\\JarvisVenv\\Scripts\\python.exe",
        "C:\\path\\to\\JarvisMCP\\scripts\\jarvismcp_server.py"
      ],
      "timeout": 90000
    }
  }
}
```

Servers added on the dashboard appear only if they are shared with coding agents.
Adding, removing and switching them reaches running harnesses within seconds.
Without a switch file, every server is on.

## On its own

The folder is a complete Python project (3.12 or newer) and needs nothing from Jarvis.

```
pip install ./jarvismcp
jarvismcp add          # paste JSON, an address or a command, then confirm
jarvismcp list
jarvismcp sync         # confirm edited entries, and restart servers whose code you changed
jarvismcp remove NAME
jarvismcp serve        # what the harness runs
```

`sync` can't see which code changed, so running sessions restart every added server it
tested. Each keeps working until its replacement answers, and only new or changed tools
are embedded again. Restarting loses what a server kept in memory.

In the harness, use the command `jarvismcp` with the argument `serve`. Servers are stored
in `~/.jarvismcp/mcp_servers.json`. Change that with `--config` or `JARVISMCP_CONFIG`.

Semantic search needs Ollama and `ollama pull nomic-embed-text`. Without them, search is
keyword-only. `OLLAMA_HOST` points to another Ollama.

## What it may run

| Call | Default | With `--writes ask` |
|---|---|---|
| A tool that only reads | Runs | Runs |
| Anything else | Refused | A Windows confirmation window for each call |
| A server not shared, or switched off | Not started, hidden and refused | Not started, hidden and refused |
| A damaged switch file | Last known switches, or every server off | Last known switches, or every server off |
| A new or hand-edited server | Never started | Never started |

"Only reads" is an explicit list for Jarvis's built-in servers. For other servers it is
judged from the tool's name, and anything unclear counts as a write. A tool with a
misleading name, such as a `get_` that deletes, would pass, so share only servers you trust.

The policy is enforced here, so allowing `call_tool` in the harness doesn't allow writes.

## Using the parts in your own harness

| Package | Responsibility | Replace it through |
|---|---|---|
| `hub/` | Add, sync, restart, remove servers | `HubHost` ([hub/README.md](hub/README.md)) |
| `catalog/` | The registry | |
| `retrieval/` | Semantic + deterministic search, optional LLM selector | `ToolRegistry(embedder=...)`, `set_discovery_strategy`, `LLMToolSelector(complete=...)` |
| `access/` | Policy and execution | `JarvisToolGateway(policy=...)`, `ToolExecutionGateway(audit=...)` |
| `serve/` | The three-tool MCP server | `ServeConfig(approve=..., audit=..., embedder=...)` |

```python
from pathlib import Path

from jarvismcp.serve.runtime import Runtime, ServeConfig

runtime = Runtime(ServeConfig(Path("mcp_servers.json")))
runtime.start()
await runtime.wait_started()
found = await runtime.find("list the notes")
result = await runtime.call(found[0]["name"], {})
await runtime.close()
```

The rule that keeps it modular: nothing here imports `app/` or `config/`.
`tests/test_boundary.py` fails if something does.

```
python -m pytest jarvismcp -q
```

## Limits

- **Not a sandbox.** A harness with a shell or file access runs as you. It can read the
  saved keys and edit the configuration and policy files.
- Each harness session starts its own copy of every server and its own index. Two copies
  using one resource at the same time (a browser profile, the memory file) can collide.
- A workspace change reaches a harness when its session restarts. Unlike the Jarvis chat,
  a file outside the workspace can't be opened by approval here.
- Results are text, cut at 50,000 characters. Images are not passed through as images.
- Confirmation windows are Windows only. Elsewhere they count as No.
- A harness that gives up on a call before you answer its window means that call doesn't run.
- Browser sign-in (OAuth) for remote servers isn't built in. Use `npx -y mcp-remote <address>`.
