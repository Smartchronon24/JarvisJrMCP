"""Add JarvisMCP to a harness's own MCP settings, and take it out again.

Only the entry named "jarvismcp" is ever written or removed. A settings file is backed up
before it is changed, and one that can't be understood is left alone.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping

from jarvismcp.hub import files

NAME = "jarvismcp"
_WRITES = ["--writes", "ask"]
# What cmd.exe acts on when a batch file passes its arguments along.
_CMD_SPECIAL = re.compile(r'[&|<>^%!"\r\n]')


class ConnectError(Exception):
    pass


@dataclass(frozen=True)
class Harness:
    id: str
    name: str
    program: str
    path: Path
    section: str

    def entry(self, command: list[str]) -> dict[str, Any]:
        if self.id == "opencode":
            return {"type": "local", "command": command, "timeout": 90000, "enabled": True}
        entry: dict[str, Any] = {"type": "stdio", "command": command[0], "args": command[1:]}
        if self.id == "copilot":
            entry.update(type="local", tools=["*"])
        return entry

    def command_of(self, entry: Mapping[str, Any]) -> list[str]:
        command = entry.get("command")
        if isinstance(command, list):
            return [str(part) for part in command]
        return [str(command), *(str(part) for part in entry.get("args") or [])]


def _app_settings(home: Path, platform: str) -> Path:
    if platform == "win32":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    if platform == "darwin":
        return home / "Library" / "Application Support"
    return home / ".config"


def harnesses(home: Path, appdata: Path) -> list[Harness]:
    opencode = home / ".config" / "opencode"
    return [
        Harness("claude", "Claude Code", "claude", home / ".claude.json", "mcpServers"),
        Harness("copilot", "GitHub Copilot CLI", "copilot", home / ".copilot" / "mcp-config.json", "mcpServers"),
        Harness("opencode", "OpenCode", "opencode",
                opencode / ("opencode.jsonc" if (opencode / "opencode.jsonc").exists() else "opencode.json"), "mcp"),
        Harness("vscode", "VS Code", "code", appdata / "Code" / "User" / "mcp.json", "servers"),
    ]


def _behind_shim(program: str) -> list[str] | None:
    """What an npm ``.cmd`` file starts, so it can be run without cmd.exe."""
    try:
        text = Path(program).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for relative in re.findall(r'"%(?:~dp0|dp0%)\\?([^"%]+\.(?:exe|js))"', text):
        target = Path(program).parent.joinpath(*relative.split("\\"))
        if not target.is_file() or target.name.lower() == "node.exe":
            continue
        if target.suffix.lower() == ".exe":
            return [str(target)]
        node = shutil.which("node")
        return [node, str(target)] if node else None
    return None


def _same(first: list[str], second: list[str]) -> bool:
    def plain(command: list[str]) -> list[str]:
        if command[-2:] == _WRITES:
            command = command[:-2]
        return [os.path.normcase(os.path.normpath(part)) for part in command]

    return plain(first) == plain(second)


class Connector:
    def __init__(
        self,
        command: list[str],
        *,
        home: Path | None = None,
        appdata: Path | None = None,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., Any] = subprocess.run,
    ) -> None:
        default_home = home is None
        home = home or Path.home()
        appdata = appdata or _app_settings(home, sys.platform)
        self.command = list(command)
        self.which, self.run = which, run
        self.harnesses = {harness.id: harness for harness in harnesses(home, appdata)}
        moved = os.environ.get("CLAUDE_CONFIG_DIR")
        if moved and default_home:
            self.harnesses["claude"] = replace(self.harnesses["claude"], path=Path(moved) / ".claude.json")

    def command_for(self, ask: bool) -> list[str]:
        return [*self.command, *(_WRITES if ask else [])]

    def _document(self, harness: Harness) -> dict[str, Any]:
        try:
            text = files.read_text(harness.path)
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text) if text.strip() else {}
            if not isinstance(data, dict) or not isinstance(data.get(harness.section, {}), dict):
                raise ValueError
        except ValueError:
            raise ConnectError(
                f"{harness.path} has comments or isn't valid JSON, so it was left alone. "
                "Add the block shown below by hand."
            ) from None
        return data

    def status(self) -> list[dict[str, Any]]:
        result = []
        for harness in self.harnesses.values():
            row = {"id": harness.id, "name": harness.name, "path": str(harness.path), "writes": None, "detail": ""}
            installed = bool(self.which(harness.program)) or harness.path.exists()
            try:
                entry = self._document(harness).get(harness.section, {}).get(NAME)
            except (ConnectError, OSError) as exc:
                result.append({**row, "state": "unreadable", "detail": str(exc)})
                continue
            if isinstance(entry, dict):
                command = harness.command_of(entry)
                row["writes"] = "ask" if command[-2:] == _WRITES else "refuse"
                if _same(command, self.command):
                    row["state"] = "connected"
                else:
                    row.update(state="other", detail=" ".join(command))
            else:
                row["state"] = "not_connected" if installed else "not_installed"
            result.append(row)
        return result

    def _get(self, harness_id: str) -> Harness:
        if harness_id not in self.harnesses:
            raise ConnectError("Unknown harness.")
        return self.harnesses[harness_id]

    def describe(self, harness_id: str, action: str, ask: bool) -> str:
        """What the user is asked to confirm."""
        harness = self._get(harness_id)
        if action == "disconnect":
            return f"Remove JarvisMCP from {harness.name}?\n\nThis edits {harness.path}"
        writes = "Tools that change or send will ask you first." if ask else "Only tools that read will run."
        return (
            f"Connect {harness.name} to JarvisMCP?\n\nThis edits {harness.path} so that "
            f"{harness.name} runs:\n{' '.join(self.command_for(ask))}\n\n{writes}"
        )

    def connect(self, harness_id: str, ask: bool) -> None:
        harness = self._get(harness_id)
        command = self.command_for(ask)
        document = self._document(harness)
        entries = document.get(harness.section, {})
        previous = entries.get(NAME) if isinstance(entries.get(NAME), dict) else {}
        if harness.id == "claude":
            # Claude Code rewrites its settings while it runs, so its own command makes the change.
            environment = [part for key, value in (previous.get("env") or {}).items() for part in ("-e", f"{key}={value}")]
            add = ["add", "--scope", "user", NAME, *environment, "--", *command]
            program = self._claude_program(add)  # refuses before anything is removed
            self._back_up(harness)
            if previous:
                self._claude(program, "remove", "--scope", "user", NAME)
            try:
                self._claude(program, *add)
            except (ConnectError, OSError, subprocess.SubprocessError) as exc:
                if previous:
                    self._restore(harness, previous)
                raise ConnectError(f"Claude Code could not add the entry: {exc}") from exc
            return
        # Keys the user added, such as env, are kept.
        entry = {**previous, **harness.entry(command)}
        self._save(harness, {**document, harness.section: {**entries, NAME: entry}})

    def disconnect(self, harness_id: str) -> None:
        harness = self._get(harness_id)
        document = self._document(harness)
        entries = dict(document.get(harness.section, {}))
        if NAME not in entries:
            return
        if harness.id == "claude":
            arguments = ["remove", "--scope", "user", NAME]
            program = self._claude_program(arguments)
            self._back_up(harness)
            self._claude(program, *arguments)
            return
        del entries[NAME]
        self._save(harness, {**document, harness.section: entries})

    def _claude_program(self, arguments: list[str]) -> list[str]:
        program = self.which("claude")
        if not program:
            raise ConnectError("The claude command wasn't found.")
        if not program.lower().endswith((".cmd", ".bat")):
            return [program]
        direct = _behind_shim(program)
        if direct:
            return direct
        if any(_CMD_SPECIAL.search(argument) for argument in arguments):
            raise ConnectError(
                "A setting contains a character that Windows would run as a command, so nothing "
                "was changed. Edit the entry by hand."
            )
        return [program]

    def _restore(self, harness: Harness, previous: dict[str, Any]) -> None:
        document = self._document(harness)
        files.write_json(harness.path, {**document, harness.section: {**document.get(harness.section, {}), NAME: previous}})

    def _claude(self, program: list[str], *arguments: str) -> None:
        done = self.run([*program, "mcp", *arguments], capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise ConnectError((done.stderr or done.stdout or "The claude command failed.").strip()[:500])

    def _back_up(self, harness: Harness) -> None:
        if harness.path.exists():
            shutil.copy2(harness.path, harness.path.with_name(f"{harness.path.name}.jarvismcp-backup"))

    def _save(self, harness: Harness, document: dict[str, Any]) -> None:
        self._back_up(harness)
        files.write_json(harness.path, document)

    def snippet(self, ask: bool) -> str:
        """For any other app."""
        command = self.command_for(ask)
        return json.dumps({"mcpServers": {NAME: {"command": command[0], "args": command[1:]}}}, indent=2)
