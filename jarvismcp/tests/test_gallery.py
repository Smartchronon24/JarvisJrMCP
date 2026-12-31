"""The list of servers that can be added from a form, and importing from other apps."""

import json
import re
import sys

import pytest

from jarvismcp import gallery
from jarvismcp.hub import parse_spec
from jarvismcp.tests.test_dashboard import SERVER, job_done, ready, servers, site, until  # noqa: F401


def values_for(entry, folder):
    return {field["id"]: (str(folder) if field["kind"] == "folder" else "abc123") for field in entry["fields"]}


@pytest.mark.parametrize("entry", gallery.GALLERY, ids=lambda entry: entry["id"])
def test_every_entry_becomes_a_server_the_hub_accepts(entry, tmp_path):
    config = gallery.entry_config(entry["id"], values_for(entry, tmp_path))
    assert not re.search(r"\{\w+\}", json.dumps(config)), "a field was left unfilled"
    spec = parse_spec(entry["id"], config)
    assert spec.url or spec.command
    assert entry["needs"] in (None, "node", "uv")


def test_ids_are_unique_and_usable_as_names():
    ids = [entry["id"] for entry in gallery.GALLERY]
    assert len(ids) == len(set(ids))
    assert all(entry_id == entry_id.lower() and " " not in entry_id for entry_id in ids)


def test_a_key_is_cleaned_and_a_folder_must_exist(tmp_path):
    config = gallery.entry_config("github", {"token": "  Bearer ghp_abc  "})
    assert config["headers"] == {"Authorization": "Bearer ghp_abc"}
    with pytest.raises(ValueError, match="needed"):
        gallery.entry_config("github", {})
    with pytest.raises(ValueError, match="spaces"):
        gallery.entry_config("github", {"token": "two words"})
    with pytest.raises(ValueError, match="doesn't exist"):
        gallery.entry_config("filesystem", {"folder": str(tmp_path / "missing")})
    with pytest.raises(ValueError, match="no such server"):
        gallery.entry_config("nope", {})
    assert gallery.entry_config("filesystem", {"folder": f'"{tmp_path}"'})["args"][-1] == str(tmp_path.resolve())


def test_a_missing_program_is_explained():
    entry = gallery.BY_ID["fetch"]
    assert "uv" in gallery.missing_program(entry, lambda program: None)
    assert gallery.missing_program(entry, lambda program: program) is None
    assert gallery.missing_program(gallery.BY_ID["github"], lambda program: None) is None


def test_the_page_is_offered_the_list_and_builds_settings_from_it(site, tmp_path):
    state = site.get("/api/state").json()
    offered = {entry["id"]: entry for entry in state["gallery"]}
    assert {"github", "fetch"} <= set(offered) and not offered["github"]["added"]
    assert "filesystem" not in offered and "git" not in offered, "folders are set up in Settings, not offered as tools"
    assert {entry["id"] for entry in state["scoped"]} == {"filesystem", "git"}
    assert all("config" not in entry for entry in offered.values())
    built = site.post("/api/gallery", json={"id": "github", "values": {"token": "ghp_x"}}).json()
    assert built["name"] == "github" and built["config"]["headers"]["Authorization"] == "Bearer ghp_x"
    assert site.post("/api/gallery", json={"id": "github", "values": {}}).status_code == 400
    assert site.post("/api/gallery", json={"id": "nope"}).status_code == 400
    assert site.asked == [], "building settings must not ask or start anything"


def test_an_added_entry_is_marked_added(site):
    # a stand-in program under the list's name, so nothing is downloaded
    site.post("/api/mcp/add", json={"name": "fetch", "config": site.command})
    assert job_done(site) and ready(site, "fetch")
    flags = {entry["id"]: entry["added"] for entry in site.get("/api/state").json()["gallery"]}
    assert flags["fetch"] is True and flags["github"] is False


def harness_files(site, secret="s3cret-value"):
    command = site.command
    (site.home).mkdir(exist_ok=True)
    (site.home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"notes": command, "jarvismcp": {"command": "x"}},
        "projects": {"C:/p": {"mcpServers": {"keyed": {"command": "npx", "args": ["-y", "pkg", "--api-key", secret],
                                                      "env": {"TOKEN": secret}}}}},
    }), encoding="utf-8")
    copilot = site.home / ".copilot"
    copilot.mkdir(exist_ok=True)
    (copilot / "mcp-config.json").write_text(json.dumps({"mcpServers": {"notes": {**command, "type": "local", "tools": ["*"]}}}),
                                             encoding="utf-8")
    opencode = site.home / ".config" / "opencode"
    opencode.mkdir(parents=True)
    (opencode / "opencode.json").write_text('{\n // comment\n "mcp": {"remote": {"type": "remote", "url": "https://example.com/mcp",},},\n}',
                                              encoding="utf-8")


def test_servers_from_other_apps_are_listed_without_their_secrets(site):
    harness_files(site)
    reply = site.get("/api/import")
    assert "s3cret-value" not in reply.text
    found = {item["id"]: item for item in reply.json()["servers"]}
    assert {"claude:notes", "claude:keyed", "copilot:notes", "opencode:remote"} <= set(found)
    assert not any(item["name"] == "jarvismcp" for item in found.values()), "its own entry is never offered"
    assert found["claude:keyed"]["summary"].endswith("--api-key …")
    assert found["opencode:remote"]["summary"] == "https://example.com/mcp"


