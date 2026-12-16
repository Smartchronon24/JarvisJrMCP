"""What an MCP server is: how to start or reach it, and what it is for."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qsl, urlsplit

from jarvismcp.hub.remote import Endpoint, is_loopback

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])?")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|PWD|AUTH|CREDENTIAL|COOKIE", re.IGNORECASE)
# These make a harmless-looking command run other code. Some would also be masked as
# secrets, so whoever confirms the command could not see what they were agreeing to.
_LOADER_ENV = re.compile(
    r"PATH|PATHEXT|COMSPEC|NODE_OPTIONS|NODE_PATH|PYTHON(PATH|HOME|STARTUP|USERBASE)|"
    r"LD_.*|DYLD_.*|BASH_ENV|GIT_ASKPASS|SSH_ASKPASS|NPM_CONFIG_.*|"
    r"PERL5OPT|RUBYOPT|JAVA_TOOL_OPTIONS",
    re.IGNORECASE,
)

MAX_ARGS = 30
MAX_ARGS_CHARS = 1500
MAX_ENV_ENTRIES = 15
MAX_SECRET_VALUE_CHARS = 4000
MAX_VISIBLE_VALUE_CHARS = 300
MAX_DESCRIPTION_CHARS = 300
MAX_URL_CHARS = 500
_HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}")
# These belong to the protocol.
_FIXED_HEADERS = {"host", "content-length", "content-type", "accept", "transfer-encoding", "connection", "mcp-session-id"}
_TRANSPORTS = {
    "": "http", "http": "http", "streamable-http": "http", "streamable_http": "http",
    "streamablehttp": "http", "remote": "http", "sse": "sse",
}


class SpecError(ValueError):
    """The server definition cannot be used. The message is meant for the user."""


@dataclass(frozen=True)
class ServerSpec:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] | None = field(default=None, repr=False)
    cwd: str | None = None
    description: str = ""
    coding_agents: bool = False
    builtin: bool = False
    # A server reached at an address has these instead of a command.
    url: str | None = field(default=None, repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    transport: str = "http"

    @property
    def endpoint(self) -> Endpoint:
        return Endpoint(self.url or "", self.headers, self.transport)

    @classmethod
    def from_builtin(cls, name: str, config: Mapping[str, Any]) -> "ServerSpec":
        """A server defined in the host's own code, so it is trusted as it is."""
        env = config.get("env")
        return cls(
            name=name,
            command=config["command"],
            args=tuple(config.get("args", ())),
            env=dict(env) if env is not None else None,
            cwd=config.get("cwd"),
            coding_agents=True,
            builtin=True,
        )

    def to_config(self) -> dict[str, Any]:
        """The ``mcpServers`` entry format used by other MCP clients."""
        if self.url:
            config: dict[str, Any] = {"type": self.transport, "url": self.url}
            if self.headers:
                config["headers"] = dict(self.headers)
        else:
            config = {"command": self.command, "args": list(self.args)}
        if self.env:
            config["env"] = dict(self.env)
        if self.cwd:
            config["cwd"] = self.cwd
        config["description"] = self.description
        config["coding_agents"] = self.coding_agents
        return config

    @property
    def fingerprint(self) -> str:
        """Changes whenever anything the user confirmed changes."""
        text = json.dumps({"name": self.name, **self.to_config()}, sort_keys=True)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def confirmation_text(self) -> str:
        """Everything that decides what will run. JSON quoting exposes hidden characters."""
        lines = [f"Name: {self.name}"]
        if self.description:
            lines.append(f"Purpose: {json.dumps(self.description)}")
        if self.url:
            parts = urlsplit(self.url)
            lines.append(f"Address: {json.dumps(f'{parts.scheme}://{parts.netloc}{parts.path}')}")
            if parts.query:
                lines.append("    (the rest of the address is hidden)")
            lines += [f"Header: {key} = (hidden)" for key in self.headers]
            if is_loopback(parts.hostname):
                lines.append("It is an app on this computer.")
            elif parts.scheme == "http":
                lines.append("WARNING: not encrypted, so others on the network can read the key and data.")
            else:
                lines.append("It is an online service: what Jarvis sends to it leaves this computer.")
        else:
            lines.append(f"Program: {json.dumps(self.command)}")
        lines += [f"    argument: {json.dumps(arg)}" for arg in self.args]
        if self.cwd:
            lines.append(f"Folder: {json.dumps(self.cwd)}")
        for key, value in (self.env or {}).items():
            shown = "(hidden)" if SECRET_NAME.search(key) else json.dumps(value)
            lines.append(f"Setting: {key} = {shown}")
        if self.coding_agents:
            lines.append("Coding agents may use it WITHOUT asking you before each call.")
        return "\n".join(lines)

    def redact(self, text: str) -> str:
        secrets = list((self.env or {}).values())
        for value in self.headers.values():
            secrets += [value, value.rpartition(" ")[2]]  # also the key without "Bearer"
        if self.url:
            parts = urlsplit(self.url)
            text = text.replace(self.url, f"{parts.scheme}://{parts.netloc}")
            secrets += [value for _, value in parse_qsl(parts.query)]
        for value in sorted(secrets, key=len, reverse=True):
            if len(value) >= 4:
                text = text.replace(value, "[hidden]")
        return text


