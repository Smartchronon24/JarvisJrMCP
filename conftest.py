"""Tests must never reach a paid API or the user's real data, even when run from a folder with real keys."""

import pytest

from app.bookkeeping.service import bookkeeping_service
from app.llm import credentials
from app.workspace import workspace


@pytest.fixture(autouse=True)
def _no_real_api_keys(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in ("OPENAI", "OPENROUTER", "GEMINI", "ANTHROPIC"):
        monkeypatch.delenv(f"{name}_API_KEY", raising=False)
    monkeypatch.setattr(credentials, "CREDENTIALS_FILE", tmp_path / "no_credentials.json")
    monkeypatch.setenv("JARVIS_MCP_POLICY", str(tmp_path / "mcp_policy.json"))
    monkeypatch.setenv("JARVIS_MCP_SERVERS_FILE", str(tmp_path / "mcp_servers.json"))


@pytest.fixture(autouse=True)
def _no_real_user_data(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Agents built in tests clear and write chat history and usage records.

    Without this they used data/jarvis_state.db and data/bookkeeping/usage.db:
    every run wiped the real chat and added fake model calls to the Usage page.
    """
    monkeypatch.setenv("JARVIS_STATE_DB", str(tmp_path / "jarvis_state.db"))
    # The service sets up a database on first use, so the real one is never opened.
    monkeypatch.setattr(bookkeeping_service, "db_path", tmp_path / "usage.db")
    # Changing the workspace in a test must not change the user's real one.
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    monkeypatch.setattr(workspace, "state_file", tmp_path / "workspace.json")
    monkeypatch.setattr(workspace, "path", workspace_dir.resolve())
    monkeypatch.setattr(workspace, "recent", [])
