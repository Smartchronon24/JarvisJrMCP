"""The user's choice per tool: a JSON file ``{"tools": {"server__tool": "allow"}}``.

A tool without an entry follows the default: run it if it only reads, otherwise refuse it
or ask, as the server was started.
"""

from __future__ import annotations

import json
from pathlib import Path

from jarvismcp.hub import files

LEVELS = ("allow", "ask", "block")


class Permissions:
    """No file means every tool follows the default. A damaged file never loosens anything:
    the last known choices apply, and if there are none, every tool is blocked.
    """

    def __init__(self, path: Path | str | None) -> None:
        self.path = Path(path) if path is not None else None
        self.error: str | None = None
        self._last: dict[str, str] | None = None

    @staticmethod
    def beside(servers_file: Path | str) -> Path:
        """Where the choices for a servers file are kept."""
        servers_file = Path(servers_file)
        return servers_file.with_name(f"{servers_file.stem}.permissions.json")

    def _read(self) -> dict[str, str] | None:
        if self.path is None:
            return {}
        try:
            data = json.loads(files.read_text(self.path))
            tools = data["tools"] if data != {} else {}
            if not isinstance(tools, dict) or not all(level in LEVELS for level in tools.values()):
                raise ValueError("tools must map names to allow, ask or block")
            self._last = dict(tools)
        except FileNotFoundError:
            self._last = {}
        except (OSError, ValueError, KeyError, TypeError):
            effect = "every tool is blocked" if self._last is None else "the last known choices apply"
            self.error = f"The permissions file {self.path.name} can't be read, so {effect}."
            return self._last
        self.error = None
        return self._last

    def get(self, name: str) -> str | None:
        """``name`` is "server__tool". None means the default."""
        tools = self._read()
        return "block" if tools is None else tools.get(name)

    def set(self, name: str, level: str | None) -> None:
        if self.path is None:
            raise ValueError("There is no permissions file.")
        if level is not None and level not in LEVELS:
            raise ValueError("Choose allow, ask or block.")
        tools = dict(self._read() or {})
        if level is None:
            tools.pop(name, None)
        else:
            tools[name] = level
        self._write(tools)

    def forget_allowed(self, server: str) -> None:
        """For a removed server, so another one under its name isn't trusted. Ask and block stay."""
        tools = self._read()
        if not tools:
            return
        kept = {
            name: level for name, level in tools.items()
            if not (level == "allow" and name.startswith(f"{server}__"))
        }
        if kept != tools:
            self._write(kept)

    def _write(self, tools: dict[str, str]) -> None:
        files.write_json(self.path, {"tools": dict(sorted(tools.items()))})
        self._last, self.error = tools, None
