"""Deciding whether a tool only reads. Used where no harness-independent approval exists."""

from __future__ import annotations

import re
from typing import AbstractSet, Any, Mapping

# For servers without a list of their own: the name must start or end with a reading verb
# (get_pod, pods_list) and contain no writing one. Anything unclear is not a read.
_READ_FIRST = frozenset("get list read search find describe show view lookup".split())
_READ_LAST = frozenset("get list search".split())
_WRITE = frozenset(
    """add append apply approve archive book buy call cancel clear close commit copy create delete deploy
    destroy disable download drop edit empty enable evict exec execute forward grant insert install invite
    kill mark merge modify move order pay post publish purge push put remove rename replace reply reset
    restart revoke rollback run save scale sell send set share start stop submit sync transfer trigger
    uninstall update upload write""".split()
)


def _words(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return re.findall(r"[a-z0-9]+", spaced.lower())


def is_read_only(
    server: str,
    tool: str,
    arguments: Mapping[str, Any],
    known: Mapping[str, AbstractSet[str]] | None = None,
) -> bool:
    """``known`` lists, per server, the tools that only read. It overrides the name check."""
    if known and server in known:
        if server == "playwright" and arguments.get("filename"):
            return False  # these tools save their output when given a file name
        return tool in known[server]
    words = _words(tool)
    if not words or _WRITE.intersection(words):
        return False
    return words[0] in _READ_FIRST or words[-1] in _READ_LAST
