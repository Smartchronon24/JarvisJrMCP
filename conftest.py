"""Tests must never reach a paid API, even when run from a folder with real keys."""

import pytest

from app.llm import credentials


@pytest.fixture(autouse=True)
def _no_real_api_keys(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in ("OPENAI", "OPENROUTER", "GEMINI", "ANTHROPIC"):
        monkeypatch.delenv(f"{name}_API_KEY", raising=False)
    monkeypatch.setattr(credentials, "CREDENTIALS_FILE", tmp_path / "no_credentials.json")
    monkeypatch.setenv("JARVIS_MCP_POLICY", str(tmp_path / "mcp_policy.json"))
