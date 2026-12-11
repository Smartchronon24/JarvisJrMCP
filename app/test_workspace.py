"""The workspace folder: validation, path checks, and approval for calls outside it."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agents.ollama_agent import JarvisAgent
from app.workspace import Workspace, workspace


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "work space"
    root.mkdir()
    w = Workspace(state_file=tmp_path / "workspace.json")
    w.set(str(root))
    return w, root


def test_set_rejects_bad_folders(ws, tmp_path):
    w, _ = ws
    (tmp_path / "file.txt").write_text("x")
    for bad, message in [
        ("", "Choose a folder"),
        ("relative/folder", "full path"),
        (str(tmp_path / "missing"), "does not exist"),
        (str(tmp_path / "file.txt"), "is a file"),
        ("C:\\", "too broad"),
    ]:
        with pytest.raises(ValueError, match=message):
            w.set(bad)


def test_set_saves_and_remembers_recent(ws, tmp_path):
    w, root = ws
    other = tmp_path / "other"
    other.mkdir()
    w.set(f'"{other}"')  # pasted with quotes, as Explorer's "Copy as path" gives
    saved = json.loads((tmp_path / "workspace.json").read_text())
    assert saved["path"] == str(other.resolve())
    assert str(root.resolve()) in w.info()["recent"]
    assert Workspace(state_file=tmp_path / "workspace.json").path == other.resolve()


def test_filesystem_paths(ws, tmp_path):
    w, root = ws
    args = w.normalize_arguments("filesystem", {"path": "notes/a.txt", "paths": ["b.txt", str(tmp_path / "x")]})
    assert args["path"] == str(root / "notes/a.txt")
    assert w.outside_paths("filesystem", "read_multiple_files", args) == [str(tmp_path / "x")]
    assert w.outside_paths("filesystem", "read_text_file", {"path": str(root / ".." / "escape.txt")})
    assert w.outside_paths("filesystem", "move_file", {
        "source": str(root / "a.txt"), "destination": str(root / "b.txt")}) == []
    # Other servers' relative file names live in their own folders, not the workspace.
    assert w.outside_paths("playwright", "browser_take_screenshot", {"filename": "shot.png"}) == []
    assert w.outside_paths("whatsapp", "send_file", {"media_path": str(tmp_path / "secret.pdf")})


@pytest.mark.parametrize("command, outside", [
    ("echo hello", False),
    ("dir", False),
    ("python script.py", False),
    ("type C:\\Windows\\win.ini", True),
    ("cd ..", True),
    ("dir %USERPROFILE%\\Documents", True),
    ("cd /d D:", True),
    ("cd \\", True),
    ("copy a.txt \\\\server\\share\\a.txt", True),
])
def test_terminal_commands(ws, command, outside):
    w, _ = ws
    assert bool(w.outside_paths("terminal", "type", {"text": command})) is outside


def test_terminal_paths_inside_the_workspace_are_fine(ws):
    w, root = ws
    assert w.outside_paths("terminal", "type", {"text": f'dir "{root}\\sub folder"'}) == []
    # Only type sends text to the shell.
    assert w.outside_paths("terminal", "getContent", {}) == []


def test_grant_folders_use_nearest_existing_folder(ws, tmp_path):
    w, _ = ws
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_text("x")
    assert w.grant_folders([str(outside / "f.txt"), str(outside / "new" / "deep" / "g.txt")]) == [outside.resolve()]


def _approval_host(mode):
    host = SimpleNamespace(
        tool_approval_mode=mode,
        _cancel_requested=False,
        _pending_approvals={},
        tool_approval_timeout=0.05,
        messages=[],
    )
    host._append_message = host.messages.append
    return host


def _run_approval(host, outside):
    outcome: dict = {}

    async def collect():
        return [e async for e in JarvisAgent._approve_tool_call(
            host, "exec-1", "worker", "filesystem", "read_text_file", {"path": "x"}, outcome, outside)]

    return asyncio.run(collect()), outcome


def test_auto_mode_still_asks_for_calls_outside_the_workspace(tmp_path):
    events, outcome = _run_approval(_approval_host("auto"), [str(tmp_path / "x")])
    assert events[0]["type"] == "tool_approval_required"
    assert events[0]["outside_workspace"] == [str(tmp_path / "x")]
    assert events[0]["workspace"] == str(workspace.path)
    assert outcome["decision"] == "timed_out"


def test_auto_mode_runs_calls_inside_the_workspace_without_asking():
    events, outcome = _run_approval(_approval_host("auto"), [])
    assert events == []
    assert outcome == {"approved": True, "decision": "auto"}


def test_denied_outside_call_tells_the_model_why(tmp_path):
    host = _approval_host("manual")
    _run_approval(host, [str(tmp_path / "x")])
    assert "outside the workspace" in host.messages[-1]["content"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A fake Jarvis folder with its own secrets, so the real ones are never touched."""
    import app.workspace as module

    base = tmp_path / "jarvis"
    data = base / "data"
    (data / "FilesystemMCP").mkdir(parents=True)
    (data / "credentials.json").write_text("{}")
    (base / ".env").write_text("KEY=x")
    store = base / "whatsapp-mcp" / "whatsapp-bridge" / "store"
    store.mkdir(parents=True)
    monkeypatch.setattr(module, "PROTECTED_PATHS", (data, base / ".env", store))
    w = Workspace(state_file=tmp_path / "ws.json")
    return w, base


