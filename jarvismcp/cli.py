"""The ``jarvismcp`` command."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from mcp import StdioServerParameters

from jarvismcp import __version__, native_confirm
from jarvismcp.access.permissions import Permissions
from jarvismcp.hub import ConfigStore, Endpoint, McpHub, ServerSpec, SpecError, read_paste
from jarvismcp.hub.launch import user_server_params


def default_config() -> Path:
    return Path(os.environ.get("JARVISMCP_CONFIG", Path.home() / ".jarvismcp" / "mcp_servers.json"))


class _SetupHost:
    """Enough of a host to confirm and test a server. Nothing is indexed."""

    _QUESTIONS = {
        "add": "Add this MCP server to JarvisMCP?",
        "changed": "Trust this new or edited MCP server?",
        "remove": "Remove this MCP server from JarvisMCP?",
    }

    def __init__(self, config: Path) -> None:
        self.config = config

    def exclusive(self):
        return nullcontext()

    def prepare(self, spec: ServerSpec) -> tuple[StdioServerParameters | Endpoint, dict[str, Any]]:
        if spec.url:
            return spec.endpoint, {}
        return user_server_params(spec, self.config), {}

    async def confirm(self, action: str, spec: ServerSpec) -> bool:
        details = f"Name: {spec.name}" if action == "remove" else spec.confirmation_text()
        return await asyncio.to_thread(native_confirm.ask, f"{self._QUESTIONS[action]}\n\n{details}")

    async def publish(self, spec, session, tools):
        return {"tools": len(tools)}

    async def unavailable(self, spec, error):
        pass

    async def retract(self, name):
        pass


def _list(store: ConfigStore) -> int:
    specs, errors = store.load()
    for name, spec in specs.items():
        if not store.is_approved(spec):
            state = "not confirmed: run jarvismcp sync"
        elif not spec.coding_agents:
            state = 'not shared: set "coding_agents": true, then run jarvismcp sync'
        else:
            state = "ready"
        print(f"{name}: {state}")
    for name, error in errors.items():
        print(f"{name}: invalid ({error})")
    if not specs and not errors:
        print(f"No servers in {store.path}")
    return 1 if errors else 0


def _command_line(words: list[str]) -> str:
    """Put back the quotes the shell took off, so an argument with spaces stays one argument."""
    if len(words) == 1 or words[0].startswith("{"):
        return " ".join(words)
    quoted = []
    for word in words:
        if any(char.isspace() for char in word):
            mark = "'" if '"' in word else '"'
            word = f"{mark}{word}{mark}"
        quoted.append(word)
    return " ".join(quoted)


async def _change(args: argparse.Namespace, store: ConfigStore) -> int:
    hub = McpHub(_SetupHost(args.config), store)
    try:
        if args.command == "add":
            words = args.text[1:] if args.text[:1] == ["--"] else args.text
            if words:
                text = _command_line(words)
            else:
                print("Paste the server's JSON, address or command, then press Ctrl+Z and Enter (Ctrl+D elsewhere).")
                text = sys.stdin.read()
            found = read_paste(text)
            if args.name and len(found) > 1:
                raise SpecError("--name works with one server at a time.")
            report = {}
            for item in found:
                name = args.name or item["name"]
                blocker = item["problem"] or (
                    "Replace the placeholder values first." if item["placeholders"] else None
                )
                if blocker:
                    report[name] = {"name": name, "status": "failed", "error": blocker}
                    continue
                try:
                    config = {**item["config"], "coding_agents": True}
                    hub.validate_new(name, config)
                    await hub.add(name, config)
                    report.update(hub.report)
                except SpecError as exc:
                    report[name] = {"name": name, "status": "failed", "error": str(exc)}
        elif args.command == "remove":
            if args.name not in store:
                raise SpecError(f"There is no MCP named '{args.name}'.")
            spec = store.load()[0].get(args.name) or ServerSpec(args.name, "")
            if await hub.host.confirm("remove", spec):
                store.delete(args.name)
                Permissions(Permissions.beside(args.config)).forget_allowed(args.name)
                print(f"{args.name}: removed")
                return 0
            print(f"{args.name}: cancelled")
            return 1
        else:
            await hub.sync()
            if hub.config_error:
                raise SpecError(hub.config_error)
            report = hub.report
        restarting = []
        if args.command == "sync":
            restarting = [name for name, step in report.items() if step["status"] == "ready"]
            store.request_restart(restarting)
        for name, step in report.items():
            detail = step.get("error") or (f"{step['tools']} tools" if "tools" in step else "")
            print(f"{name}: {step['status']} {detail}".rstrip())
        if restarting:
            print("Running sessions restart these within a few seconds, so edited code takes effect.")
        return 0 if all(step["status"] == "ready" for step in report.values()) else 1
    finally:
        await hub.close()


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config", type=Path, default=default_config(),
        help="the mcpServers file (default: ~/.jarvismcp/mcp_servers.json, or JARVISMCP_CONFIG)",
    )
    parser = argparse.ArgumentParser(prog="jarvismcp", description="One MCP server in front of all your MCP servers.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", parents=[common], help="run as an MCP server over stdio (for a harness)")
    serve.add_argument(
        "--writes", choices=("refuse", "ask"), default="refuse",
        help="tools that change or send: refuse them, or show a confirmation window for each call",
    )
    serve.add_argument("--policy", type=Path, help='a JSON file {"disabled": ["server"]} (default: the dashboard\'s switches)')
    board = commands.add_parser("dashboard", parents=[common], help="a web page to manage servers and tools and connect harnesses")
    board.add_argument("--port", type=int, default=8010)
    add = commands.add_parser("add", parents=[common], help="add servers from pasted JSON, an address or a command")
    add.add_argument("--name")
    add.add_argument(
        "text", nargs=argparse.REMAINDER,
        help="a command, address or JSON; leave out to paste (keeps keys out of shell history). Put options before it",
    )
    commands.add_parser("sync", parents=[common], help="confirm edited servers, test all of them, and restart them in running sessions")
    remove = commands.add_parser("remove", parents=[common], help="forget a server")
    remove.add_argument("name")
    commands.add_parser("list", parents=[common], help="show the configured servers")
    args = parser.parse_args(argv)

    if args.command == "serve":
        from jarvismcp.serve.runtime import ServeConfig
        from jarvismcp.serve.server import run

        async def approve(text: str) -> bool:
            return await asyncio.to_thread(native_confirm.ask, text, native_confirm.TOOL_CALL_TITLE)

        from jarvismcp.dashboard.app import Profile
        from jarvismcp.retrieval.cache import CachedEmbedder

        profile = Profile.standalone(args.config)
        run(ServeConfig(
            args.config, policy_file=args.policy or profile.switches_file, writes=args.writes, approve=approve,
            audit=profile.log.record,
            permissions_file=Permissions.beside(args.config), cache_file=CachedEmbedder.beside(args.config),
        ))
        return 0

    if args.command == "dashboard":
        from jarvismcp.dashboard.app import Profile, run as run_dashboard

        logging.basicConfig(level=logging.WARNING)
        try:
            run_dashboard(Profile.standalone(args.config), args.port)
        except KeyboardInterrupt:
            pass
        return 0

    logging.basicConfig(level=logging.ERROR)
    store = ConfigStore(args.config)
    try:
        if args.command == "list":
            return _list(store)
        return asyncio.run(_change(args, store))
    except SpecError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