def _plain(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise SpecError(f"{label} must be text.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise SpecError(f"{label} cannot contain line breaks or control characters.")
    return value


def _is_absolute(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def parse_spec(name: Any, config: Any, *, reserved: Iterable[str] = ()) -> ServerSpec:
    """Validate one user-supplied server definition."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise SpecError("Name must be 1-24 lowercase letters, numbers or hyphens, such as 'github'.")
    if name in set(reserved):
        raise SpecError(f"The name '{name}' is already used. Choose another.")
    if not isinstance(config, Mapping):
        raise SpecError("The server definition must be an object.")
    if config.get("url"):
        return _parse_remote(name, config)
    if config.get("type", "stdio") not in ("stdio", "local"):
        raise SpecError("A server of that type needs a url.")

    command = _plain(config.get("command", ""), "Command").strip()
    if not command or len(command) > 300:
        raise SpecError("It needs a web address (url) or a command (300 characters at most).")
    if ("/" in command or "\\" in command) and not _is_absolute(command):
        raise SpecError("Use a program name (npx, uvx) or a full path as the command.")

    raw_args = config.get("args", [])
    if not isinstance(raw_args, list):
        raise SpecError("Arguments must be a list.")
    args = tuple(_plain(arg, "An argument") for arg in raw_args)
    if len(args) > MAX_ARGS or sum(map(len, args)) > MAX_ARGS_CHARS:
        raise SpecError("There are too many arguments to show for confirmation.")

    raw_env = config.get("env") or {}
    if not isinstance(raw_env, Mapping) or len(raw_env) > MAX_ENV_ENTRIES:
        raise SpecError(f"Settings must be an object with at most {MAX_ENV_ENTRIES} entries.")
    env: dict[str, str] = {}
    for key, value in raw_env.items():
        if not isinstance(key, str) or not _ENV_NAME.fullmatch(key) or len(key) > 64:
            raise SpecError("Setting names use letters, numbers and underscores only.")
        if _LOADER_ENV.fullmatch(key):
            raise SpecError(f"{key} can't be set here, because it changes which code runs.")
        env[key] = _plain(value, f"The value of {key}")
        limit = MAX_SECRET_VALUE_CHARS if SECRET_NAME.search(key) else MAX_VISIBLE_VALUE_CHARS
        if len(env[key]) > limit:
            raise SpecError(f"The value of {key} is too long ({limit} characters at most).")

    cwd = config.get("cwd") or None
    if cwd is not None and not _is_absolute(_plain(cwd, "Folder")):
        raise SpecError("Folder must be a full path.")

    return ServerSpec(name, command, args, env, cwd, *_about(config))


def _about(config: Mapping[str, Any]) -> tuple[str, bool]:
    description = _plain(config.get("description", ""), "Purpose").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise SpecError(f"Keep the purpose to {MAX_DESCRIPTION_CHARS} characters or fewer.")
    coding_agents = config.get("coding_agents", False)
    if not isinstance(coding_agents, bool):
        raise SpecError("coding_agents must be true or false.")
    return description, coding_agents


def _parse_remote(name: str, config: Mapping[str, Any]) -> ServerSpec:
    if config.get("command"):
        raise SpecError("Give a url or a command, not both.")
    kind = config.get("type") or ""
    transport = _TRANSPORTS.get(kind.lower()) if isinstance(kind, str) else None
    if not transport:
        raise SpecError("The type of a server with a url must be http or sse.")

    url = _plain(config["url"], "The address").strip()
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and parts.hostname and (parts.port is None or parts.port > 0)
    except ValueError:
        valid = False
    if not valid or len(url) > MAX_URL_CHARS or any(char in url for char in ' \\<>"'):
        raise SpecError("The address must look like https://host:port/mcp, with no spaces.")
    if not url.isascii():
        raise SpecError("The address has unusual characters in it. Copy it again.")
    if "@" in parts.netloc:
        raise SpecError("Put the password or key in a header, not in front of the address.")

    raw = config.get("headers") or {}
    if not isinstance(raw, Mapping) or len(raw) > MAX_ENV_ENTRIES:
        raise SpecError(f"Headers must be an object with at most {MAX_ENV_ENTRIES} entries.")
    headers: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _HEADER_NAME.fullmatch(key) or key.lower() in _FIXED_HEADERS:
            raise SpecError(f"The header name {key!r} can't be used.")
        value = _plain(value, f"The value of {key}").strip()
        if not value.isascii() or len(value) > MAX_SECRET_VALUE_CHARS:
            raise SpecError(f"The value of {key} has unusual characters or is too long. Copy it again.")
        # A whole "Bearer ..." value pasted where only the key belonged.
        headers[key] = re.sub(r"^(Bearer\s+){2,}", "Bearer ", value, flags=re.IGNORECASE)

    description, coding_agents = _about(config)
    return ServerSpec(
        name, "", description=description, coding_agents=coding_agents,
        url=url, headers=headers, transport=transport,
    )