def test_jarvis_secrets_ask_even_inside_the_workspace(project):
    w, base = project
    w.set(str(base))  # the whole project as the workspace
    assert w.outside_paths("filesystem", "read_text_file", {"path": "data/credentials.json"})
    assert w.outside_paths("filesystem", "read_text_file", {"path": ".env"})
    assert w.outside_paths("filesystem", "list_directory", {"path": "whatsapp-mcp/whatsapp-bridge/store"})
    assert w.outside_paths("filesystem", "read_text_file", {"path": "README.md"}) == []
    assert w.outside_paths("terminal", "type", {"text": "type data\\credentials.json"}) == ["data"]
    assert w.outside_paths("terminal", "type", {"text": "type .env"}) == [".env"]
    assert w.outside_paths("terminal", "type", {"text": "echo metadata"}) == []
    assert len(w.info()["protected"]) == 3


def test_workspace_inside_a_protected_folder_is_the_users_choice(project):
    w, base = project
    w.set(str(base / "data" / "FilesystemMCP"))  # the default, inside data/
    assert w.outside_paths("filesystem", "write_file", {"path": "notes.txt"}) == []
    assert w.outside_paths("filesystem", "read_text_file", {"path": str(base / "data" / "credentials.json")})
    assert w.info()["protected"] == []


def test_protected_folder_itself_cannot_be_the_workspace(project):
    w, base = project
    with pytest.raises(ValueError, match="keys and data"):
        w.set(str(base / "data"))


def test_missing_saved_workspace_falls_back_to_default(tmp_path):
    state = tmp_path / "ws.json"
    state.write_text(json.dumps({"path": str(tmp_path / "deleted"), "recent": []}))
    w = Workspace(state_file=state)
    assert w.info()["exists"]
    assert w.path != tmp_path / "deleted"


def test_workspace_removed_while_running_is_reported(ws):
    w, root = ws
    root.rmdir()
    assert w.info()["exists"] is False


def test_odd_arguments_are_ignored(ws):
    w, _ = ws
    assert w.outside_paths("filesystem", "read_text_file", "not a dict") == []
    assert w.normalize_arguments("filesystem", None) is None
    assert w.outside_paths("filesystem", "read_multiple_files", {"paths": [None, 3, ""]}) == []
    assert w.outside_paths("terminal", "type", {"text": None}) == []
    # A home-folder shortcut points outside.
    assert w.outside_paths("filesystem", "read_text_file", {"path": "~/secret.txt"})


def _terminal_agent(screen_text):
    calls = []

    class FakeTerminal:
        async def call_tool(self, name, args):
            calls.append((name, args))
            return SimpleNamespace(content=[SimpleNamespace(text=screen_text)])

    host = SimpleNamespace(sessions={"terminal": FakeTerminal()})
    return host, calls


@pytest.mark.parametrize("screen, result, escape", [
    ("(empty terminal)", "moved", False),
    ("\u26a1 mcp C:\\old>\n\n", "moved", False),
    ("\u26a1 mcp C:\\old>echo half typed", "moved", True),
    ("Reply from 127.0.0.1: bytes=32 time<1ms TTL=128", "busy", False),
])
def test_terminal_moves_only_when_at_its_prompt(tmp_path, screen, result, escape):
    host, calls = _terminal_agent(screen)
    assert asyncio.run(JarvisAgent._move_terminal(host, tmp_path)) == result
    assert (("sendKey", {"key": "Escape"}) in calls) is escape
    assert any(name == "type" and "cd /d" in args["text"] for name, args in calls) is (result == "moved")


def test_terminal_absent_is_unavailable(tmp_path):
    host = SimpleNamespace(sessions={})
    assert asyncio.run(JarvisAgent._move_terminal(host, tmp_path)) == "unavailable"
