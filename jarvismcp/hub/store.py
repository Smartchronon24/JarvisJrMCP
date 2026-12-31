"""The servers the user added, and which of those definitions the user has confirmed."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Iterable

from jarvismcp.hub import files
from jarvismcp.hub.spec import ServerSpec, SpecError, parse_spec


class ConfigStore:
    """A standard ``mcpServers`` JSON file, plus a file of confirmed fingerprints.

    An entry added or edited by hand has no matching fingerprint, so it is never
    started until the user confirms it.

    Two more files beside it let separate processes agree: the names that can't be
    added, and which servers the running sessions have to restart.
    """

    def __init__(self, path: Path | str, *, reserved: Iterable[str] = ()) -> None:
        self.path = Path(path)
        self.approved_path = self.path.with_name(f"{self.path.stem}.approved.json")
        self.reserved_path = self.path.with_name(f"{self.path.stem}.reserved.json")
        self.restart_path = self.path.with_name(f"{self.path.stem}.restart.json")
        self.reserved = frozenset(reserved) | self._declared()

    def _declared(self) -> frozenset[str]:
        try:
            names = self._read(self.reserved_path).get("names", [])
            return frozenset(name for name in names if isinstance(name, str))
        except (SpecError, TypeError):
            return frozenset()

    def declare_reserved(self, names: Iterable[str]) -> None:
        """The program with built-in servers says so, for whoever adds to the same file."""
        wanted = frozenset(names)
        try:
            if wanted != self._declared():
                self._write(self.reserved_path, {"names": sorted(wanted)})
        except OSError:
            pass  # it still refuses these names itself

    def restarts(self) -> dict[str, str] | None:
        """A mark per server that changes when it has to be restarted. None: can't tell now."""
        try:
            return self._read(self.restart_path)
        except SpecError:
            return None

    def request_restart(self, names: Iterable[str]) -> None:
        """For servers whose code may have changed, which listing their tools can't show."""
        names = list(names)
        if names:
            mark = uuid.uuid4().hex
            self._write(self.restart_path, {**(self.restarts() or {}), **dict.fromkeys(names, mark)})

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            text = files.read_text(path)
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError) as exc:
            raise SpecError(f"Could not read {path.name}: {exc}") from exc
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SpecError(f"{path.name} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise SpecError(f"{path.name} must contain a JSON object.")
        return data

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        files.write_json(path, data)

    def _document(self) -> dict:
        document = self._read(self.path)
        if not isinstance(document.setdefault("mcpServers", {}), dict):
            raise SpecError(f'"mcpServers" in {self.path.name} must be an object.')
        return document

    def load(self) -> tuple[dict[str, ServerSpec], dict[str, str]]:
        """Return the valid servers and, separately, the error for each invalid one."""
        specs: dict[str, ServerSpec] = {}
        errors: dict[str, str] = {}
        for name, config in self._document()["mcpServers"].items():
            try:
                specs[name] = parse_spec(name, config, reserved=self.reserved)
            except SpecError as exc:
                errors[name] = str(exc)
        return specs, errors

    def __contains__(self, name: object) -> bool:
        return name in self._document()["mcpServers"]

    def is_approved(self, spec: ServerSpec) -> bool:
        try:
            return self._read(self.approved_path).get(spec.name) == spec.fingerprint
        except SpecError:
            return False

    def approve(self, spec: ServerSpec) -> None:
        try:
            approved = self._read(self.approved_path)
        except SpecError:
            approved = {}  # unreadable: the other servers simply ask again
        approved[spec.name] = spec.fingerprint
        self._write(self.approved_path, approved)

    def save(self, spec: ServerSpec) -> None:
        document = self._document()
        document["mcpServers"][spec.name] = spec.to_config()
        self._write(self.path, document)
        self.approve(spec)

    def replace(self, spec: ServerSpec) -> None:
        """Write a changed definition without confirming it, so it is asked about before it runs."""
        document = self._document()
        document["mcpServers"][spec.name] = spec.to_config()
        self._write(self.path, document)

    def delete(self, name: str) -> None:
        document = self._document()
        document["mcpServers"].pop(name, None)
        self._write(self.path, document)
        try:
            approved = self._read(self.approved_path)
        except SpecError:
            return
        if approved.pop(name, None) is not None:
            self._write(self.approved_path, approved)
