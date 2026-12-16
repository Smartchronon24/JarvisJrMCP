"""The servers the user added, and which of those definitions the user has confirmed."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

from jarvismcp.hub.spec import ServerSpec, SpecError, parse_spec


class ConfigStore:
    """A standard ``mcpServers`` JSON file, plus a file of confirmed fingerprints.

    An entry added or edited by hand has no matching fingerprint, so it is never
    started until the user confirms it.
    """

    def __init__(self, path: Path | str, *, reserved: Iterable[str] = ()) -> None:
        self.path = Path(path)
        self.approved_path = self.path.with_name(f"{self.path.stem}.approved.json")
        self.reserved = frozenset(reserved)

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            text = path.read_text(encoding="utf-8-sig")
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
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temporary, path)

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
