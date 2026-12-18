"""The tool calls harnesses made, in a small SQLite file beside the servers file."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jarvismcp.redact import redact_mapping

logger = logging.getLogger("jarvismcp.calllog")

_FIELDS = (
    "timestamp", "server", "tool", "arguments", "approval", "outcome",
    "error_type", "detail", "result_chars", "duration_ms",
)
_TABLE = f"CREATE TABLE IF NOT EXISTS tool_calls (id INTEGER PRIMARY KEY, {', '.join(_FIELDS)})"


class CallLog:
    """Recording must never break the call it describes, so errors are only logged.

    Argument values named like credentials are redacted. The start of each result is
    stored as text, so the file can hold private content.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @staticmethod
    def beside(servers_file: Path | str) -> Path:
        servers_file = Path(servers_file)
        return servers_file.with_name(f"{servers_file.stem}.calls.db")

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute(_TABLE)
        return connection

    def record(self, call: dict[str, Any]) -> None:
        arguments = call.get("arguments")
        if isinstance(arguments, dict):
            arguments = redact_mapping(arguments)
        row = {
            **call,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "arguments": json.dumps(arguments, ensure_ascii=False, default=str)[:2000],
            "detail": str(call.get("detail") or "")[:1000],
        }
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    f"INSERT INTO tool_calls ({', '.join(_FIELDS)}) VALUES ({', '.join('?' * len(_FIELDS))})",
                    [row.get(name) for name in _FIELDS],
                )
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Could not record the tool call: %s", exc)

    def calls(self, limit: int = 500) -> list[dict[str, Any]]:
        """Newest first."""
        if not self.path.exists():
            return []
        try:
            with closing(self._connect()) as connection:
                rows = connection.execute("SELECT * FROM tool_calls ORDER BY id DESC LIMIT ?", (limit,))
                return [dict(row) for row in rows]
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Could not read the call log: %s", exc)
            return []
