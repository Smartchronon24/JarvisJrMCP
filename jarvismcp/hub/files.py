"""State files that several processes read while one of them writes."""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from pathlib import Path
from typing import Any

# Windows refuses to replace a file while another process reads it, and the reverse.
_ATTEMPTS = 120


def _pause() -> None:
    time.sleep(random.uniform(0.002, 0.03))  # uneven, so retries don't keep colliding


def read_text(path: Path) -> str:
    """As Windows editors save it: UTF-8 with or without a BOM, or UTF-16."""
    for attempt in range(_ATTEMPTS):
        try:
            data = path.read_bytes()
            break
        except PermissionError:
            if attempt == _ATTEMPTS - 1:
                raise
            _pause()
    return data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")


def write_json(path: Path, data: Any) -> None:
    """All or nothing: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        for attempt in range(_ATTEMPTS):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == _ATTEMPTS - 1:
                    raise
                _pause()
    finally:
        temporary.unlink(missing_ok=True)
