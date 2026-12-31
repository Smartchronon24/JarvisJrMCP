"""Start the WhatsApp bridge next to Jarvis and report whether it actually works.

The bridge is a separate Go program (whatsapp-mcp/whatsapp-bridge). The WhatsApp
MCP server can read contacts from its local database without it, but sending
and live history need the bridge's REST API on 127.0.0.1:8080. The bridge only
opens that port once it has connected to WhatsApp, so "the process is running"
is not enough: this module watches both the process and the port, and keeps the
last meaningful thing the bridge said so the user can see why it is down.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = ROOT / "whatsapp-mcp" / "whatsapp-bridge"
BRIDGE_EXE_NAMES = ("whatsapp-bridge.exe", "whatsapp-client.exe", "whatsapp-bridge", "whatsapp-client")
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = int(os.environ.get("WHATSAPP_BRIDGE_PORT", "8080"))
# Pairing by QR code can take a while; the port opens only after it succeeds.
READY_TIMEOUT_SECONDS = 20

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LOCK = threading.Lock()
_process: subprocess.Popen | None = None
_state = {"state": "not_started", "detail": "", "exe": None}

# Bridge messages worth showing the user, with what they mean.
_PROBLEMS = (
    ("client outdated", "WhatsApp rejected the bridge as outdated. Rebuild it with the latest whatsmeow."),
    ("logged out", "The WhatsApp session was logged out. Scan the QR code to link the account again."),
    ("timeout waiting for qr code scan", "The QR code was not scanned in time. Restart Jarvis to get a new one."),
    ("connection failure", "WhatsApp refused the connection."),
    ("rest api server error", "The bridge could not open its port (is another bridge already running?)."),
    ("failed to connect", "The bridge could not connect to WhatsApp."),
)


def _set(state: str, detail: str = "") -> None:
    with _LOCK:
        _state["state"] = state
        _state["detail"] = detail


def find_executable() -> Path | None:
    for name in BRIDGE_EXE_NAMES:
        candidate = BRIDGE_DIR / name
        if candidate.is_file():
            return candidate
    return None


def port_open(timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def status() -> dict:
    """Current bridge state for /api/status: running, starting, needs_qr, stopped, failed..."""
    with _LOCK:
        current = dict(_state)
    alive = _process is not None and _process.poll() is None
    if port_open():
        # Also covers a bridge the user started by hand.
        return {**current, "state": "running", "detail": "", "port": BRIDGE_PORT}
    if current["state"] == "running":
        current["state"] = "stopped" if not alive else "unreachable"
        current["detail"] = current["detail"] or f"Nothing is answering on port {BRIDGE_PORT}."
    elif current["state"] == "not_started":
        current["detail"] = current["detail"] or "The bridge was not started by Jarvis."
    return {**current, "port": BRIDGE_PORT}


def _print(line: str) -> None:
    print(f"  [WhatsApp Bridge] {line}", flush=True)


def _read_output(pipe) -> None:
    showing_qr = False
    for raw_line in iter(pipe.readline, ""):
        line = _ANSI.sub("", raw_line.rstrip("\r\n"))
        lower = line.lower()
        if "scan this qr code" in lower:
            showing_qr = True
            _set("needs_qr", "Scan the QR code in the Jarvis terminal with WhatsApp > Linked devices.")
        if showing_qr:
            _print(line)
            if "waiting for qr code scan" in lower:
                showing_qr = False
            continue
        if "successfully connected" in lower or "connected to whatsapp" in lower:
            _print(line.strip())
            continue
        for needle, meaning in _PROBLEMS:
            if needle in lower:
                _set("failed", meaning)
                _print(f"{line.strip()}\n  [WhatsApp Bridge] -> {meaning}")
                break
        else:
            if ("ERROR]" in line or "Error" in line) and "DEBUG]" not in line:
                _print(line.strip())
    pipe.close()


def _watch_ready() -> None:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if port_open():
            _set("running")
            _print(f"Ready on http://{BRIDGE_HOST}:{BRIDGE_PORT}")
            break
        if _process is not None and _process.poll() is not None:
            break
        time.sleep(0.5)
    else:
        with _LOCK:
            waiting_for_qr = _state["state"] == "needs_qr"
        if not waiting_for_qr and _state["state"] != "failed":
            _set("starting", f"The bridge has not opened port {BRIDGE_PORT} yet.")
        _print(
            f"Not ready after {READY_TIMEOUT_SECONDS}s: {_state['detail'] or 'still connecting'}"
            " WhatsApp sending will fail until it is."
        )
    # Keep watching: report when it comes up later (e.g. after a QR scan) or exits.
    reported_ready = port_open()
    while _process is not None and _process.poll() is None:
        if not reported_ready and port_open():
            _set("running")
            _print(f"Ready on http://{BRIDGE_HOST}:{BRIDGE_PORT}")
            reported_ready = True
        time.sleep(1)
    if _process is not None:
        code = _process.returncode
        with _LOCK:
            detail = _state["detail"] if _state["state"] == "failed" else ""
        _set("stopped", detail or f"The bridge exited (code {code}).")
        _print(f"Exited with code {code}. {detail}".strip())


def start() -> bool:
    """Launch the bridge in the background. Returns False if it could not be started."""
    global _process
    if port_open():
        _set("running", "")
        _print(f"Already running on port {BRIDGE_PORT}; using it.")
        return True

    exe = find_executable()
    if exe is None:
        _set("missing", f"No bridge executable in {BRIDGE_DIR}. Build it with: go build -o whatsapp-client.exe .")
        print(f"\n[Warning] WhatsApp bridge executable not found in {BRIDGE_DIR}.")
        print("          Jarvis will run, but sending WhatsApp messages will fail.\n")
        return False

    with _LOCK:
        _state["exe"] = str(exe)
    _set("starting", "Connecting to WhatsApp...")
    print(f"\nStarting background WhatsApp bridge from {exe} ...", flush=True)

    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    _process = subprocess.Popen(
        [str(exe)],
        cwd=str(exe.parent),
        # Nothing here listens for webhooks, so each message would log a connection error.
        env={**os.environ, "WEBHOOK_ENABLED": "false"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        startupinfo=startupinfo,
    )
    threading.Thread(target=_read_output, args=(_process.stdout,), daemon=True).start()
    threading.Thread(target=_watch_ready, daemon=True).start()
    return True


def stop() -> None:
    if _process is not None and _process.poll() is None:
        print("\nShutting down WhatsApp bridge...")
        _process.terminate()
        try:
            _process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _process.kill()
