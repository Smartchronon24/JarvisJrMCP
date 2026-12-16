"""Which servers are switched off: a JSON file ``{"disabled": ["server", ...]}``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from jarvismcp.hub import files


class Switches:
    """No file means everything is on. A file that can't be understood never switches one on.

    While it can't be understood the last known switches apply, and if there are none,
    everything is off.
    """

    def __init__(self, path: Path | str | None) -> None:
        self.path = Path(path) if path is not None else None
        self.error: str | None = None
        self._last: frozenset[str] | None = None

    def _read(self) -> frozenset[str] | None:
        if self.path is None:
            return frozenset()
        try:
            data = json.loads(files.read_text(self.path))
            names = data["disabled"] if data != {} else []
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                raise ValueError("disabled must be a list of names")
            self._last = frozenset(names)
        except FileNotFoundError:
            self._last = frozenset()
        except (OSError, ValueError, KeyError, TypeError):
            effect = "every server is off" if self._last is None else "the last known switches apply"
            self.error = f"The switch file {self.path.name} can't be read, so {effect}."
            return self._last
        self.error = None
        return self._last

    def is_on(self, name: str) -> bool:
        off = self._read()
        return off is not None and name not in off

    def disabled(self, known: Iterable[str]) -> set[str]:
        """``known`` is every server there is, for when all of them have to be off."""
        off = self._read()
        return set(known if off is None else off)

    def set(self, name: str, on: bool, known: Iterable[str]) -> None:
        if self.path is None:
            raise ValueError("There is no switch file.")
        off = self.disabled(known)
        (off.discard if on else off.add)(name)
        files.write_json(self.path, {"disabled": sorted(off)})
        self._last, self.error = frozenset(off), None
