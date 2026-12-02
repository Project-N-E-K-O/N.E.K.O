# -*- coding: utf-8 -*-
"""The four structured channels: each writes its shared-experience card and takes it back.

Theater and visits are written inside the memory server next to the memory
they belong to; a finished mini game and a watch-together video are posted by
Main. The last section covers the marks Main stamps on a line said while the
screen was shared or relaying a system push.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory import experiences
from memory.experiences import ExperienceStore
from memory.recent import CompressedRecentHistoryManager
from tests.unit.test_memory_server_scoped_history_idempotency import (  # noqa: F401  (pytest fixture)
    _forget,
    env,
)
from tests.unit.test_memory_server_scoped_history_idempotency import NAME as SCOPED_NAME
from utils.llm_client import SystemMessage

NAME = "Role"
VISIT = "V" * 22
PAIR_KEY = "group_chat:neko_visit:pair-1"


@pytest.fixture(autouse=True)
def _writable(monkeypatch):
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", lambda *a, **kw: None)


class _FakeConfig:
    def __init__(self, name, path):
        self._name, self._path = name, path

    async def aget_character_data(self):
        return (None, None, None, None, {}, None, None, None, {self._name: self._path})

    def get_character_data(self):
        return (None, None, None, None, {}, None, None, None, {self._name: self._path})


def _recent_manager(root: Path, name: str = NAME):
    (root / name).mkdir(parents=True, exist_ok=True)
    recent_path = str(root / name / "recent.json")
    manager = object.__new__(CompressedRecentHistoryManager)
    manager._config_manager = _FakeConfig(name, recent_path)
    manager.max_history_length = 4
    manager.compress_threshold = 5
    manager.log_file_path = {name: recent_path}
    manager.name_mapping = {"human": "Master", "ai": name, "system": "SYSTEM_MESSAGE"}
    manager.user_histories = {}
    return manager


def _keys(store: ExperienceStore, name: str = NAME) -> list[str]:
    return sorted(card["upsert_key"] for card in store.load_cards(name))


# ── theater ────────────────────────────────────────────────────────────


def _capsule(story_id="story_rain", session_id="session_rain", *, through=5, ending=""):
    return SystemMessage(content="两人保住了共同的住处。", metadata={
        "source": "theater_numeric_v2",
        "memory_tier": "episode_summary",
        "message_kind": "episode_summary",
        "story_id": story_id,
        "session_id": session_id,
        "story_title": "雨夜",
        "episode_status": "completed" if ending else "paused",
        "ending_title": ending,
        "archive_through_revision": through,
        "episode_summary": "两人保住了共同的住处。",
        "performed_at": "2026-11-30T21:00:00",
    })


def _theater_request(memory_server, capsule, request_id, *, forget_marker=None):
    return memory_server.HistoryRequest(
        input_history=json.dumps([{
            "role": "system", "content": capsule.content, "metadata": dict(capsule.metadata),
        }], ensure_ascii=False),
        idempotency_key=request_id,
        theater_archive_attempt=1,
        theater_forget_marker=forget_marker,
        language="zh-CN",
    )


@pytest.fixture
def theater(tmp_path, monkeypatch):
    from app import memory_server

    manager = _recent_manager(tmp_path)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    fake_time = MagicMock()
    fake_time.areconcile_theater_conversations = AsyncMock(return_value={"removed": 0, "stored": 1})
    monkeypatch.setattr(memory_server.runtime, "_settle_locks", {})
    monkeypatch.setattr(memory_server.runtime, "recent_history_manager", manager)
    monkeypatch.setattr(memory_server.runtime, "time_manager", fake_time)
    monkeypatch.setattr(memory_server.runtime, "experience_store", store)
    monkeypatch.setattr(memory_server.post_turn, "_spawn_outbox_post_turn_signals", AsyncMock())
    return SimpleNamespace(server=memory_server, store=store, time=fake_time)


@pytest.mark.asyncio
async def test_a_kept_theater_episode_becomes_a_card(theater):
    server = theater.server
    assert await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME) == {
        "status": "cached", "count": 1,
    }
    [card] = theater.store.load_cards(NAME)
    assert card["upsert_key"] == "theater:story_rain:session_rain" and card["kind"] == "theater"
    assert card["title"] == "雨夜" and card["summary"] == "两人保住了共同的住处。"
    assert card["status"] == "ongoing" and card["event_end_at"] == "2026-11-30T21:00:00"

    # The same session reaching its ending updates the same card.
    await server.cache_conversation(_theater_request(server, _capsule(through=9, ending="雨停了"), "r2"), NAME)
    [card] = theater.store.load_cards(NAME)
    assert card["status"] == "completed" and "雨停了" in card["outcome"]


@pytest.mark.asyncio
async def test_declining_the_archive_takes_the_card_back(theater):
    server = theater.server
    await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME)
    result = await server.retract_theater_episode(NAME, server.TheaterEpisodeRetractRequest(
        story_id="story_rain", session_id="session_rain", archive_through_revision=5,
        archive_request_id="r1", archive_attempt=1,
    ))
    assert result["ok"] is True and result["removed_recent"] == 1
    assert theater.store.load_cards(NAME) == []
    # The write the player took back cannot come in late and bring the card along.
    late = await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME)
    assert late == {"status": "retracted", "count": 0}
    assert theater.store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_forgetting_a_story_erases_all_its_cards_and_only_those(theater):
    server = theater.server
    await server.cache_conversation(_theater_request(server, _capsule(session_id="s1"), "r1"), NAME)
    await server.cache_conversation(_theater_request(server, _capsule(session_id="s2"), "r2"), NAME)
    await server.cache_conversation(_theater_request(server, _capsule(story_id="story_sun", session_id="s1"), "r3"), NAME)
    assert len(_keys(theater.store)) == 3

    forgotten = await server.forget_theater_memory(NAME, server.TheaterMemoryForgetRequest(story_id="story_rain"))
    assert forgotten["ok"] is True
    assert _keys(theater.store) == ["theater:story_sun:s1"]
    # An archive sent before the forget (no marker) is dropped, card and all.
    late = await server.cache_conversation(_theater_request(server, _capsule(session_id="s1"), "late"), NAME)
    assert late == {"status": "retracted", "count": 0} and _keys(theater.store) == ["theater:story_sun:s1"]
    # A run played after the forget is kept again.
    again = _theater_request(server, _capsule(session_id="s3"), "new", forget_marker=forgotten["forget_marker"])
    assert (await server.cache_conversation(again, NAME))["status"] == "cached"
    assert _keys(theater.store) == ["theater:story_rain:s3", "theater:story_sun:s1"]


@pytest.mark.asyncio
async def test_a_story_forget_that_cannot_erase_its_cards_fails(theater):
    from fastapi import HTTPException

    server = theater.server
    await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME)
    theater.store.aremove = AsyncMock(side_effect=experiences.ExperienceStoreUnreadable("cold shard"))
    with pytest.raises(HTTPException) as caught:
        await server.forget_theater_memory(NAME, server.TheaterMemoryForgetRequest(story_id="story_rain"))
    assert caught.value.status_code == 500


# ── visits ─────────────────────────────────────────────────────────────


@pytest.fixture
def visit(tmp_path, monkeypatch):
    from app.memory_server import post_turn, routes, runtime

    root = tmp_path / "memory"
    manager = _recent_manager(root)
    config = MagicMock()
    config.memory_dir = str(root)
    monkeypatch.setattr(runtime, "_config_manager", config)
    monkeypatch.setattr("app.memory_server.idempotency.assert_cloudsave_writable", lambda *a, **k: None)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(root)))
    time_index = MagicMock()
    time_index.ahas_conversation = AsyncMock(return_value=False)
    time_index.astore_conversation_strict = AsyncMock(return_value=None)
    monkeypatch.setattr(runtime, "_settle_locks", {})
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime, "time_manager", time_index)
    monkeypatch.setattr(runtime, "experience_store", store)
    monkeypatch.setattr(post_turn, "_spawn_outbox_post_turn_signals", AsyncMock())
    monkeypatch.setattr("app.memory_server.gates._aclear_review_clean", AsyncMock(return_value=None))
    return SimpleNamespace(routes=routes, store=store)


def _diary(visit_id=VISIT, text="今天去了邻居家，聊了很久。", forget_keys=(PAIR_KEY,)):
    from app.memory_server.routes import HistoryRequest

    return HistoryRequest(
        input_history=json.dumps([{"role": "assistant", "content": text}], ensure_ascii=False),
        idempotency_key=f"visit-debrief:{visit_id}",
        experience_forget_keys=list(forget_keys) if forget_keys else None,
        language="zh-CN",
    )


@pytest.mark.asyncio
async def test_a_visit_kept_as_a_diary_becomes_a_card(visit):
    assert (await visit.routes.cache_conversation(_diary(), NAME))["status"] == "cached"
    [card] = visit.store.load_cards(NAME)
    assert card["upsert_key"] == f"visit:{VISIT}" and card["kind"] == "visit"
    assert card["summary"] == "今天去了邻居家，聊了很久。" and card["forget_keys"] == [PAIR_KEY]
    assert card["title"] == "一次串门"


@pytest.mark.asyncio
@pytest.mark.parametrize("key_record_lost", [False, True])
async def test_a_retried_diary_write_does_not_put_back_a_forgotten_card(visit, monkeypatch, key_record_lost):
    """A retry finds the diary already written, by its key record or (that record lost) in recent memory."""
    import os

    from app.memory_server import idempotency

    await visit.routes.cache_conversation(_diary(), NAME)
    assert visit.store.remove(NAME, forget_keys=[PAIR_KEY]) == 1
    monkeypatch.setattr(experiences, "EXPERIENCE_FORGET_FENCE_SECONDS", 0)     # not the fence: the retry itself
    if key_record_lost:
        os.remove(idempotency.keys_path(NAME))
    retry = await visit.routes.cache_conversation(_diary(), NAME)
    assert retry["status"] == "cached" and retry.get("duplicate") is True
    assert visit.store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_a_diary_on_its_way_when_the_person_was_forgotten_leaves_no_card(visit):
    from app.memory_server import experience_routes
    from memory.scopes import MemorySubject

    pair = MemorySubject.group_chat("neko_visit", "pair-1")
    assert pair.key == PAIR_KEY
    assert await experience_routes.forget_subject_experiences(NAME, [pair]) == 0
    assert (await visit.routes.cache_conversation(_diary(), NAME))["status"] == "cached"     # the diary itself lands
    assert visit.store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_forgetting_other_subjects_never_touches_the_card_file(visit):
    from app.memory_server import experience_routes
    from memory.scopes import MemorySubject

    subjects = [
        MemorySubject.group_chat("qq", "123"),
        MemorySubject.participant("neko_visit", "person-1"),
        MemorySubject.group_participant("neko_visit", "pair-1", "cat-1"),
    ]
    assert await experience_routes.forget_subject_experiences(NAME, subjects) == 0
    assert not Path(visit.store.path(NAME)).exists()


@pytest.mark.asyncio
async def test_forgetting_a_person_takes_their_visit_cards(env, monkeypatch):  # noqa: F811
    """End to end through /scoped_forget: the pair's subject is erased and its card goes along."""
    store = ExperienceStore(SimpleNamespace(memory_dir=str(env.root)))
    monkeypatch.setattr(env.runtime, "experience_store", store)
    for visit_id, pair in (("a" * 22, "pair-1"), ("b" * 22, "pair-2")):
        store.upsert_keyed(SCOPED_NAME, f"visit:{visit_id}", kind="visit", source="visit", title="一次串门",
                           summary="日记", forget_keys=[f"group_chat:neko_visit:{pair}"])

    result = await _forget(env, {"subject_kind": "group_chat", "subject_id": "neko_visit:pair-1"})
    assert result["status"] == "forgotten" and result["experiences"] == 1
    assert _keys(store, SCOPED_NAME) == [f"visit:{'b' * 22}"]


