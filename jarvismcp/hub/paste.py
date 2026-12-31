"""Turn whatever a server's README or settings page offers into a server definition.

Accepts the JSON of the common MCP clients (whole, or just the fragment), a web
address, a command line, or a ``claude mcp add`` command.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
from typing import Any
from urllib.parse import urlsplit

from jarvismcp.hub.remote import is_loopback
from jarvismcp.hub.spec import SECRET_NAME, SpecError

_MAX_CHARS = 50_000
_CONTAINERS = ("mcpServers", "servers", "context_servers", "mcp")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_STRING = r'"(?:\\.|[^"\\])*"'
_PLACEHOLDER = re.compile(
    r"<[^<>\n]{2,60}>"
    r"|\$\{[^{}\n]+\}"
    r"|\b(?:YOUR|REPLACE|INSERT)[_-][A-Z0-9_-]+"
    r"|\byour[_-][a-z0-9_-]*(?:key|token|secret|password)\b"
    r"|(?<![^\s=])(?:[A-Za-z]:)?[\\/]+(?:path|absolute[\\/]+path)[\\/]+to[\\/][^\s\"']*"
)
_INSTALL = {
    "npx": "npx comes with Node.js. Install it from https://nodejs.org",
    "node": "Install Node.js from https://nodejs.org",
    "uvx": "uvx comes with uv. Install it with: winget install astral-sh.uv",
    "uv": "Install uv with: winget install astral-sh.uv",
    "docker": "This server needs Docker Desktop.",
    "python": "Install Python from https://python.org",
}


def read_paste(text: str) -> list[dict[str, Any]]:
    """Every server found in ``text``, as {name, config, placeholders, problem}."""
    if not isinstance(text, str) or not text.strip():
        raise SpecError("Paste the server's JSON, address or command.")
    if len(text) > _MAX_CHARS:
        raise SpecError("That is too long to be an MCP configuration.")
    text = re.sub(r"(?m)^\s*```[\w-]*\s*$", "", text).strip().lstrip("﻿")

    return [describe_entry(name, raw) for name, raw in _entries(text)]


def describe_entry(name: str, raw: dict) -> dict[str, Any]:
    """One server from any client's settings, as {name, config, placeholders, problem}."""
    config = _normalize(raw)
    return {
        "name": _slug(name) if name else _guess_name(config),
        "config": config,
        "placeholders": _placeholders(config),
        "problem": _problem(config),
    }


def load_settings(text: str) -> Any:
    """A harness's settings file, comments and trailing commas allowed."""
    return _load_json(text.strip().lstrip("\ufeff"))


def is_server(value: Any) -> bool:
    return _is_server(value)


# -- reading -----------------------------------------------------------------

def _entries(text: str) -> list[tuple[str, dict]]:
    if re.match(r"\[mcp_servers\.", text):
        raise SpecError("That is Codex's TOML format. Paste the JSON version, the address or the command instead.")
    first_line = text.splitlines()[0]
    is_json = text.startswith(("{", '"')) and not re.match(r'"[^"]+"\s+\S', first_line)
    if not is_json:
        if re.search(r'\{[\s\S]*"(?:command|url|serverUrl|httpUrl)"\s*:', text):
            # JSON copied along with the sentence around it
            text = text[text.index("{"):text.rindex("}") + 1]
        else:
            return [_from_line(text)]
    return _find_servers(_load_json(text))


def _load_json(text: str) -> Any:
    if text.startswith('"'):
        text = "{" + text.rstrip().rstrip(",") + "}"  # only the inner part was copied
    tidy = re.sub(
        rf"({_STRING})|//[^\n]*|/\*[\s\S]*?\*/",
        lambda match: match.group(1) or "",
        text,
    )
    tidy = re.sub(rf"({_STRING})|,(?=\s*[}}\]])", lambda match: match.group(1) or "", tidy)
    doubled = re.sub(r"(?<!\\)\\(?![\\\"])", r"\\\\", tidy)
    attempts = [tidy, tidy.translate(str.maketrans({"\u201c": '"', "\u201d": '"'})), doubled]
    if re.search(r'"[A-Za-z]:\\(?!\\)', tidy):
        attempts.insert(0, doubled)  # otherwise the \t in C:\tools would be read as a tab
    error: ValueError | None = None
    for attempt in attempts:
        try:
            return json.loads(attempt)
        except ValueError as exc:
            error = error or exc
    if text.count("{") > text.count("}"):
        raise SpecError("The JSON looks cut off: a closing } is missing. Copy the whole block.")
    raise SpecError(f"That JSON has a mistake on line {error.lineno}: {error.msg}.")


