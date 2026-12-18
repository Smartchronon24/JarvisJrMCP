"""Servers that come with the package and only need setting up.

Setting one up adds an ordinary server, so it is confirmed, switched and removed like any
other. WhatsApp also needs its bridge: a program that stays linked to the user's account.
It and everything it stores live beside the servers file, never inside the package.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

_WHATSAPP = Path(__file__).resolve().parent / "vendor" / "whatsapp"
# Not the bridge's usual 8080, which other programs often hold.
BRIDGE_PORT = 8790
OBSIDIAN_URL = "https://127.0.0.1:27124/mcp/"

PRESETS: dict[str, dict[str, Any]] = {
    "obsidian": {
        "title": "Obsidian",
        "description": "Read and write your Obsidian notes.",
        "steps": [
            "In Obsidian, open Settings, then Community plugins, and enable \"Local REST API\".",
            "Copy the API key from the plugin's settings and paste it below.",
            "Keep Obsidian open while you use these tools.",
        ],
        "fields": [{"id": "key", "label": "Local REST API key"}],
    },
    "whatsapp": {
        "title": "WhatsApp",
        "description": "Search and send your WhatsApp messages.",
        "steps": [
            "Press Add. Then press Start bridge on the WhatsApp card.",
            "A window opens with a QR code. On your phone: WhatsApp, Linked devices, Link a device, and scan it.",
            "Leave that window open while you use WhatsApp. Messages are stored on this computer only.",
        ],
        "fields": [],
    },
}


def bridge_program() -> Path | None:
    program = _WHATSAPP / "bin" / "whatsapp-bridge.exe"
    return program if program.is_file() else None


def unavailable(name: str) -> str | None:
    """Why this preset can't be used here, or None."""
    if name != "whatsapp":
        return None
    if sys.platform != "win32":
        return "The WhatsApp bridge included here runs on Windows only."
    if bridge_program() is None:
        return "This copy of the package was built without the WhatsApp bridge."
    return None


def server_config(name: str, values: dict[str, Any], config_file: Path) -> dict[str, Any]:
    """The mcpServers entry for a preset."""
    preset = PRESETS.get(name)
    if preset is None:
        raise ValueError("There is no such built-in server.")
    if problem := unavailable(name):
        raise ValueError(problem)
    if name == "obsidian":
        key = str(values.get("key") or "").strip().removeprefix("Bearer ").strip()
        if not key or any(char.isspace() for char in key):
            raise ValueError("Paste the API key from the Local REST API plugin.")
        config: dict[str, Any] = {"type": "http", "url": OBSIDIAN_URL, "headers": {"Authorization": f"Bearer {key}"}}
    else:
        store = bridge_folder(config_file) / "store"
        config = {
            "command": sys.executable,
            "args": [str(_WHATSAPP / "main.py")],
            "env": {
                "WHATSAPP_DB_PATH": str(store / "messages.db"),
                "WHATSMEOW_DB_PATH": str(store / "whatsapp.db"),
                "WHATSAPP_API_URL": f"http://localhost:{BRIDGE_PORT}/api",
            },
        }
    return {**config, "description": preset["description"], "coding_agents": True}


def bridge_folder(config_file: Path) -> Path:
    return Path(config_file).resolve().parent / "whatsapp"


def bridge_running() -> bool:
    # Trying to take the port answers at once; connecting to a closed one is slow on Windows.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", BRIDGE_PORT))
        except OSError:
            return True
    return False


def _alive(pid: int, image: str) -> bool:
    """Whether that process is still the one started here, as numbers are used again."""
    import ctypes

    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code, size = ctypes.c_ulong(), ctypes.c_ulong(1024)
        name = ctypes.create_unicode_buffer(1024)
        kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        kernel.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, name, ctypes.byref(size))
        return code.value == 259 and Path(name.value).name.lower() == image.lower()  # 259: still active
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def _started(folder: Path) -> tuple[int, str] | None:
    """The bridge process last started here, if it still runs."""
    if sys.platform != "win32":
        return None
    try:
        number, image = (folder / "bridge.pid").read_text(encoding="utf-8").split("\n")[:2]
        pid = int(number)
    except (OSError, ValueError):
        return None
    return (pid, image) if _alive(pid, image) else None


def bridge_status(config_file: Path) -> dict[str, Any]:
    """state is running, scan (with the QR code's text), starting or stopped."""
    folder = bridge_folder(config_file)
    started = _started(folder)
    status: dict[str, Any] = {"state": "stopped", "qr": None, "detail": None, "can_stop": started is not None}
    try:
        log = (folder / "bridge.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        log = ""
    if bridge_running():
        status["state"] = "running"
    elif started:
        status["state"] = "starting"
        # The bridge prints the code once, between these two lines.
        _, shown, rest = log.partition("Scan this QR code with your WhatsApp app:")
        code, waiting, _ = rest.partition("Waiting for QR code scan")
        if shown and waiting:
            status.update(state="scan", qr=code.strip("\r\n"))
    else:
        errors = [line for line in log.splitlines() if "ERROR]" in line]
        status["detail"] = errors[-1][-200:] if errors else None
    return status


def start_bridge(config_file: Path, silent: bool = True) -> None:
    """Start the bridge, in the background or in a window of its own where its QR code shows."""
    if problem := unavailable("whatsapp"):
        raise ValueError(problem)
    folder = bridge_folder(config_file)
    if bridge_running() or _started(folder):
        return
    folder.mkdir(parents=True, exist_ok=True)
    # No webhook: nothing here listens for one, and each message would log an error.
    env = {**os.environ, "WHATSAPP_BRIDGE_PORT": str(BRIDGE_PORT), "WEBHOOK_ENABLED": "false"}
    if silent:
        command = [str(bridge_program())]
        # A hidden console of its own, so closing the dashboard's terminal leaves it running.
        with open(folder / "bridge.log", "wb") as log:  # holds only the latest run
            process = subprocess.Popen(
                command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
    else:
        (folder / "bridge.log").unlink(missing_ok=True)
        # The window stays open after the bridge stops, so its reason can be read.
        wrapper = "import subprocess, sys; subprocess.run([sys.argv[1]]); input('The bridge stopped. Press Enter to close.')"
        command = [sys.executable, "-c", wrapper, str(bridge_program())]
        process = subprocess.Popen(command, cwd=folder, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    (folder / "bridge.pid").write_text(f"{process.pid}\n{Path(command[0]).name}\n", encoding="utf-8")


def stop_bridge(config_file: Path) -> None:
    folder = bridge_folder(config_file)
    if started := _started(folder):
        subprocess.run(
            ["taskkill", "/PID", str(started[0]), "/T", "/F"], capture_output=True, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    (folder / "bridge.pid").unlink(missing_ok=True)
