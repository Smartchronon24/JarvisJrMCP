"""What an MCP server is: how to start it, and what it is for."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping

_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])?")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|PWD|AUTH|CREDENTIAL|COOKIE", re.IGNORECASE)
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
        config: dict[str, Any] = {"command": self.command, "args": list(self.args)}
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
        lines = [
            f"Name: {self.name}",
            f"Purpose: {json.dumps(self.description)}",
            f"Program: {json.dumps(self.command)}",
        ]
        lines += [f"    argument: {json.dumps(arg)}" for arg in self.args]
        if self.cwd:
            lines.append(f"Folder: {json.dumps(self.cwd)}")
        for key, value in (self.env or {}).items():
            shown = "(hidden)" if _SECRET_NAME.search(key) else json.dumps(value)
            lines.append(f"Setting: {key} = {shown}")
        if self.coding_agents:
            lines.append("Coding agents may use it WITHOUT asking you before each call.")
        return "\n".join(lines)

    def redact(self, text: str) -> str:
        for value in sorted((self.env or {}).values(), key=len, reverse=True):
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
    if config.get("url") or config.get("type", "stdio") != "stdio":
        raise SpecError("Only MCP servers started by a command (stdio) are supported, not URLs.")

    command = _plain(config.get("command", ""), "Command").strip()
    if not command or len(command) > 300:
        raise SpecError("Command is required (300 characters at most).")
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
        limit = MAX_SECRET_VALUE_CHARS if _SECRET_NAME.search(key) else MAX_VISIBLE_VALUE_CHARS
        if len(env[key]) > limit:
            raise SpecError(f"The value of {key} is too long ({limit} characters at most).")

    cwd = config.get("cwd") or None
    if cwd is not None and not _is_absolute(_plain(cwd, "Folder")):
        raise SpecError("Folder must be a full path.")

    description = _plain(config.get("description", ""), "Purpose").strip()
    if not description or len(description) > MAX_DESCRIPTION_CHARS:
        raise SpecError(
            f"Describe what it is for in {MAX_DESCRIPTION_CHARS} characters or fewer. The Router reads this."
        )

    coding_agents = config.get("coding_agents", False)
    if not isinstance(coding_agents, bool):
        raise SpecError("coding_agents must be true or false.")

    return ServerSpec(name, command, args, env, cwd, description, coding_agents)