def _is_server(value: Any) -> bool:
    return isinstance(value, dict) and any(
        isinstance(value.get(key), (str, list, dict)) and value.get(key)
        for key in ("command", "url", "serverUrl", "httpUrl")
    )


def _find_servers(data: Any) -> list[tuple[str, dict]]:
    if _is_server(data):
        name = data.get("name")
        return [(name if isinstance(name, str) else "", data)]
    if isinstance(data, dict):
        for key in _CONTAINERS:
            if isinstance(data.get(key), dict) and not _is_server(data[key]):
                return _find_servers(data[key])
        servers = [(name, value) for name, value in data.items() if _is_server(value)]
        if servers:
            return servers
    raise SpecError('No server was found in that JSON. It needs a "url" or a "command" inside.')


def _from_line(text: str) -> tuple[str, dict]:
    line = re.sub(r"[ \t]*[\\`^][ \t]*\r?\n\s*", " ", text).strip()
    if "\n" in line:
        raise SpecError("Paste one server: its JSON, its address, or a one-line command.")
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""  # backslashes are Windows paths here
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError as exc:
        raise SpecError("A quote in that command is never closed.") from exc
    if words[:1] == ["$"]:
        words = words[1:]

    env: dict[str, str] = {}
    while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
        key, _, value = words.pop(0).partition("=")
        env[key] = value
    if words[:3] == ["claude", "mcp", "add"]:
        return _from_claude_add(words[3:])
    if not words:
        raise SpecError("There is no command or address in that.")
    if len(words) == 1 and _URL.fullmatch(words[0]):
        return "", {"url": words[0]}
    if len(words) > 1 and not re.fullmatch(r"[\w.@+-]+|.*[\\/].*", words[0]):
        raise SpecError("That isn't JSON, an address or a command.")
    return "", {"command": words[0], "args": words[1:], "env": env}


def _from_claude_add(words: list[str]) -> tuple[str, dict]:
    command: list[str] = []
    if "--" in words:
        at = words.index("--")
        words, command = words[:at], words[at + 1:]
    plain: list[str] = []
    env: dict[str, str] = {}
    headers: dict[str, str] = {}
    transport = None
    rest = iter(words)
    for word in rest:
        if word in ("--transport", "-t"):
            transport = next(rest, None)
        elif word in ("--scope", "-s"):
            next(rest, None)
        elif word in ("--env", "-e"):
            key, _, value = next(rest, "").partition("=")
            env[key] = value
        elif word in ("--header", "-H"):
            key, _, value = next(rest, "").partition(":")
            headers[key.strip()] = value.strip()
        else:
            plain.append(word)
    if not plain:
        raise SpecError("That claude command has no server name.")
    name, target = plain[0], plain[1:] + command
    if not target:
        raise SpecError("That claude command has no address or program.")
    if _URL.fullmatch(target[0]):
        return name, {"url": target[0], "headers": headers, "type": transport}
    return name, {"command": target[0], "args": target[1:], "env": env}


# -- normalizing -------------------------------------------------------------

def _texts(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): "" if item is None else item if isinstance(item, str) else json.dumps(item)
        for key, item in value.items()
    }


