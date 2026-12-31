"""The bridge launcher must say why WhatsApp is down instead of hiding it."""

import io

import pytest

from app import whatsapp_bridge as bridge


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(bridge, "_state", {"state": "not_started", "detail": "", "exe": None})
    monkeypatch.setattr(bridge, "_process", None)
    monkeypatch.setattr(bridge, "port_open", lambda timeout=0.3: False)


def _feed(text: str) -> None:
    bridge._read_output(io.StringIO(text))


def test_an_outdated_client_is_reported_not_swallowed(capsys):
    _feed("18:40:56.666\x1b[31m [Client ERROR] Client outdated (405) connect failure\x1b[0m\n")
    status = bridge.status()
    assert status["state"] == "failed"
    assert "outdated" in status["detail"]
    out = capsys.readouterr().out
    assert "Client outdated" in out and "\x1b[" not in out


def test_a_qr_code_is_shown_and_reported():
    _feed("Scan this QR code with your WhatsApp app:\n██ ▄▄ ██\nWaiting for QR code scan...\n")
    assert bridge.status()["state"] == "needs_qr"


def test_debug_noise_is_not_printed(capsys):
    _feed("18:40:50.735 [Client/Socket DEBUG] Dialing wss://web.whatsapp.com/ws/chat\n")
    assert capsys.readouterr().out == ""


def test_an_open_port_means_running_even_if_started_by_hand(monkeypatch):
    monkeypatch.setattr(bridge, "port_open", lambda timeout=0.3: True)
    assert bridge.status()["state"] == "running"


def test_a_bridge_that_was_running_and_vanished_is_reported():
    bridge._set("running")
    assert bridge.status()["state"] == "stopped"


def test_missing_executable_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "BRIDGE_DIR", tmp_path)
    assert bridge.start() is False
    assert bridge.status()["state"] == "missing"


def test_the_executable_is_found_whatever_the_working_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    exe = bridge.find_executable()
    assert exe is None or exe.is_absolute()


def test_the_bridge_is_started_with_webhooks_off(monkeypatch, tmp_path):
    """Nothing in Jarvis listens for webhooks, so each message used to log a connection error."""
    exe = tmp_path / "bridge.exe"
    exe.write_bytes(b"")
    seen = {}

    class Stub:
        stdout = io.StringIO("")

        def poll(self):
            return 0

    def popen(*args, **kwargs):
        seen.update(kwargs)
        return Stub()

    monkeypatch.setattr(bridge, "find_executable", lambda: exe)
    monkeypatch.setattr(bridge.subprocess, "Popen", popen)
    monkeypatch.setattr(bridge.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    assert bridge.start() is True
    assert seen["env"]["WEBHOOK_ENABLED"] == "false"
