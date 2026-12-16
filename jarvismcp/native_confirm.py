"""A yes/no question outside the browser, on the computer running Jarvis.

Jarvis's browser tool can click anything on Jarvis's own web page, so a page button
can't prove that the user agreed to run a new program. This is not a sandbox:
software already able to control the desktop could still click it.
"""

from __future__ import annotations

import sys

TITLE = "Jarvis: confirm MCP change"
TOOL_CALL_TITLE = "JarvisMCP: allow this tool call?"
TIMEOUT_SECONDS = 120

_YES_NO = 0x4
_WARNING_ICON = 0x30
_DEFAULT_IS_NO = 0x100
_FOREGROUND = 0x10000
# MB_TOPMOST alone left the window behind the browser when asked by a background
# process such as this server. MB_SYSTEMMODAL puts it on top and blocks nothing else.
_SYSTEM_MODAL = 0x1000
_YES = 6


def ask(text: str, title: str = TITLE) -> bool:
    """Blocking. False for No, no answer in time, or no way to ask."""
    if sys.platform != "win32":
        print("[MCP] Confirmation windows are only implemented for Windows, so this was declined.")
        return False
    import ctypes

    answer = ctypes.windll.user32.MessageBoxTimeoutW(
        None,
        text,
        title,
        _YES_NO | _WARNING_ICON | _DEFAULT_IS_NO | _FOREGROUND | _SYSTEM_MODAL,
        0,
        TIMEOUT_SECONDS * 1000,
    )
    return answer == _YES
