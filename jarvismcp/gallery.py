"""A list of well-known MCP servers the dashboard can add from a form.

Each entry says what the user must give (a key, a folder) and how that becomes an ordinary
server definition. Nothing here is started or saved: ``entry_config`` only builds the
settings, and the dashboard adds them through the same confirmed path as any pasted server.

To offer another server, add one dictionary to ``GALLERY``. No other code changes.

Field kinds: ``text``, ``secret`` (hidden while typing) and ``folder`` (must exist).
A ``{id}`` in the command, arguments, environment, URL or headers is replaced by that field.

An entry with a ``scope`` isn't offered in the list of tools to add. It is about *where* tools
may work (a folder, a repository), so the Settings page offers it, one server per folder. Its
``prefix`` starts the server's name.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Callable

# What a missing program needs, by the name used in "needs".
_PROGRAMS = {
    "node": ("npx", "Needs Node.js. Install it from https://nodejs.org, then restart JarvisMCP."),
    "uv": ("uvx", "Needs uv. Install it with: winget install astral-sh.uv, then restart JarvisMCP."),
}

GALLERY: list[dict[str, Any]] = [
    {
        "id": "filesystem",
        "title": "Files",
        "category": "Files",
        "scope": "Folder",
        "prefix": "files",
        "description": "Read and write files in one folder you choose.",
        "needs": "node",
        "steps": ["Choose the folder these tools may use. They can't reach outside it."],
        "fields": [{"id": "folder", "label": "Folder", "kind": "folder", "help": "For example C:\\Users\\you\\Documents"}],
        "config": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "{folder}"]},
    },
    {
        "id": "git",
        "title": "Git",
        "category": "Files",
        "scope": "Repository",
        "prefix": "git",
        "description": "Read the history and changes of one Git repository.",
        "needs": "uv",
        "steps": ["Choose a folder that is a Git repository."],
        "fields": [{"id": "folder", "label": "Repository folder", "kind": "folder"}],
        "config": {"command": "uvx", "args": ["mcp-server-git", "--repository", "{folder}"]},
    },
    {
        "id": "fetch",
        "title": "Web pages",
        "category": "Web",
        "description": "Fetch a web page and turn it into text a model can read.",
        "needs": "uv",
        "steps": [],
        "fields": [],
        "config": {"command": "uvx", "args": ["mcp-server-fetch"]},
    },
    {
        "id": "playwright",
        "title": "Browser",
        "category": "Web",
        "description": "Open and drive a web browser: click, type, read pages.",
        "needs": "node",
        "steps": ["The first start downloads a browser, which can take a few minutes."],
        "fields": [],
        "config": {"command": "npx", "args": ["-y", "@playwright/mcp@latest"]},
    },
    {
        "id": "context7",
        "title": "Library docs",
        "category": "Coding",
        "description": "Look up current documentation for programming libraries.",
        "needs": "node",
        "steps": [],
        "fields": [],
        "config": {"command": "npx", "args": ["-y", "@upstash/context7-mcp"]},
    },
    {
        "id": "github",
        "title": "GitHub",
        "category": "Coding",
        "description": "Work with repositories, issues and pull requests on GitHub.",
        "needs": None,
        "steps": [
            "On GitHub, open Settings, Developer settings, Personal access tokens, and create a token.",
            "Give it only the access you want these tools to have, then paste it below.",
        ],
        "fields": [{"id": "token", "label": "GitHub access token", "kind": "secret"}],
        "config": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer {token}"}},
    },
    {
        "id": "memory",
        "title": "Memory",
        "category": "Notes",
        "description": "A small knowledge graph a model can store facts in and read back.",
        "needs": "node",
        "steps": [],
        "fields": [],
        "config": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"]},
    },
    {
        "id": "sequential-thinking",
        "title": "Step-by-step thinking",
        "category": "Notes",
        "description": "A scratchpad that helps a model break a problem into steps.",
        "needs": "node",
        "steps": [],
        "fields": [],
        "config": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"]},
    },
    {
        "id": "time",
        "title": "Time and time zones",
        "category": "Utilities",
        "description": "The current time anywhere, and conversion between time zones.",
        "needs": "uv",
        "steps": [],
        "fields": [],
        "config": {"command": "uvx", "args": ["mcp-server-time"]},
    },
]

BY_ID = {entry["id"]: entry for entry in GALLERY}


def missing_program(entry: dict[str, Any], which: Callable[[str], str | None] = shutil.which) -> str | None:
    """What to install if the program this server runs isn't here, or None."""
    needed = _PROGRAMS.get(entry.get("needs") or "")
    if needed and not which(needed[0]):
        return needed[1]
    return None


