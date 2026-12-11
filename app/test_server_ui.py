"""What the browser depends on from the server."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app import server


@pytest.fixture
def client():
    return TestClient(server.app, base_url="http://127.0.0.1:8000")  # no lifespan: no MCP servers


@pytest.mark.parametrize("origin, status", [
    (None, 200),
    ("http://127.0.0.1:8000", 200),
    ("http://localhost:8000", 200),
    ("https://evil.example", 403),
    ("null", 403),
])
def test_other_websites_cannot_post_to_jarvis(client, origin, status):
    headers = {"origin": origin} if origin else {}
    assert client.post("/api/chat/cancel", headers=headers).status_code == status


def test_page_reads_still_work_and_rebinding_hosts_are_refused(client):
    assert client.get("/api/settings/llm").status_code == 200
    assert client.get("/api/settings/llm", headers={"host": "evil.example"}).status_code == 403


def test_real_tool_calls_reach_the_ui():
    worker_call = {"type": "tool_call_start", "agent": "worker", "server": "exa", "tool": "web_search_exa"}
    assert server._should_emit_event_to_ui(worker_call)
    assert not server._should_emit_event_to_ui({"type": "tool_call_start", "server": "router"})


def test_status_reports_what_failed_and_how_search_is_working(client, monkeypatch):
    fake = SimpleNamespace(
        sessions={"filesystem": object()},
        tool_map={"filesystem__read": ("filesystem", SimpleNamespace(name="read"))},
        failed_servers={"whatsapp": "bridge not running"},
        execution_gateway=SimpleNamespace(
            tool_registry=SimpleNamespace(semantic_status=lambda: {"mode": "hybrid", "indexed": 1, "total": 1})
        ),
    )
    monkeypatch.setattr(server, "agent", fake)
    monkeypatch.setattr(server, "startup_error", None)
    body = client.get("/api/status").json()
    assert body["failed_servers"] == {"whatsapp": "bridge not running"}
    assert body["tool_search"]["mode"] == "hybrid"


def test_llm_settings_offer_every_role_and_default_models(client):
    body = client.get("/api/settings/llm").json()
    assert {"router", "planner", "worker", "selector", "default"} <= set(body)
    assert body["providers"]["openrouter"]["default_model"] == "openai/gpt-6-luna"


def test_badly_typed_chat_body_is_an_error_not_a_crash(client, monkeypatch):
    monkeypatch.setattr(server, "agent", SimpleNamespace())
    monkeypatch.setattr(server, "startup_error", None)
    response = client.post("/api/chat/stream", json={"message": 5, "planning_mode": 7})
    assert response.status_code == 200


class FakeApprovals:
    def __init__(self, waiting):
        self.waiting = set(waiting)
        self.answers = []

    def resolve_tool_approval(self, approval_id, approved):
        if approval_id not in self.waiting:
            return False
        self.waiting.discard(approval_id)
        self.answers.append((approval_id, approved))
        return True


def test_approval_endpoint_answers_a_waiting_tool_call(client, monkeypatch):
    fake = FakeApprovals({"exec-1"})
    monkeypatch.setattr(server, "agent", fake)
    response = client.post("/api/chat/approval", json={"id": "exec-1", "approved": False})
    assert response.status_code == 200
    assert fake.answers == [("exec-1", False)]
    # A second click on the same card finds nothing waiting.
    assert client.post("/api/chat/approval", json={"id": "exec-1", "approved": True}).status_code == 409


@pytest.mark.parametrize("body", [
    {"id": "exec-1", "approved": "yes"},
    {"id": "", "approved": True},
    {"approved": True},
    ["exec-1", True],
])
def test_approval_endpoint_rejects_malformed_answers(client, monkeypatch, body):
    fake = FakeApprovals({"exec-1"})
    monkeypatch.setattr(server, "agent", fake)
    assert client.post("/api/chat/approval", json=body).status_code == 400
    assert fake.answers == []


def test_other_websites_cannot_approve_tool_calls(client, monkeypatch):
    fake = FakeApprovals({"exec-1"})
    monkeypatch.setattr(server, "agent", fake)
    response = client.post(
        "/api/chat/approval",
        json={"id": "exec-1", "approved": True},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert fake.answers == []


def test_approval_events_reach_the_ui():
    assert server._should_emit_event_to_ui({"type": "tool_approval_required", "agent": "worker", "server": "whatsapp"})
    assert server._should_emit_event_to_ui({"type": "tool_approval_resolved", "agent": "worker", "server": "whatsapp"})


class FakeModeAgent:
    tool_approval_mode = "manual"

    def set_tool_approval_mode(self, mode):
        if mode not in ("manual", "auto"):
            raise ValueError("Tool approval mode must be one of: manual, auto")
        self.tool_approval_mode = mode
        return mode


def test_tool_approval_mode_can_be_read_and_switched(client, monkeypatch):
    fake = FakeModeAgent()
    monkeypatch.setattr(server, "agent", fake)
    assert client.get("/api/settings/tool-approval").json()["mode"] == "manual"
    assert client.post("/api/settings/tool-approval", json={"mode": "auto"}).json()["mode"] == "auto"
    assert fake.tool_approval_mode == "auto"


@pytest.mark.parametrize("body", [{"mode": "yolo"}, {"mode": 1}, {}, ["auto"]])
def test_bad_tool_approval_modes_are_refused(client, monkeypatch, body):
    fake = FakeModeAgent()
    monkeypatch.setattr(server, "agent", fake)
    assert client.post("/api/settings/tool-approval", json=body).status_code == 400
    assert fake.tool_approval_mode == "manual"


def test_other_websites_cannot_switch_on_auto_mode(client, monkeypatch):
    fake = FakeModeAgent()
    monkeypatch.setattr(server, "agent", fake)
    response = client.post("/api/settings/tool-approval", json={"mode": "auto"},
                           headers={"origin": "https://evil.example"})
    assert response.status_code == 403
    assert fake.tool_approval_mode == "manual"


def test_web_server_starts_in_manual_mode_by_default():
    from config import settings
    assert settings.TOOL_APPROVAL_MODE == "manual"


def test_tool_call_log_is_served_and_filtered(client):
    from app.bookkeeping.service import bookkeeping_service
    bookkeeping_service.record_tool_call(call_id="exec-a", server="filesystem", tool="read_file",
                                         outcome="rejected", approval="denied", arguments={"path": "notes.txt"})
    bookkeeping_service.record_tool_call(call_id="exec-b", server="exa", tool="search",
                                         outcome="succeeded", approval="auto", detail="results")
    everything = client.get("/api/usage/tools").json()
    assert [row["call_id"] for row in everything] == ["exec-b", "exec-a"]
    rejected = client.get("/api/usage/tools?outcome=rejected").json()
    assert [(r["tool"], r["approval"]) for r in rejected] == [("read_file", "denied")]
    assert client.get("/api/usage/tools?outcome=nonsense").status_code == 400
    summary = client.get("/api/usage/tools/summary").json()
    assert summary["totals"]["rejected"] == 1 and summary["totals"]["succeeded"] == 1


def test_bookkeeping_opens_no_database_until_it_is_used(tmp_path):
    from app.bookkeeping.service import BookkeepingService
    path = tmp_path / "nested" / "usage.db"
    service = BookkeepingService(path)
    assert not path.exists()
    service.record_tool_call(call_id="exec-1", tool="read_file", outcome="rejected")
    assert path.exists()
    assert service.get_tool_calls()[0]["outcome"] == "rejected"


def test_workspace_can_be_read_and_changed(client, monkeypatch, tmp_path):
    from app.workspace import workspace

    async def set_workspace(path):
        info = {**workspace.info(), "path": str(workspace.set(path)), "terminal": "moved"}
        return info

    monkeypatch.setattr(server, "agent", SimpleNamespace(set_workspace=set_workspace))
    target = tmp_path / "projects"
    target.mkdir()

    assert client.get("/api/workspace").json()["exists"] is True
    changed = client.post("/api/workspace", json={"path": str(target)})
    assert changed.status_code == 200 and changed.json()["path"] == str(target.resolve())
    assert client.get("/api/workspace").json()["path"] == str(target.resolve())

    bad = client.post("/api/workspace", json={"path": str(tmp_path / "missing")})
    assert bad.status_code == 400 and "does not exist" in bad.json()["error"]
    assert client.post("/api/workspace", json={"path": 5}).status_code == 400
    # Another website cannot point Jarvis at a different folder.
    assert client.post("/api/workspace", json={"path": str(target)},
                       headers={"Origin": "https://evil.example"}).status_code == 403


def test_workspace_cannot_change_during_a_request(client, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "agent", SimpleNamespace(set_workspace=None))

    async def locked():
        async with server.chat_lock:
            return client.post("/api/workspace", json={"path": str(tmp_path)})

    import asyncio
    response = asyncio.run(locked())
    assert response.status_code == 409
