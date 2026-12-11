"""The workspace: the one folder Jarvis's tools may use freely.

Tools may read, write and run commands inside it without extra checks
(Manual approval mode still asks for every call). Anything outside it needs
the user's approval, even in Auto mode:

- The filesystem MCP server is given the workspace as its only allowed root,
  so it refuses outside paths by itself. When the user approves an outside
  call, the agent grants that folder for that one call and takes it back.
- Terminal commands are text, so they cannot be confined the same way.
  ``outside_paths`` flags commands that name a folder outside the workspace
  (absolute paths, ``..``, user folders such as %USERPROFILE%), so they ask
  first. This is a guard against mistakes, not a sandbox.

The chosen folder and the last few used are saved in data/workspace.json.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Iterable

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_WORKSPACE = BASE_DIR / "data" / "FilesystemMCP"
MAX_RECENT = 6

# Jarvis's own secrets and state: API keys, chat history, the WhatsApp login.
# They always ask, even when the workspace contains them (say, the workspace is
# the Jarvis project folder). A workspace chosen inside one of them is the
# exception: the user picked that place, and the rest of it is outside anyway.
PROTECTED_PATHS = (
    BASE_DIR / "data",
    BASE_DIR / ".env",
    BASE_DIR / "whatsapp-mcp" / "whatsapp-bridge" / "store",
)

# Argument names that hold file or folder paths, in any MCP server's tools.
PATH_KEYS = frozenset({
    "path", "paths", "source", "destination", "media_path",
    "file_path", "filePath", "filename", "directory", "cwd",
})
# The filesystem server resolves relative paths against its own process folder,
# not the workspace, so Jarvis makes them absolute before the call.
FILESYSTEM_SERVER = "filesystem"
TERMINAL_SERVER = "terminal"

_DRIVE_PATH = re.compile(r"""(?<![\w])([A-Za-z]:[\\/][^\s"'<>|&;,]*)""")
_QUOTED_DRIVE_PATH = re.compile(r'"([A-Za-z]:[\\/][^"]*)"')
_DRIVE_CHANGE = re.compile(r"(?:^|[\s&|;])([A-Za-z]:)(?=\s*$|\s*[&|;])")
_UNC_PATH = re.compile(r"(?<![\w\\])(\\\\[^\s\\\"']+\\[^\s\"']*)")
_PARENT_SEGMENT = re.compile(r"(?:^|[\s\\/\"'])\.\.(?:[\\/\s\"']|$)")
_USER_FOLDERS = re.compile(
    r"%(USERPROFILE|HOMEPATH|HOMEDRIVE|APPDATA|LOCALAPPDATA|TEMP|TMP|"
    r"PROGRAMFILES|PROGRAMFILES\(X86\)|PROGRAMDATA|SYSTEMROOT|WINDIR|PUBLIC|ONEDRIVE)%",
    re.IGNORECASE,
)
_CD_ROOT = re.compile(r"(?:^|[\s&|;])(?:cd|chdir|pushd)(?:\s+/d)?\s+[\\/](?:\s|$)", re.IGNORECASE)


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _within(path: Path | str, root: Path | str) -> bool:
    """True if ``path`` is ``root`` or inside it (case and symlinks as Windows sees them)."""
    target, base = _norm(_resolve(path)), _norm(_resolve(root))
    try:
        return os.path.commonpath([target, base]) == base
    except ValueError:  # different drives
        return False


def _resolve(path: Path | str) -> Path:
    """Absolute, symlinks followed where they exist; never requires the path to exist."""
    expanded = Path(os.path.expandvars(os.path.expanduser(str(path))))
    try:
        return expanded.resolve()
    except OSError:
        return Path(os.path.abspath(expanded))


class Workspace:
    def __init__(self, state_file: Path | str | None = None):
        self.state_file = Path(
            state_file or os.environ.get("JARVIS_WORKSPACE_FILE", BASE_DIR / "data" / "workspace.json")
        )
        self._lock = threading.Lock()
        self.path: Path = _resolve(DEFAULT_WORKSPACE)
        self.recent: list[str] = []
        self._load()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        saved = data.get("path") if isinstance(data, dict) else None
        if isinstance(saved, str) and Path(saved).is_dir():
            self.path = _resolve(saved)
        else:
            if isinstance(saved, str):
                print(f"[WORKSPACE] {saved} is gone; using {DEFAULT_WORKSPACE} until you choose another.")
            DEFAULT_WORKSPACE.mkdir(parents=True, exist_ok=True)
        recent = data.get("recent") if isinstance(data, dict) else None
        if isinstance(recent, list):
            self.recent = [r for r in recent if isinstance(r, str)][:MAX_RECENT]

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"path": str(self.path), "recent": self.recent}, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def set(self, path: str) -> Path:
        """Make ``path`` the workspace. Raises ValueError if it is not an existing folder."""
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Choose a folder.")
        raw = path.strip().strip('"')
        candidate = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not candidate.is_absolute():
            raise ValueError("Use a full path, such as C:\\Users\\you\\Projects.")
        if not candidate.exists():
            raise ValueError(f"{raw} does not exist.")
        if not candidate.is_dir():
            raise ValueError(f"{raw} is a file, not a folder.")
        resolved = _resolve(candidate)
        if resolved.parent == resolved:
            raise ValueError("A whole drive is too broad for a workspace. Choose a folder on it.")
        if any(_norm(resolved) == _norm(_resolve(p)) for p in PROTECTED_PATHS):
            raise ValueError(
                "That folder holds Jarvis's own keys and data. Choose a folder inside it, or another folder."
            )
        with self._lock:
            previous = str(self.path)
            self.path = resolved
            self.recent = [p for p in [previous, *self.recent] if _norm(p) != _norm(resolved)][:MAX_RECENT]
            self._save()
        return resolved

    def info(self) -> dict:
        return {
            "path": str(self.path),
            "name": self.path.name or str(self.path),
            "exists": self.path.is_dir(),
            "default": str(_resolve(DEFAULT_WORKSPACE)),
            "recent": [p for p in self.recent if Path(p).is_dir()],
            "protected": [str(p) for p in self.protected_inside()],
        }

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    def contains(self, path: Path | str) -> bool:
        return _within(path, self.path)

    def protected_inside(self) -> list[Path]:
        """Jarvis's own folders and files that lie inside the workspace."""
        return [
            p for p in PROTECTED_PATHS
            if _within(p, self.path) and not _within(self.path, p)
        ]

    def allows(self, path: Path | str) -> bool:
        """True if a tool may use ``path`` without asking."""
        return self.contains(path) and not any(_within(path, p) for p in self.protected_inside())

    def absolute(self, value: str) -> str:
        """A path argument as the filesystem server will see it: relative means inside the workspace."""
        expanded = os.path.expandvars(os.path.expanduser(value))
        if os.path.isabs(expanded):
            return expanded
        return str(self.path / expanded)

    def normalize_arguments(self, server: str, arguments: dict) -> dict:
        """Make the filesystem server's relative paths absolute, inside the workspace."""
        if server != FILESYSTEM_SERVER or not isinstance(arguments, dict):
            return arguments
        result = dict(arguments)
        for key, value in arguments.items():
            if key not in PATH_KEYS:
                continue
            if isinstance(value, str) and value:
                result[key] = self.absolute(value)
            elif isinstance(value, list):
                result[key] = [self.absolute(v) if isinstance(v, str) and v else v for v in value]
        return result

    def outside_paths(self, server: str, tool: str, arguments: dict) -> list[str]:
        """Paths in a tool call that are outside the workspace (empty if none)."""
        if not isinstance(arguments, dict):
            return []
        if server == TERMINAL_SERVER:
            if tool != "type":
                return []
            text = arguments.get("text")
            return self._outside_in_command(text) if isinstance(text, str) else []

        found: list[str] = []
        for key, value in arguments.items():
            if key not in PATH_KEYS:
                continue
            values = value if isinstance(value, list) else [value]
            for item in values:
                if not isinstance(item, str) or not item:
                    continue
                expanded = os.path.expandvars(os.path.expanduser(item))
                if server != FILESYSTEM_SERVER and not os.path.isabs(expanded):
                    continue  # other servers keep relative files in their own folders
                if not self.allows(self.absolute(item)):
                    found.append(item)
        return list(dict.fromkeys(found))

    def _outside_in_command(self, text: str) -> list[str]:
        found: list[str] = []
        quoted = _QUOTED_DRIVE_PATH.findall(text)
        # Read quoted paths whole, so "C:\My Folder" is not cut at the space.
        unquoted = _DRIVE_PATH.findall(_QUOTED_DRIVE_PATH.sub(" ", text))
        for match in [*quoted, *unquoted]:
            path = match.rstrip(".")
            if not self.allows(path):
                found.append(path)
        found.extend(_UNC_PATH.findall(text))
        found.extend(f"%{name}%" for name in _USER_FOLDERS.findall(text))
        for drive in _DRIVE_CHANGE.findall(text):
            if _norm(drive) != _norm(self.path.drive):
                found.append(drive)
        if _PARENT_SEGMENT.search(text):
            found.append("..")
        if _CD_ROOT.search(text):
            found.append("\\")
        # Relative mentions of Jarvis's own files, e.g. "type data\credentials.json".
        for protected in self.protected_inside():
            relative = os.path.relpath(protected, self.path)
            pattern = r"(?<![\w.-])" + r"[\\/]".join(re.escape(part) for part in Path(relative).parts)
            if re.search(pattern + r"(?![\w-])", text, re.IGNORECASE):
                found.append(relative)
        return list(dict.fromkeys(found))

    def grant_folders(self, paths: Iterable[str]) -> list[Path]:
        """Folders to open for an approved outside call: each path's nearest existing folder."""
        folders: list[Path] = []
        for value in paths:
            path = _resolve(self.absolute(value))
            while not path.is_dir() and path.parent != path:
                path = path.parent
            if path.is_dir() and all(_norm(path) != _norm(f) for f in folders):
                folders.append(path)
        return folders


workspace = Workspace()
