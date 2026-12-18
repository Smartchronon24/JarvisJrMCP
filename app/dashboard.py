"""``python main.py --dashboard``: the package's dashboard over this Jarvis.

It manages what the launcher (scripts/jarvismcp_server.py) gives a harness, and shows
Jarvis's bookkeeping. No agent, model or API key is involved.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from app import harness_profile, whatsapp_bridge
from app.bookkeeping.service import bookkeeping_service
from app.gateway_policy import READ_ONLY_TOOLS
from jarvismcp.dashboard.app import Profile, run as run_dashboard

ROOT = Path(__file__).resolve().parent.parent
# The name scripts/jarvismcp_server.py records its calls under.
HARNESS_AGENT = "external_harness"


class _Bookkeeping:
    """Tool calls and API quotas, from the database the launcher records into."""

    def calls(self, limit: int) -> list[dict]:
        # The chat records here too; this page is about harnesses.
        return bookkeeping_service.get_tool_calls(limit=limit, agent=HARNESS_AGENT)

    def quotas(self) -> list[dict]:
        return bookkeeping_service.get_all_providers_quota_status()

    def set_quota(self, provider: str, limit: int, period_start: str | None, used: int) -> None:
        bookkeeping_service.update_provider_quota(provider, limit, period_start, used)


class _WhatsApp:
    """Harness sessions need the bridge too, and something has to run it. Once per dashboard run."""

    def __init__(self) -> None:
        self.started = False

    def tick(self, on: set[str]) -> None:
        if not self.started and "whatsapp" in on:
            self.started = True
            threading.Thread(target=whatsapp_bridge.start, daemon=True).start()

    def warnings(self) -> dict[str, str]:
        status = whatsapp_bridge.status()
        if status["state"] == "running":
            return {}
        return {"whatsapp": f"WhatsApp bridge not running: {status.get('detail') or status['state']}"}


def profile() -> Profile:
    bridge = _WhatsApp()
    return Profile(
        config_file=harness_profile.servers_file(),
        switches_file=harness_profile.switches_file(),
        serve_command=[sys.executable, str(ROOT / "scripts" / "jarvismcp_server.py")],
        builtins=harness_profile.builtins(),
        reserved=harness_profile.reserved(),
        read_only_tools=READ_ONLY_TOOLS,
        log=_Bookkeeping(),
        tick=bridge.tick,
        warnings=bridge.warnings,
    )


def run(port: int) -> None:
    try:
        run_dashboard(profile(), port)
    finally:
        whatsapp_bridge.stop()
