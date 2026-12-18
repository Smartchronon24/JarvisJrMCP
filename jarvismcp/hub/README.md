# jarvismcp.hub

Adds, syncs, restarts and removes MCP servers while the program using them keeps running.

It imports only the standard library, the MCP SDK and what that depends on (`anyio`, `httpx`). It knows nothing about
Jarvis, tool registries, models or UIs (`app/test_mcp_sync.py` checks the imports).

| File | Responsibility |
|---|---|
| `spec.py` | What a server is, validation, the text the user confirms |
| `paste.py` | Understands pasted JSON, addresses and commands |
| `remote.py` | Servers with a url: errors, reconnecting, certificates |
| `store.py` | The `mcpServers` JSON file and which definitions were confirmed |
| `connection.py` | One server connection and session, owned by one task |
| `hub.py` | The operations: start, sync, add, remove, restart |
| `launch.py` | The environment and folder a user-added process server gets |
| `files.py` | Reading and atomically writing files that several processes share |

## Using it from another program

Implement `HubHost`:

```python
from contextlib import nullcontext
from mcp import StdioServerParameters
from jarvismcp.hub import ConfigStore, McpHub


class MyHost:
    def prepare(self, spec):  # how to start or reach it
        if spec.url:
            return spec.endpoint, {}
        return StdioServerParameters(command=spec.command, args=list(spec.args), env=dict(spec.env or {})), {}

    async def confirm(self, action, spec):  # "add", "changed" or "remove"
        return input(spec.confirmation_text() + "\nAllow? [y/N] ").lower() == "y"

    def exclusive(self):  # held while tools are swapped
        return nullcontext()

    async def publish(self, spec, session, tools):  # [(name the model sees, MCP tool)]
        # Index and route them here. Always call a tool by its own tool.name.
        return {"tools": len(tools)}

    async def unavailable(self, spec, error):  # configured, but not running
        ...

    async def retract(self, name):  # no longer configured
        ...


hub = McpHub(MyHost(), ConfigStore("mcp_servers.json"))
await hub.start()
await hub.add("time", {"command": "uvx", "args": ["mcp-server-time"], "description": "Time zones"})
await hub.sync()
await hub.close()
```

Jarvis's implementation is `app/mcp_adapter.py`.

## Guarantees

- A definition that is new, or was edited by hand, never starts without `confirm`.
- A failed add saves nothing.
- A failed replacement leaves the old process working.
- An unreadable config file removes nothing.
- One failing or hanging server doesn't stop the others.
- A server that `enabled(name)` rejects isn't started. `apply_switches()` starts or stops it later.
- With `keep_running=False` a server runs only while its tools are read (for a UI that just manages servers).
- An added entry can't take the place of a built-in with the same name.
- Operations run one at a time.

## Limits

- No browser sign-in (OAuth) for servers with a url.
- A server with a url doesn't use the environment's HTTP proxy.
- No health check: a crashed server is noticed at the next sync.
- Servers start one after another, each allowed `connect_timeout` seconds.
- Setting values are stored unencrypted.