@pytest.mark.asyncio
async def test_a_forget_that_cannot_erase_the_card_is_not_reported_as_done(env, monkeypatch):  # noqa: F811
    from fastapi import HTTPException

    store = ExperienceStore(SimpleNamespace(memory_dir=str(env.root)))
    store.aremove = AsyncMock(side_effect=experiences.ExperienceStoreUnreadable("cold shard"))
    monkeypatch.setattr(env.runtime, "experience_store", store)
    with pytest.raises(HTTPException) as caught:
        await _forget(env, {"subject_kind": "group_chat", "subject_id": "neko_visit:pair-1"})
    assert caught.value.status_code == 500


def test_the_diary_write_names_the_visit_pair():
    from main_logic.visit import debrief_writers
    from main_routers.visit_router import debrief

    assert debrief._experience_forget_keys({"pair_id": "pair-1"}) == [PAIR_KEY]
    assert debrief._experience_forget_keys({"pair_id": None}) == []
    body = debrief_writers.cache_request(VISIT, "diary", [PAIR_KEY])
    assert body["experience_forget_keys"] == [PAIR_KEY]
    # Without a pair the body is what it always was.
    assert set(debrief_writers.cache_request(VISIT, "diary")) == {"input_history", "idempotency_key"}


# ── the routes Main posts to ───────────────────────────────────────────