def listing(taken: set[str], which: Callable[[str], str | None] = shutil.which) -> list[dict[str, Any]]:
    """The tools to add, as the page shows them. ``taken`` holds the names of servers already added."""
    return [
        {
            **{key: entry[key] for key in ("id", "title", "category", "description", "steps", "fields")},
            "added": entry["id"] in taken,
            "problem": missing_program(entry, which),
        }
        for entry in GALLERY
        if "scope" not in entry
    ]


def scoped(which: Callable[[str], str | None] = shutil.which) -> list[dict[str, Any]]:
    """The folder and repository entries, for the Settings page."""
    return [
        {
            **{key: entry[key] for key in ("id", "title", "scope", "description", "steps", "fields")},
            "problem": missing_program(entry, which),
        }
        for entry in GALLERY
        if "scope" in entry
    ]


def server_name(entry_id: str, values: dict[str, Any], taken: set[str]) -> str:
    """The name for a new server: the entry's id, or for a folder entry its prefix and the folder's name."""
    entry = BY_ID[entry_id]
    if "prefix" not in entry:
        return entry_id
    folder = Path(str(values.get("folder") or "")).expanduser()
    label = re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[: 22 - len(entry["prefix"])].strip("-")
    base = f"{entry['prefix']}-{label}" if label else entry["prefix"]
    name, number = base, 2
    while name in taken:
        name, number = f"{base[:23 - len(str(number))].rstrip('-')}-{number}", number + 1
    return name


def folder_access(servers: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The servers that are really a folder or repository, found from their settings.

    ``servers`` maps each added server's name to its ``command`` and ``args``. Servers added by
    hand or by an older version are recognised by the program they run.
    """
    found = []
    for name, config in servers.items():
        args = [str(arg) for arg in config.get("args") or []]
        if "@modelcontextprotocol/server-filesystem" in args:
            at = args.index("@modelcontextprotocol/server-filesystem")
            found.extend({"server": name, "kind": "Files", "path": path} for path in args[at + 1:])
        elif "mcp-server-git" in args:
            at = args.index("--repository") if "--repository" in args else -1
            found.append({"server": name, "kind": "Git", "path": args[at + 1] if 0 <= at < len(args) - 1 else "any repository"})
    return found


def _value(field: dict[str, Any], raw: Any) -> str:
    label = field["label"]
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"{label} is needed.")
    if field["kind"] == "secret":
        text = text.removeprefix("Bearer ").strip()
        if any(char.isspace() for char in text):
            raise ValueError(f"{label} can't contain spaces. Paste only the key.")
    elif field["kind"] == "folder":
        text = text.strip("\"'")
        folder = Path(text).expanduser()
        if not folder.is_dir():
            raise ValueError(f"{label}: the folder {text} doesn't exist.")
        text = str(folder.resolve())
    return text


def _fill(value: Any, values: dict[str, str]) -> Any:
    if isinstance(value, str):
        return re.sub(r"\{(\w+)\}", lambda match: values.get(match.group(1), match.group(0)), value)
    if isinstance(value, list):
        return [_fill(item, values) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, values) for key, item in value.items()}
    return value


def entry_config(entry_id: str, values: Any) -> dict[str, Any]:
    """The server definition for an entry, from what the user typed. Raises ValueError if it can't be built."""
    entry = BY_ID.get(entry_id)
    if entry is None:
        raise ValueError("There is no such server in the list.")
    if not isinstance(values, dict):
        raise ValueError("Send the values as an object.")
    clean = {field["id"]: _value(field, values.get(field["id"])) for field in entry["fields"]}
    config = _fill(entry["config"], clean)
    if "command" in config:
        config.setdefault("env", {})
    return {**config, "description": entry["description"]}
