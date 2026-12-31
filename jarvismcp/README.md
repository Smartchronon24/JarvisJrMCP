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

That is the [dashboard](#dashboard) over Jarvis's servers, with its bookkeeping and API
quotas. Its Connect page does what the examples below do by hand. Harnesses work whether it
is open or closed. If it started the WhatsApp bridge, closing it stops the bridge.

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

## Dashboard

A web page on this computer only, with no chat and no model. `jarvismcp dashboard`
(`--port`, `--config`) starts it.

| Page | What it does |
|---|---|
| Overview | Calls per day, success rate, most used tools, each recent call with its arguments and result |
| Servers | A card per server. Click one to see its tools, search and sort them, and set each tool's permission, one or many at once. Add a tool (see below). Switch, restart, sync, remove |
| Connect | Add JarvisMCP to Claude Code, Copilot CLI, OpenCode or VS Code, or take it out. A block to copy for other apps |

### Adding a tool

**+ Add a tool** has two ways in, and neither needs JSON:

- **Pick from the list:** web pages, a browser, library docs, GitHub, memory, time, Obsidian and
  WhatsApp. Each has plain steps and a box for the key it needs. A tool whose program (Node or
  uv) isn't installed says what to install.
- **Paste a config:** whatever a server's README gives you (a JSON block, an address, or a
  command). Each placeholder such as `<API_KEY>` becomes a box. The raw JSON is under Advanced.

After the Windows confirmation the dialog says what happened: the tools it found, or why the
server didn't start, in plain words with the raw message below. A server that fails to start
is not saved.

Tools that other apps already have (Claude Code, Copilot CLI, OpenCode, VS Code) are offered
on the Servers page and under Settings as **Bring in tools from other apps**. Those apps'
files are only read, and keys are not shown in the list.

### Settings

- **Appearance:** light, dark or system theme, six accent colours, and animations on or off.
  Kept in the browser.
- **Folders and repositories:** where the file and Git tools may work. Each folder or
  repository is its own server (`files-<folder>`, `git-<folder>`), so removing one removes
  only that. These are not in the Add a tool list because they are about access, not a tool.
- **Keys and logins:** replace the key of GitHub, Obsidian and similar tools. Windows asks
  first, and if the new key doesn't work the old settings are put back.
- **About:** version, servers file, address.

To offer another server in the list, add one dictionary to `GALLERY` in
[gallery.py](gallery.py). It needs a title, a description, the fields to ask for and the
settings; `{field}` in the settings is replaced by what the user typed. Give it a `scope` and
`prefix` to put it in Settings as a folder-type entry instead.

Connect writes one entry named `jarvismcp`. It first asks in a Windows window, and keeps a
copy of the settings file as `<name>.jarvismcp-backup`. Claude Code is changed through
`claude mcp`. A file with comments or broken JSON is left alone.

The harness's own model tokens don't appear: JarvisMCP never sees them.

## Built-in servers

The dashboard offers these on its Servers page. Setting one up adds an ordinary server.

- **Obsidian:** paste the key of Obsidian's "Local REST API" plugin, and keep Obsidian open.
- **WhatsApp:** Windows only. Add it, press Start bridge and scan the QR code shown on its card.
  With Run silently (the default) the bridge has no window and keeps running until Stop bridge or a
  restart; untick it for a window. The bridge listens on port 8790. Messages and the login are kept in `whatsapp/` beside
  the servers file. Start it again after a restart of the computer.

The bridge program isn't in git. `python scripts/build_jarvismcp.py <folder>` (needs Go) builds
it and the package to give to someone else. Installing from a clone without it leaves WhatsApp out.

## On its own

The folder is a complete Python project (3.12 or newer) and needs nothing from Jarvis.

```
pip install ./jarvismcp
jarvismcp add          # paste JSON, an address or a command, then confirm
jarvismcp list
jarvismcp sync         # confirm edited entries, and restart servers whose code you changed
jarvismcp remove NAME
jarvismcp serve        # what the harness runs
jarvismcp dashboard    # the web page above
```

`sync` can't see which code changed, so running sessions restart every added server it
tested. Each keeps working until its replacement answers, and only new or changed tools
are embedded again. Restarting loses what a server kept in memory.

Connect a harness from the dashboard, or give it the command `jarvismcp` with the argument `serve`. Servers are stored
in `~/.jarvismcp/mcp_servers.json`. Change that with `--config` or `JARVISMCP_CONFIG`.
Beside it are the dashboard's switches, the permissions, the call log (`mcp_servers.calls.db`,
with credential-named arguments redacted but results stored as text) and the embedding cache.

Semantic search needs Ollama and `ollama pull nomic-embed-text`. Without them, search is
keyword-only. `OLLAMA_HOST` points to another Ollama.

## Giving it to someone else

`python scripts/build_jarvismcp.py <folder>` writes a wheel. On their computer (Windows,
Python 3.12 or newer), in the folder holding it:

```powershell
python -m venv env
env\Scripts\pip install (Get-Item .\jarvismcp-*.whl)
env\Scripts\jarvismcp dashboard
```

To remove it: Stop bridge, Disconnect on the Connect page, close the harness and the
dashboard, unlink the device on the phone, then delete the folder and `~/.jarvismcp`. A silent
bridge keeps running when the dashboard closes, so stop it first.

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

## Per-tool permissions

Each tool can be set to one of these. A tool that isn't set follows the table above.

| Choice | What happens |
|---|---|
| Allow | Runs without asking, even if it writes |
| Ask | A confirmation window for each call, even if it only reads, with or without `--writes ask` |
| Block | Refused, and left out of search and tool lists |

Set them on the dashboard, or write `mcp_servers.permissions.json` beside the servers file:

```json
{"tools": {"notes__create_note": "allow", "whatsapp__send_message": "ask"}}
```

Changes apply to the next call. On the dashboard, giving a tool more freedom needs a
confirmation window, because a browser tool could click the page. A damaged file never
loosens anything. Removing a server forgets its Allow choices and keeps Ask and Block.
An Allow is by tool name: if a server update changes what that tool does, it stays allowed.

## Faster starts

`jarvismcp serve` and the repository launcher keep tool embeddings in
`mcp_servers.embeddings.db` beside the servers file. A new session embeds only new or
changed tools. Searches are not stored. Delete the file after updating the embedding model.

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
