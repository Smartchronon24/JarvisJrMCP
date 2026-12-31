"""Find MCP servers a person already set up in their harnesses, so they can bring them in.

Only reads. A harness's settings file is never changed here, and a file that can't be
understood is skipped. The list shown on the page hides every setting value: the settings
themselves are given out only for the one server the user chose.
"""

from __future__ import annotations

from typing import Any

from jarvismcp.dashboard.connect import NAME, Connector
from jarvismcp.hub import SpecError, files
from jarvismcp.hub.paste import describe_entry, is_server, load_settings
from jarvismcp.hub.spec import SECRET_NAME


def _entries(connector: Connector) -> list[tuple[str, str, str, dict]]:
    """(harness id, harness name, server name, raw settings) for every server found."""
    found = []
    for harness in connector.harnesses.values():
        try:
            data = load_settings(files.read_text(harness.path))
        except (OSError, SpecError):
            continue
        if not isinstance(data, dict):
            continue
        sections = [data.get(harness.section)]
        if harness.id == "claude":  # Claude Code also keeps servers per project
            sections += [project.get(harness.section) for project in (data.get("projects") or {}).values()
                         if isinstance(project, dict)]
        seen: set[str] = set()
        for section in sections:
            if not isinstance(section, dict):
                continue
            for name, raw in section.items():
                if name != NAME and name not in seen and is_server(raw):
                    seen.add(name)
                    found.append((harness.id, harness.name, name, raw))
    return found


def _summary(config: dict[str, Any]) -> str:
    """What the server runs or connects to, with anything that looks like a key hidden."""
    if config.get("url"):
        return str(config["url"]).split("?")[0]
    words, hide = [str(config.get("command", ""))], False
    for arg in config.get("args", []):
        arg = str(arg)
        name, equals, _ = arg.partition("=")
        if hide or (equals and SECRET_NAME.search(name)):
            words.append(f"{name}=…" if equals else "…")
            hide = False
        else:
            words.append(arg)
            hide = bool(arg.startswith("-") and SECRET_NAME.search(arg) and not equals)
    return " ".join(words)[:160]


def _identity(config: dict[str, Any]) -> tuple:
    return (config.get("url") or "", config.get("command") or "", tuple(config.get("args") or ()))


def candidates(connector: Connector, existing: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Servers worth offering. ``existing`` maps the names JarvisMCP already has to their settings."""
    taken = {_identity(config) for config in existing.values()}
    result = []
    for harness_id, harness_name, name, raw in _entries(connector):
        try:
            item = describe_entry(name, raw)
        except (SpecError, ValueError, TypeError):
            continue
        result.append({
            "id": f"{harness_id}:{name}",
            "from": harness_name,
            "name": item["name"],
            "summary": _summary(item["config"]),
            "placeholders": item["placeholders"],
            "problem": item["problem"],
            "added": item["name"] in existing or _identity(item["config"]) in taken,
        })
    return result


def one(connector: Connector, choice: str) -> dict[str, Any] | None:
    """The full definition of one server from ``candidates``, or None if it has gone."""
    for harness_id, _, name, raw in _entries(connector):
        if f"{harness_id}:{name}" == choice:
            return describe_entry(name, raw)
    return None