def _normalize(raw: dict) -> dict[str, Any]:
    """The one format ``parse_spec`` takes."""
    command, args = raw.get("command"), raw.get("args") or []
    env = raw.get("env") or raw.get("environment")
    if isinstance(command, dict):  # older Zed
        command, args, env = command.get("path"), command.get("args") or [], command.get("env")
    elif isinstance(command, list):  # opencode
        command, args = (command[0] if command else ""), [*command[1:], *args]
    if not isinstance(args, list):
        args = [args]
    args = [str(arg) for arg in args]
    command = str(command or "").strip()
    env = _texts(env)

    url = raw.get("httpUrl") or raw.get("serverUrl") or raw.get("url")
    headers = _texts(raw.get("headers"))
    kind = str(raw.get("type") or raw.get("transport") or "").lower()

    if not url and _URL.fullmatch(command):
        url, command = command, ""
    if not url and command:
        if not args and " " in command and not shutil.which(command):
            first, *args = command.split()  # everything was put into "command"
            command = first
        bridged = _unwrap_mcp_remote(command, args, env)
        if bridged:
            url, headers = bridged
            kind = ""

    config: dict[str, Any]
    if url:
        url = str(url).strip()
        sse = kind == "sse" or (not kind and _url_path(url).endswith("/sse"))
        # An empty key is a blank to fill in.
        config = {
            "type": "sse" if sse else "http",
            "url": url,
            "headers": {key: value or f"<{key}>" for key, value in headers.items()},
        }
    else:
        config = {
            "command": command,
            "args": args,
            "env": {key: value or (f"<{key}>" if SECRET_NAME.search(key) else "") for key, value in env.items()},
        }
        if isinstance(raw.get("cwd"), str) and raw["cwd"]:
            config["cwd"] = raw["cwd"]
    if isinstance(raw.get("description"), str):
        config["description"] = " ".join(raw["description"].split())[:300]
    # "coding_agents" is never taken from a paste: only the user's tick shares a server.
    return config


def _unwrap_mcp_remote(command: str, args: list[str], env: dict[str, str]) -> tuple[str, dict] | None:
    """``npx mcp-remote URL --header ...`` only exists for clients that can't open a URL.

    Connecting directly needs no Node and works with a local app's own certificate.
    Left alone when it may be there to do a browser sign-in.
    """
    words = [command, *args]
    if words[:2] == ["cmd", "/c"]:
        words = words[2:]
    if not words or not re.fullmatch(r"npx(\.cmd)?", words[0]):
        return None
    words = [word for word in words[1:] if word not in ("-y", "--yes")]
    if len(words) < 2 or not re.fullmatch(r"mcp-remote(@.+)?", words[0]) or not _URL.fullmatch(words[1]):
        return None
    headers: dict[str, str] = {}
    rest = iter(words[2:])
    for word in rest:
        if word == "--header":
            key, _, value = next(rest, "").partition(":")
            value = re.sub(r"\$\{(\w+)\}", lambda match: env.get(match.group(1)) or match.group(0), value)
            headers[key.strip()] = value.strip()
        elif word != "--allow-http":
            return None  # an option that only mcp-remote understands
    try:
        local = is_loopback(urlsplit(words[1]).hostname)
    except ValueError:
        return None
    return (words[1], headers) if local or headers else None


def _url_path(url: str) -> str:
    try:
        return urlsplit(url).path.rstrip("/")
    except ValueError:
        return ""


# -- what to show the user ---------------------------------------------------

def _placeholders(config: dict[str, Any]) -> list[str]:
    values = [
        config.get("url", ""),
        config.get("command", ""),
        config.get("cwd", ""),
        *config.get("args", []),
        *config.get("env", {}).values(),
        *config.get("headers", {}).values(),
    ]
    return list(dict.fromkeys(match.group(0) for value in values for match in _PLACEHOLDER.finditer(value)))


def _problem(config: dict[str, Any]) -> str | None:
    command = config.get("command")
    if not command or _PLACEHOLDER.search(command) or shutil.which(command):
        return None
    program = re.sub(r"\.(cmd|exe|bat)$", "", command.lower())
    if program in _INSTALL:
        return f"{program} isn't installed here. {_INSTALL[program]}, then restart Jarvis."
    return f"The program {command} wasn't found on this computer. Check the path, or install it."


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24].strip("-")


def _guess_name(config: dict[str, Any]) -> str:
    if url := config.get("url"):
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            return "my-mcp"
        if is_loopback(host) or re.fullmatch(r"[\d.]+", host):
            return "my-mcp"
        labels = [part for part in host.split(".")[:-1] if part not in ("mcp", "api", "www")]
        return _slug(labels[-1] if labels else host) or "my-mcp"
    words = [arg for arg in config.get("args", []) if not arg.startswith(("-", "/")) and arg not in ("run", "npx")]
    name = re.split(r"[\\/]", words[0] if words else config.get("command", ""))[-1]
    name = re.sub(r"@.*$|\.(py|js|exe|cmd)$", "", name)
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", name) if part.lower() not in ("mcp", "server", "")]
    return _slug("-".join(parts)) or "my-mcp"
