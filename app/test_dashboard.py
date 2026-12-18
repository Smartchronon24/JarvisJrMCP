"""What this repository gives the package's dashboard. The page itself is tested in jarvismcp/tests."""

import sys
from datetime import date

from app import dashboard, harness_profile
from jarvismcp.dashboard.app import Dashboard


def test_the_launcher_and_the_dashboard_use_the_same_files(monkeypatch):
    monkeypatch.delenv("JARVIS_MCP_POLICY", raising=False)
    assert harness_profile.switches_file() == harness_profile.ROOT / "data" / "mcp_policy_harness.json"
    monkeypatch.setenv("JARVIS_MCP_POLICY", "data/other.json")
    assert harness_profile.switches_file() == harness_profile.ROOT / "data" / "other.json"
    profile = dashboard.profile()
    assert profile.config_file == harness_profile.servers_file()
    assert profile.switches_file == harness_profile.switches_file()


def test_harnesses_are_given_the_launcher():
    command = dashboard.profile().serve_command
    assert command == [sys.executable, str(harness_profile.ROOT / "scripts" / "jarvismcp_server.py")]


def test_builtins_and_reserved_names_come_from_jarvis():
    profile = dashboard.profile()
    assert set(profile.builtins) == set(harness_profile.builtins())
    assert profile.reserved == harness_profile.reserved()


def test_usage_and_quotas_come_from_bookkeeping(tmp_path, monkeypatch):
    from app.bookkeeping.service import BookkeepingService

    books = BookkeepingService(db_path=str(tmp_path / "usage.db"))
    monkeypatch.setattr(dashboard, "bookkeeping_service", books)
    log = dashboard.profile().log
    log.set_quota("exa", 500, date.today().isoformat(), 20)
    quota = next(row for row in log.quotas() if row["provider"] == "exa")
    assert (quota["quota_limit"], quota["used"]) == (500, 20)
    assert log.calls(10) == []


def test_the_whatsapp_bridge_is_started_once_and_only_when_on(monkeypatch):
    started = []
    monkeypatch.setattr(dashboard.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda self: started.append(target)})())
    profile = dashboard.profile()
    profile.tick({"exa"})
    assert started == []
    profile.tick({"whatsapp"})
    profile.tick({"whatsapp"})
    assert started == [dashboard.whatsapp_bridge.start]


def test_a_dashboard_can_be_built_from_the_repo_profile():
    assert Dashboard(dashboard.profile()).connector.command[-1].endswith("jarvismcp_server.py")


def test_overview_counts_harness_calls_only(tmp_path, monkeypatch):
    from app.bookkeeping.service import BookkeepingService

    books = BookkeepingService(db_path=str(tmp_path / "usage.db"))
    monkeypatch.setattr(dashboard, "bookkeeping_service", books)
    for number, agent in enumerate(("worker", "external_harness", "planner")):
        books.record_tool_call(
            call_id=str(number), tool=agent, server="exa", agent=agent, outcome="succeeded",
            approval="auto", arguments={}, detail="", result_chars=0, duration_ms=1,
        )
    assert [call["tool"] for call in dashboard.profile().log.calls(10)] == ["external_harness"]
    assert len(books.get_tool_calls()) == 3
