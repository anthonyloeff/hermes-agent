"""Privacy-projected session copies (Anthony-local; port of db096cafb7 to the v0.23 storage interface).

Against a real store in a scratch Hermes home: the PWA imports a Telegram conversation as a copy
without ending the source and without carrying hidden context into the new surface.
"""

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from gateway.platforms.api_server_session_copy import project_conversation
from hermes_constants import get_hermes_home
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_read import session_row, transcript_rows
from tests.fixtures.storage_seed import seed_messages, seed_session

SOURCE_ID = "telegram-source"
SECRET = "sk-" + "a" * 40


@pytest.fixture
def setup(tmp_path, api_store):
    db = open_persistence(profile_scope(home=tmp_path))
    api_store(db)
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = db
    seed_session(db, SOURCE_ID, "telegram", title="Jill en Anthony", model="test-model",
                 system_prompt="Telegram-only system prompt")
    seed_messages(
        db, SOURCE_ID,
        {"role": "user", "content": "Open /Users/macmini/prive/dossier.txt"},
        {"role": "assistant", "content": f"Token {SECRET} en klaar.", "reasoning": "verborgen redenering",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "terminal", "arguments": "{\"cmd\": \"geheim\"}"}}]},
        {"role": "tool", "content": "niet-publiek toolresultaat", "tool_call_id": "c1"},
        {"role": "assistant", "content": "MEDIA:/tmp/geheim-rapport.pdf"},
    )
    app = web.Application()
    app["api_server_adapter"] = adapter
    app.router.add_post("/api/sessions/{session_id}/fork", adapter._handle_fork_session)
    try:
        yield db, app
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


@pytest.mark.asyncio
async def test_conversation_copy_keeps_source_open_and_projects(setup):
    db, app = setup
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{SOURCE_ID}/fork", json={
            "id": "pwa-jill-copy", "title": "Telegram, Jill en Anthony", "preserve_source": True,
            "projection": "conversation", "copy_system_prompt": False})
        payload = await resp.json()
    assert resp.status == 201, payload
    assert payload["session"]["id"] == "pwa-jill-copy"
    source = session_row(db, SOURCE_ID)
    assert source["ended_at"] is None and source["end_reason"] is None
    copy = session_row(db, "pwa-jill-copy")
    assert copy["parent_session_id"] == SOURCE_ID
    assert not copy.get("system_prompt")
    assert copy["title"] == "Telegram, Jill en Anthony"
    copied = transcript_rows(db, "pwa-jill-copy")
    assert [m["role"] for m in copied] == ["user", "assistant"]
    blob = json.dumps(copied, ensure_ascii=False, default=str)
    for leaked in ("niet-publiek toolresultaat", "verborgen redenering", "geheim\\\"",
                   "/Users/macmini", "/tmp/geheim-rapport.pdf", SECRET, "Telegram-only system prompt"):
        assert leaked not in blob, leaked
    assert not any(m.get("tool_calls") for m in copied)


@pytest.mark.asyncio
async def test_default_fork_still_branches_source(setup):
    db, app = setup
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{SOURCE_ID}/fork", json={"id": "plain-fork"})
    assert resp.status == 201
    assert session_row(db, SOURCE_ID)["end_reason"] == "branched"
    assert session_row(db, "plain-fork")["system_prompt"] == "Telegram-only system prompt"
    assert len(transcript_rows(db, "plain-fork")) == len(transcript_rows(db, SOURCE_ID))


@pytest.mark.asyncio
async def test_invalid_projection_is_rejected_before_any_write(setup):
    db, app = setup
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{SOURCE_ID}/fork", json={"id": "x", "projection": "everything"})
    assert resp.status == 400
    assert session_row(db, "x") is None
    assert session_row(db, SOURCE_ID)["ended_at"] is None


def test_projection_merges_same_role_and_keeps_alternation():
    out = project_conversation([
        {"role": "user", "content": "a"}, {"role": "user", "content": [{"type": "text", "text": "b"},
                                                                         {"type": "image_url"}]},
        {"role": "assistant", "content": ""}, {"role": "assistant", "content": "c"},
    ])
    assert [m["role"] for m in out] == ["user", "assistant"]
    assert out[0]["content"] == "a\n\nb\n[Eerdere afbeelding uit bronchat]"


@pytest.mark.asyncio
async def test_real_store_copy_keeps_steer_and_drops_handoffs_and_hidden_rows(setup):
    """Codex rounds 1 and 2 on anthony/v0.23.6, through the real store and the fork route: a
    compaction handoff and hidden scaffolding stay out; a mid-turn /steer survives as the user's
    own words."""
    from agent.prompt_builder import steer_user_row
    from session_rules.turns import SUMMARY_PREFIX, _SUMMARY_END_MARKER
    db, app = setup
    seed_session(db, "with-steer", "telegram", title="Steer", model="test-model")
    seed_messages(
        db, "with-steer",
        {"role": "user", "content": f"{SUMMARY_PREFIX}\nINTERNE_SAMENVATTING\n{_SUMMARY_END_MARKER}"},
        {"role": "assistant", "content": "VERBORGEN_STEIGER", "display_kind": "hidden"},
        {"role": "user", "content": "Schrijf een korte brief"},
        {"role": "assistant", "content": "Ik begin."},
        steer_user_row("Maak hem formeel"),
        {"role": "assistant", "content": "Formele versie klaar."},
    )
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post("/api/sessions/with-steer/fork", json={
            "id": "steer-copy", "preserve_source": True, "projection": "conversation"})
        assert resp.status == 201, await resp.json()
    copied = transcript_rows(db, "steer-copy")
    blob = json.dumps(copied, ensure_ascii=False, default=str)
    for leaked in ("INTERNE_SAMENVATTING", "VERBORGEN_STEIGER", "OUT-OF-BAND"):
        assert leaked not in blob, leaked
    assert "Maak hem formeel" in blob
    assert [m["role"] for m in copied] == ["user", "assistant", "user", "assistant"]