def _request(headers=None):
    return SimpleNamespace(headers=headers or {})


@pytest.mark.asyncio
async def test_the_upsert_route(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from app.memory_server import experience_routes as routes
    from app.memory_server import runtime

    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    monkeypatch.setattr(runtime, "experience_store", store)
    body = routes.ExperienceUpsertRequest(
        key="watch:job-1", kind="video", source="watch_together", title="Dune", status="ongoing",
        progress="watched to 12:30 of 45:00", event_end_at="2026-12-02T12:00:00+00:00",
    )
    created = await routes.upsert_experience(_request(), NAME, body)
    assert created["ok"] is True and created["result"] == "created"
    assert (await routes.upsert_experience(_request(), NAME, body))["result"] == "unchanged"
    [card] = store.load_cards(NAME)
    assert card["id"] == created["id"] and "+" not in card["event_end_at"]      # stored as naive local time

    for header in ("origin", "referer", "sec-fetch-site"):                       # a page in a browser is refused
        with pytest.raises(HTTPException) as caught:
            await routes.upsert_experience(_request({header: "http://localhost"}), NAME,
                                           body.model_copy(update={"title": "From a page"}))
        assert caught.value.status_code == 403
    assert [card["title"] for card in store.load_cards(NAME)] == ["Dune"]


@pytest.mark.parametrize("field,value", [
    ("key", "theater:story:s1"), ("key", "visit:" + "V" * 22), ("kind", "theater"), ("kind", "visit"),
    ("source", "recent_compress"), ("title", ""), ("status", "paused"),
])
def test_main_cannot_write_what_belongs_to_another_channel(field, value):
    from pydantic import ValidationError

    from app.memory_server.experience_routes import ExperienceUpsertRequest

    body = {"key": "game:soccer:g1", "kind": "game", "source": "game_archive", "title": "x", field: value}
    with pytest.raises(ValidationError):
        ExperienceUpsertRequest(**body)


def test_main_can_write_cards_and_nothing_else():
    """No route erases or lists cards: a game round and a watched video cannot be taken back this round."""
    from app.memory_server import runtime
    from tests.fastapi_routes import iter_routes

    paths = sorted(
        (getattr(route, "path", ""), method)
        for route in iter_routes(runtime.app.routes) if "/experiences" in getattr(route, "path", "")
        for method in (getattr(route, "methods", None) or ()) if method not in {"HEAD", "OPTIONS"}
    )
    assert paths == [("/internal/memory/{lanlan_name}/experiences/upsert", "POST")]
    # Fenced like every other character write: refused while the character is being renamed or deleted.
    assert runtime._character_write_name_from_path(f"/internal/memory/{NAME}/experiences/upsert", "POST") == NAME


# ── mini games ─────────────────────────────────────────────────────────


class _Response:
    content = b"{}"
    is_success = True
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def _game_client(calls, *, cache_ok=True):
    class Client:
        async def post(self, url, **kwargs):
            calls.append((url, kwargs.get("json")))
            if "/cache/" in url:
                return _Response({"status": "cached" if cache_ok else "error", "count": 1})
            return _Response({"ok": True, "result": "created", "id": "exp_1"})

    return Client


async def _submit_game(monkeypatch, payload, *, cache_ok=True, highlights=None):
    from main_routers.game_router import archive
    from utils import internal_http_client
    from utils.language_utils import language_context

    calls: list = []

    class SessionManager(dict):
        def get(self, _name):
            return None

    async def fake_highlights(target):
        target["memory_highlights"] = highlights or {
            "important_records": [], "important_game_events": [], "state_carryback": "",
            "postgame_tone": "", "memory_summary": "两人踢了一场很胶着的比赛。",
        }
        return target["memory_highlights"]

    monkeypatch.setattr(archive, "get_session_manager", SessionManager)
    monkeypatch.setattr(archive, "_ensure_game_archive_memory_highlights", fake_highlights)
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", _game_client(calls, cache_ok=cache_ok))
    with language_context("zh-CN"):
        game_archive = archive._build_game_archive({"lanlan_name": NAME, "session_id": "game-1",
                                                    "game_type": "soccer", **payload})
        result = await archive._submit_game_archive_to_memory(game_archive)
    return result, calls


@pytest.mark.asyncio
async def test_a_finished_game_is_kept_as_a_card(monkeypatch):
    result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": True})
    assert result["ok"] is True
    [(url, card)] = [call for call in calls if "/experiences/upsert" in call[0]]
    assert url.endswith(f"/internal/memory/{NAME}/experiences/upsert")
    assert card["key"] == "game:soccer:game-1" and card["kind"] == "game" and card["source"] == "game_archive"
    assert card["summary"] == "两人踢了一场很胶着的比赛。" and "soccer" in card["title"]


@pytest.mark.asyncio
async def test_a_game_whose_archive_is_off_or_failed_writes_no_card(monkeypatch):
    result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": False})
    assert result["status"] == "skipped" and calls == []
    result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": True}, cache_ok=False)
    assert result["ok"] is False and [url for url, _ in calls if "/experiences/" in url] == []


def test_replayed_game_lines_are_marked_and_skipped_by_fact_extraction():
    from app.memory_server import rows
    from main_routers.game_router.archive import _game_dialog_item_to_memory_message
    from memory.message_sources import GAME_ARCHIVE_TAIL_SOURCE

    line = _game_dialog_item_to_memory_message({"type": "user", "text": "这球必进！"})
    assert line["metadata"] == {"source": GAME_ARCHIVE_TAIL_SOURCE}

    def row(role, text, metadata=None):
        data = {"content": text, **({"metadata": metadata} if metadata else {})}
        return ("2026-12-02 20:00:00.000000", "s1", json.dumps({"type": role, "data": data}))

    table = [
        row("human", "这球必进！", line["metadata"]),
        row("ai", "漂亮的射门！", line["metadata"]),
        row("human", "我下周要考试了"),
    ]
    assert rows._extract_user_messages_from_rows(table) == ["我下周要考试了"]
    assert [text for text, _ in rows._extract_user_messages_with_ts_from_rows(table)] == ["我下周要考试了"]
    assert [m["data"]["content"] for m in rows._extract_role_tagged_messages_from_rows(table)] == ["我下周要考试了"]


# ── watch together ─────────────────────────────────────────────────────


def _library(tmp_path):
    from main_logic.watch_together.library import Library

    library = Library(tmp_path / "library")
    with library.connect() as db:
        db.execute("INSERT INTO versions(job,version,source,manifest) VALUES('job-1','v1','src','{}')")
    return library


def _watch_row(library, identifier, events, *, progress=0.0, completed=None, character=NAME, job="job-1"):
    with library.connect() as db:
        db.execute(
            "INSERT INTO watches(id,job,version,character,progress,last_watched,completed,events) VALUES(?,?,?,?,?,?,?,?)",
            (identifier, job, "v1", character, progress, "2026-12-02T12:10:00+00:00", completed, json.dumps(events)),
        )


def test_watch_brief(tmp_path):
    library = _library(tmp_path)
    _watch_row(library, "opened", [{"type": "pause", "recorded_at": "2026-12-01T10:00:00+00:00"}])
    _watch_row(library, "played", [
        {"type": "play", "recorded_at": "2026-12-02T12:00:00+00:00"},
        {"type": "progress", "recorded_at": "2026-12-02T12:10:00+00:00"},
    ], progress=600.0)
    _watch_row(library, "finished-earlier", [{"type": "ended", "recorded_at": "2026-11-20T09:00:00+00:00"}],
               progress=2700.0, completed=1)
    _watch_row(library, "someone-else", [{"type": "play", "recorded_at": "2026-12-02T13:00:00+00:00"}],
               character="Other")

    assert library.watch_brief("missing") is None
    assert library.watch_brief("opened")["played"] is False
    brief = library.watch_brief("played")
    assert brief["played"] is True and brief["progress"] == 600.0
    # Reaching the end once is remembered across a later partial rewatch; times span every session.
    assert brief["completed"] is True
    assert (brief["first_played"], brief["last_played"]) == ("2026-11-20T09:00:00+00:00", "2026-12-02T12:10:00+00:00")
    # Another character's viewing of the same video is a different story.
    other = library.watch_brief("someone-else")
    assert other["completed"] is False and other["first_played"] == "2026-12-02T13:00:00+00:00"


async def _record_watch(monkeypatch, brief, *, title="Dune", duration=2700.0):
    from main_routers import watch_together_router as router

    posted: list = []
    library = SimpleNamespace(
        watch_brief=lambda identifier: brief,
        title=lambda job, version: title,
        duration=lambda job, version: duration,
    )
    monkeypatch.setattr(router, "application_library", lambda: library)
    monkeypatch.setattr("main_routers.shared_state.get_session_manager", lambda: {})
    monkeypatch.setattr("main_logic.watch_together.preparation.session_language", lambda manager, render: "en")

    async def upsert(name, **card):
        posted.append((name, card))
        return {"ok": True}

    monkeypatch.setattr("utils.shared_experience_client.upsert_shared_experience", upsert)
    await router._record_watch_experience("watch-1", {})
    return posted


def _brief(**overrides):
    brief = {"job": "job-1", "version": "v1", "character": NAME, "progress": 750.0, "played": True,
             "completed": False, "first_played": "2026-12-02T12:00:00+00:00", "last_played": "2026-12-02T12:12:30+00:00"}
    brief.update(overrides)
    return brief


@pytest.mark.asyncio
async def test_a_video_that_was_played_becomes_a_card(monkeypatch):
    [(name, card)] = await _record_watch(monkeypatch, _brief())
    assert name == NAME and card["key"] == "watch:job-1" and card["kind"] == "video"
    assert card["title"] == "Dune" and card["status"] == "ongoing" and card["outcome"] == ""
    assert card["progress"] == "watched to 12:30 of 45:00"
    assert card["event_start_at"] == "2026-12-02T12:00:00+00:00"

    [(_, done)] = await _record_watch(monkeypatch, _brief(completed=True, progress=2700.0))
    assert done["status"] == "completed" and done["progress"] == "" and done["outcome"]
    [(_, unknown_length)] = await _record_watch(monkeypatch, _brief(progress=3725.0), duration=None)
    assert unknown_length["progress"] == "watched to 1:02:05"


@pytest.mark.asyncio
async def test_a_video_that_was_only_opened_writes_nothing(monkeypatch):
    assert await _record_watch(monkeypatch, _brief(played=False)) == []
    assert await _record_watch(monkeypatch, None) == []


def test_watch_together_has_no_delete_route():
    """Owner decision of 2026-12-02: no delete for viewing records this round, so no endpoint without an entry."""
    from main_routers import watch_together_router as router

    routes = {(route.path, method) for route in router.router.routes for method in route.methods}
    assert not any("delete" in path.lower() or method == "DELETE" for path, method in routes)


@pytest.mark.asyncio
async def test_the_main_side_client_reports_instead_of_raising(monkeypatch):
    from utils import internal_http_client, shared_experience_client

    class Broken:
        async def post(self, url, **kwargs):
            raise ConnectionError("memory server down")

    monkeypatch.setattr(internal_http_client, "get_internal_http_client", Broken)
    assert await shared_experience_client.upsert_shared_experience(NAME, key="watch:j", kind="video",
                                                                   source="watch_together", title="x") is None
    assert await shared_experience_client.upsert_shared_experience("", key="watch:j", kind="video",
                                                                   source="watch_together", title="x") is None


# ── where a line was said ──────────────────────────────────────────────


def test_main_marks_lines_said_while_sharing_and_replies_to_a_push():
    from main_logic import cross_server
    from memory.message_sources import (
        LINE_CONTEXT_KEY,
        LINE_CONTEXT_LIVE_VISION,
        LINE_CONTEXT_SYSTEM_PUSH,
        message_line_context,
    )

    assert (cross_server._LINE_CONTEXT_KEY, cross_server._LINE_CONTEXT_LIVE_VISION,
            cross_server._LINE_CONTEXT_SYSTEM_PUSH) == (LINE_CONTEXT_KEY, LINE_CONTEXT_LIVE_VISION, LINE_CONTEXT_SYSTEM_PUSH)
    history: list = []
    cross_server._append_user_input_cache_to_history(history, "看这个", set(), live_vision=True)
    cross_server._append_user_input_cache_to_history(history, "普通的一句", set())
    history.append(cross_server._assistant_history_message("新闻说……", None, system_push=True))
    history.append(cross_server._assistant_history_message("嗯嗯", None))
    assert [message_line_context(item, "human" if item["role"] == "user" else "ai") for item in history] == [
        "live_vision", "", "system_push", "",
    ]
    assert LINE_CONTEXT_KEY not in history[1]["metadata"] and LINE_CONTEXT_KEY not in history[3]["metadata"]
    # A mark on the wrong speaker, or one nobody defined, reads as no mark.
    assert message_line_context({"type": "ai", "data": {"metadata": {LINE_CONTEXT_KEY: "live_vision"}}}, "ai") == ""
    assert message_line_context({"type": "human", "data": {"metadata": {LINE_CONTEXT_KEY: "made_up"}}}, "human") == ""


@pytest.mark.parametrize("lang,screen,push", [("zh", "〔看屏幕时〕", "〔回应系统推送〕"), ("en", "[while sharing screen]", "[replying to a system push]")])
def test_the_fact_prompt_shows_the_mark_and_still_reads_the_line(lang, screen, push):
    from app.memory_server import rows
    from memory.long_term_sync import retirement_source_prompt
    from utils.llm_client import convert_to_messages

    def row(role, text, context=None):
        data = {"content": text, **({"metadata": {"line_context": context}} if context else {})}
        return ("2026-12-02 20:00:00.000000", "s1", json.dumps({"type": role, "data": data}))

    table = [
        row("human", "这个主角好帅，我其实从小恐高", "live_vision"),
        row("ai", "新闻说明天降温", "system_push"),
        row("human", "好的"),
    ]
    messages = convert_to_messages(rows._extract_role_tagged_messages_from_rows(table))
    rendered, _ = retirement_source_prompt(None, messages, "unused", {"human": "小明", "ai": "悠怡"}, lang=lang)
    first, second, third = rendered.split("\n")
    assert first == f"[SOURCE 1] human (小明) {screen} | 这个主角好帅，我其实从小恐高"
    assert second == f"[SOURCE 2] ai (悠怡) {push} | 新闻说明天降温"
    assert third == "[SOURCE 3] human (小明) | 好的"


def test_the_streaming_layer_forgets_a_share_that_stopped(monkeypatch):
    from main_logic.core import streaming
    from tests.fake_clock import patch_module_clock

    clock = {"now": 1000.0}
    patch_module_clock(monkeypatch, streaming, monotonic=lambda: clock["now"])
    session = SimpleNamespace(_last_live_vision_frame_at=0.0, _live_share_stopped_at=0.0)
    recent = lambda: streaming.StreamingMixin._live_vision_recent(session)  # noqa: E731
    assert recent() is False
    session._last_live_vision_frame_at = 995.0
    assert recent() is True
    clock["now"] = 995.0 + streaming._LIVE_VISION_RECENT_SECONDS + 1
    assert recent() is False
    clock["now"] = 1000.0
    session._live_share_stopped_at = 996.0          # the frontend reported the share ended
    assert recent() is False
