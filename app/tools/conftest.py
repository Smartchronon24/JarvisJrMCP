"""Keep app.tools tests offline even when a local Ollama is running."""

import pytest

from jarvismcp.retrieval import semantic


class _OfflineOllamaClient:
    def __init__(self, *args, **kwargs):
        pass

    def embed(self, *args, **kwargs):
        raise ConnectionError("Ollama is disabled in unit tests.")


@pytest.fixture(autouse=True)
def _offline_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ollama.Client", _OfflineOllamaClient)
    semantic._embedding_outages.clear()
    yield
    semantic._embedding_outages.clear()