def test_an_imported_server_is_added_through_the_usual_confirmation(site):
    harness_files(site)
    item = site.post("/api/import", json={"id": "claude:notes"}).json()
    assert item["name"] == "notes" and item["config"]["command"] == sys.executable
    assert site.post("/api/import", json={"id": "claude:missing"}).status_code == 404
    assert site.post("/api/mcp/add", json={"name": item["name"], "config": item["config"]}).status_code == 202
    assert job_done(site) and ready(site, "notes")
    assert any("Add this MCP server" in text for text in site.asked)
    again = {entry["id"]: entry for entry in site.get("/api/import").json()["servers"]}
    assert again["claude:notes"]["added"] and again["copilot:notes"]["added"], "the same server under another app counts as added"
    assert not again["claude:keyed"]["added"]
    # the other apps' files were only read
    assert json.loads((site.home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["notes"] == site.command


def test_an_unconfirmed_add_reports_that_nothing_was_added(site):
    site.answer[0] = False
    site.post("/api/mcp/add", json={"name": "notes", "config": site.command})
    assert job_done(site)
    report = {step["name"]: step for step in site.get("/api/mcp").json()["job"]["report"]}
    assert report["notes"]["status"] == "cancelled" and "notes" not in servers(site)


def test_a_server_that_cannot_start_reports_why_and_is_not_saved(site, tmp_path):
    config = {"command": sys.executable, "args": [str(tmp_path / "missing.py")]}
    site.post("/api/mcp/add", json={"name": "broken", "config": config})
    assert job_done(site)
    report = {step["name"]: step for step in site.get("/api/mcp").json()["job"]["report"]}
    assert report["broken"]["status"] == "failed" and report["broken"]["error"]
    assert "broken" not in site.board.store.load()[0]


def test_a_folder_gets_its_own_server_name_and_clashes_are_numbered(tmp_path):
    folder = tmp_path / "My Notes"
    folder.mkdir()
    assert gallery.server_name("filesystem", {"folder": str(folder)}, set()) == "files-my-notes"
    assert gallery.server_name("filesystem", {"folder": str(folder)}, {"files-my-notes"}) == "files-my-notes-2"
    assert gallery.server_name("git", {"folder": str(folder)}, set()) == "git-my-notes"
    assert gallery.server_name("github", {}, set()) == "github"
    long = tmp_path / ("x" * 60)
    long.mkdir()
    name = gallery.server_name("filesystem", {"folder": str(long)}, set())
    parse_spec(name, {"command": "x"})  # the name is one the hub accepts


def test_folders_are_found_from_what_the_servers_run():
    found = gallery.folder_access({
        "files-docs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:/a", "C:/b"]},
        "git-app": {"command": "uvx", "args": ["mcp-server-git", "--repository", "C:/app"]},
        "other": {"command": "npx", "args": ["-y", "something"]},
    })
    assert found == [
        {"server": "files-docs", "kind": "Files", "path": "C:/a"},
        {"server": "files-docs", "kind": "Files", "path": "C:/b"},
        {"server": "git-app", "kind": "Git", "path": "C:/app"},
    ]


def test_a_folder_is_named_by_the_page_builder_and_listed_once_added(site, tmp_path):
    first = site.post("/api/gallery", json={"id": "filesystem", "values": {"folder": str(tmp_path)}}).json()
    assert first["name"].startswith("files-")
    # a stand-in under that name, so nothing is downloaded
    stand_in = {**site.command}
    stand_in["args"] = [*site.command["args"], "@modelcontextprotocol/server-filesystem", str(tmp_path)]
    site.post("/api/mcp/add", json={"name": first["name"], "config": stand_in})
    assert job_done(site) and ready(site, first["name"])
    folders = site.get("/api/state").json()["folders"]
    assert folders == [{"server": first["name"], "kind": "Files", "path": str(tmp_path)}]
    second = site.post("/api/gallery", json={"id": "filesystem", "values": {"folder": str(tmp_path)}}).json()
    assert second["name"] == f"{first['name']}-2"


def test_a_key_can_be_changed_and_the_old_one_is_kept_if_the_new_one_fails(site):
    base = {**site.command, "env": {"API_KEY": "old-key"}}
    site.post("/api/mcp/add", json={"name": "github", "config": base})
    assert job_done(site) and ready(site, "github")
    keys = {item["server"]: item for item in site.get("/api/state").json()["keys"]}
    assert "github" in keys and keys["github"]["fields"][0]["id"] == "token"

    changed = {**site.command, "env": {"API_KEY": "new-key"}}
    assert site.post("/api/mcp/update", json={"name": "github", "config": changed}).status_code == 202
    assert job_done(site) and ready(site, "github")
    assert site.board.store.load()[0]["github"].env == {"API_KEY": "new-key"}
    assert any("edited MCP server" in text for text in site.asked)

    broken = {"command": sys.executable, "args": ["C:/nope/missing.py"], "env": {"API_KEY": "bad"}}
    site.post("/api/mcp/update", json={"name": "github", "config": broken})
    assert job_done(site)
    step = {item["name"]: item for item in site.get("/api/mcp").json()["job"]["report"]}["github"]
    assert step["status"] == "failed" and step["kept_old"]
    assert site.board.store.load()[0]["github"].env == {"API_KEY": "new-key"}, "the working settings were put back"
    assert ready(site, "github")

    site.answer[0] = False
    site.post("/api/mcp/update", json={"name": "github", "config": {**site.command, "env": {"API_KEY": "declined"}}})
    assert job_done(site)
    assert site.board.store.load()[0]["github"].env == {"API_KEY": "new-key"}


def test_only_an_added_server_can_be_updated(site):
    assert ready(site)
    assert site.post("/api/mcp/update", json={"name": "exa", "config": site.command}).status_code == 400
    assert site.post("/api/mcp/update", json={"name": "nope", "config": site.command}).status_code == 400
