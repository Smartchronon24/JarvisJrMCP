"""Embeddings of tool profiles kept on disk, so a new session only embeds new or changed tools.

Searches are never stored. The cache only saves time: if it can't be used, tools are embedded
as without it.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from array import array
from contextlib import closing
from pathlib import Path
from typing import Sequence

from jarvismcp.retrieval.semantic import ToolEmbedder

logger = logging.getLogger("jarvismcp.cache")

_TABLE = "CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, vector BLOB NOT NULL)"


class CachedEmbedder(ToolEmbedder):
    def __init__(self, inner: ToolEmbedder, path: Path | str) -> None:
        self.inner = inner
        self.model_name = inner.model_name
        self.path = Path(path)

    @staticmethod
    def beside(servers_file: Path | str) -> Path:
        servers_file = Path(servers_file)
        return servers_file.with_name(f"{servers_file.stem}.embeddings.db")

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model_name}\0{text}".encode("utf-8")).hexdigest()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute(_TABLE)
        return connection

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [self._key(text) for text in texts]
        found: dict[str, list[float]] = {}
        try:
            with closing(self._connect()) as connection:
                for key in keys:
                    row = connection.execute("SELECT vector FROM vectors WHERE key = ?", (key,)).fetchone()
                    if row:
                        found[key] = array("f", row[0]).tolist()
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("The embedding cache can't be read: %s", exc)
            found = {}

        missing = {key: text for key, text in zip(keys, texts) if key not in found}
        if missing:
            made = dict(zip(missing, self.inner.embed_documents(list(missing.values()))))
            found.update(made)
            try:
                with closing(self._connect()) as connection, connection:
                    connection.executemany(
                        "INSERT OR REPLACE INTO vectors VALUES (?, ?)",
                        [(key, array("f", vector).tobytes()) for key, vector in made.items()],
                    )
            except (sqlite3.Error, OSError) as exc:
                logger.warning("The embedding cache can't be written: %s", exc)
        return [found[key] for key in keys]

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(text)

    def retry_now(self) -> None:
        retry = getattr(self.inner, "retry_now", None)
        if retry is not None:
            retry()
