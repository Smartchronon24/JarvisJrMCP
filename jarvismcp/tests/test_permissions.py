"""Per-tool choices and the embedding cache, through the runtime with real server processes."""

import asyncio
import json

import pytest

from jarvismcp.access.permissions import Permissions
from jarvismcp.retrieval.cache import CachedEmbedder
from jarvismcp.retrieval.semantic import CallableEmbedder

from jarvismcp.tests.test_serve import setup, vector  # noqa: F401  (fixture)


def session(setup, check, **options):
    setup.store.save(setup.definition())
    setup.store.approve(setup.definition())

    async def run():
        runtime = setup.runtime(permissions_file=setup.tmp / "permissions.json", **options)
        runtime.start()
        try:
            await runtime.wait_started()
            await check(runtime, Permissions(setup.tmp / "permissions.json"))
        finally:
            await runtime.close()

    asyncio.run(run())


def names(found):
    return [tool["name"] for tool in found]


def test_allow_runs_a_write_and_block_refuses_and_hides_a_read(setup):  # noqa: F811
    seen = []

    async def check(runtime, permissions):
        assert (await runtime.call("notes__delete_note", {"name": "a"})).is_error
        permissions.set("notes__delete_note", "allow")
        assert not (await runtime.call("notes__delete_note", {"name": "b"})).is_error
        permissions.set("notes__list_notes", "block")
        assert "blocked" in (await runtime.call("notes__list_notes", {})).content
        assert "notes__list_notes" not in names(await runtime.find("notes__list_notes"))
        assert "notes__list_notes" not in [meta.name for meta in runtime.tools("notes")]

    session(setup, check, audit=seen.append)
    assert setup.ran() == ["b"]
    assert [(call["approval"], call["outcome"]) for call in seen] == [
        ("denied", "rejected"), ("allowed", "succeeded"), (None, "blocked"),
    ]


def test_ask_asks_even_for_a_read_and_even_when_writes_are_refused(setup):  # noqa: F811
    answers, asked = [False, True], []

    async def approve(text):
        asked.append(text)
        return answers.pop(0)

    async def check(runtime, permissions):
        permissions.set("notes__list_notes", "ask")
        assert (await runtime.call("notes__list_notes", {})).is_error
        assert not (await runtime.call("notes__list_notes", {})).is_error

    session(setup, check, approve=approve)
    assert len(asked) == 2


def test_a_block_made_while_the_approval_window_is_open_wins(setup):  # noqa: F811
    async def check(runtime, permissions):
        async def block_then_yes(text):
            permissions.set("notes__delete_note", "block")
            return True

        runtime.config.approve = block_then_yes
        permissions.set("notes__delete_note", "ask")
        assert (await runtime.call("notes__delete_note", {"name": "a"})).is_error

    session(setup, check)
    assert setup.ran() == []


def test_a_damaged_permissions_file_never_loosens(tmp_path):
    path = tmp_path / "permissions.json"
    path.write_text('{"tools": {"a__b": "sometimes"}}', encoding="utf-8")
    permissions = Permissions(path)
    assert permissions.get("a__b") == "block" and permissions.get("x__y") == "block" and permissions.error
    path.write_text(json.dumps({"tools": {"a__b": "allow"}}), encoding="utf-8")
    assert permissions.get("a__b") == "allow" and permissions.error is None
    path.write_text("{ broken", encoding="utf-8")
    assert permissions.get("a__b") == "allow" and permissions.get("x__y") is None


def test_removing_a_server_forgets_what_was_allowed_but_not_what_was_blocked(tmp_path):
    permissions = Permissions(tmp_path / "permissions.json")
    for name, level in (("a__one", "allow"), ("a__two", "block"), ("b__one", "allow")):
        permissions.set(name, level)
    permissions.forget_allowed("a")
    assert [permissions.get(name) for name in ("a__one", "a__two", "b__one")] == [None, "block", "allow"]


def test_the_cache_embeds_only_new_text_and_never_stores_searches(tmp_path):
    made = []

    def embed(text):
        made.append(text)
        return vector(text)

    def cached(model="one"):
        return CachedEmbedder(CallableEmbedder(embed, model_name=model), tmp_path / "vectors.db")

    assert cached().embed_documents(["note", "thing"]) == [vector("note"), vector("thing")]
    assert cached().embed_documents(["thing", "delete", "note"]) == [vector("thing"), vector("delete"), vector("note")]
    assert made == ["note", "thing", "delete"]
    cached("other").embed_documents(["note"])
    cached().embed_query("secret words")
    cached().embed_query("secret words")
    assert made[3:] == ["note", "secret words", "secret words"]


def test_a_damaged_cache_still_embeds(tmp_path):
    (tmp_path / "vectors.db").write_bytes(b"not a database" * 100)
    embedder = CachedEmbedder(CallableEmbedder(vector), tmp_path / "vectors.db")
    assert embedder.embed_documents(["note"]) == [vector("note")]


def test_a_second_session_reuses_the_embeddings(setup):  # noqa: F811
    async def check(runtime, permissions):
        assert runtime.registry.semantic_index.indexed_tool_names

    session(setup, check, cache_file=setup.tmp / "vectors.db")
    stored = (setup.tmp / "vectors.db").stat().st_mtime_ns
    session(setup, check, cache_file=setup.tmp / "vectors.db")
    assert (setup.tmp / "vectors.db").stat().st_mtime_ns == stored
