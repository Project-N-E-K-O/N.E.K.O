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
from unittest.mock import AsyncMock, MagicMock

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


def _capsule(story_id="story_rain", session_id="session_rain", *, through=5, ending="",
             performed_at="2026-11-30T21:00:00", summary="两人保住了共同的住处。"):
    return SystemMessage(content=summary, metadata={
        "source": "theater_numeric_v2",
        "memory_tier": "episode_summary",
        "message_kind": "episode_summary",
        "story_id": story_id,
        "session_id": session_id,
        "story_title": "雨夜",
        "episode_status": "completed" if ending else "paused",
        "ending_title": ending,
        "archive_through_revision": through,
        "episode_summary": summary,
        "performed_at": performed_at,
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


async def _archive_twice_then_decline_the_second(theater):
    """Paused at revision 5 on the 30th, finished at revision 9 on the 3rd; the second archive is declined."""
    server = theater.server
    await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME)
    await server.cache_conversation(
        _theater_request(server, _capsule(through=9, ending="雨停了", performed_at="2026-12-03T22:00:00",
                                          summary="雨停之后两人搬去了新家。"), "r2"), NAME,
    )
    [card] = theater.store.load_cards(NAME)
    assert card["status"] == "completed" and card["event_end_at"] == "2026-12-03T22:00:00"
    assert card["summary"] == "雨停之后两人搬去了新家。"
    return await server.retract_theater_episode(NAME, server.TheaterEpisodeRetractRequest(
        story_id="story_rain", session_id="session_rain", archive_through_revision=9,
        archive_request_id="r2", archive_attempt=1,
    ))


@pytest.mark.asyncio
async def test_declining_a_later_archive_puts_the_card_back_to_the_earlier_one(theater):
    result = await _archive_twice_then_decline_the_second(theater)
    assert result["ok"] is True
    [card] = theater.store.load_cards(NAME)
    assert card["status"] == "ongoing" and card["outcome"] == ""
    # What it says is the earlier episode again, with nothing left of the declined one.
    assert card["summary"] == "两人保住了共同的住处。" and "新家" not in card["text"]
    # Its date too: the card must not stay findable under the day of the declined episode.
    assert (card["event_start_at"], card["event_end_at"]) == ("2026-11-30T21:00:00", "2026-11-30T21:00:00")


@pytest.mark.asyncio
async def test_a_decline_that_cannot_put_the_card_back_fails(theater):
    """Reported as done, the card would go on telling the episode the player declined."""
    from fastapi import HTTPException

    real_upsert = theater.store.aupsert_keyed
    calls = {"count": 0}

    async def fail_the_third(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] >= 3:                    # the two archives land, the write-back does not
            raise OSError("disk full")
        return await real_upsert(*args, **kwargs)

    theater.store.aupsert_keyed = fail_the_third
    with pytest.raises(HTTPException) as caught:
        await _archive_twice_then_decline_the_second(theater)
    assert caught.value.status_code == 500


@pytest.mark.asyncio
async def test_a_first_archive_whose_card_cannot_be_written_still_keeps_the_capsule(theater, tmp_path):
    server = theater.server
    theater.store.aupsert_keyed = AsyncMock(side_effect=OSError("disk full"))
    assert (await server.cache_conversation(_theater_request(server, _capsule(), "r1"), NAME))["status"] == "cached"
    # Read back from the file, not from what the request left in memory.
    on_disk = json.dumps(json.loads((tmp_path / NAME / "recent.json").read_text(encoding="utf-8")), ensure_ascii=False)
    assert "session_rain" in on_disk and "两人保住了共同的住处。" in on_disk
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
    removed = visit.store.remove(NAME, forget_keys=[PAIR_KEY])
    assert removed == 1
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
async def test_a_diary_that_names_no_one_gets_no_card(visit):
    """Main leaves the pair out once the person was forgotten; an untagged card could never be erased with them."""
    assert (await visit.routes.cache_conversation(_diary(forget_keys=()), NAME))["status"] == "cached"
    assert visit.store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_forgetting_another_scope_of_the_pair_leaves_the_card(visit):
    """A card has no scope of its own: it belongs to the subject's default one."""
    from app.memory_server import experience_routes
    from memory.scopes import MemorySubject

    await visit.routes.cache_conversation(_diary(), NAME)
    narrower = MemorySubject.create("group_chat", "neko_visit:pair-1", scope="group_chat:neko_visit:pair-1:thread-9")
    assert narrower.key == PAIR_KEY and narrower.scope != narrower.key
    assert await experience_routes.forget_subject_experiences(NAME, [narrower]) == 0
    assert len(visit.store.load_cards(NAME)) == 1
    assert await experience_routes.forget_subject_experiences(NAME, [MemorySubject.group_chat("neko_visit", "pair-1")]) == 1
    assert visit.store.load_cards(NAME) == []


@pytest.mark.asyncio
async def test_forgetting_other_subjects_never_touches_the_card_file(visit):
    from app.memory_server import experience_routes
    from memory.scopes import MemorySubject

    # Non-card subjects (group_participant, neko_visit participant, and non-default
    # narrower group_chat scopes) must never touch shared_experiences.json. Default-scope
    # external group_chat/participant subjects now carry channel digest cards and fence
    # on forget.
    subjects = [
        MemorySubject.create("group_chat", "qq:123", scope="group_chat:qq:123:narrow"),
        MemorySubject.participant("neko_visit", "person-1"),
        MemorySubject.group_participant("neko_visit", "pair-1", "cat-1"),
        MemorySubject.group_participant("qq", "123", "u1"),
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


_VISIT_STATE = {"pair_id": "pair-1", "peer_uid": "peer", "own_uid": "me", "own_char_uid": "char"}


def _forget_state(monkeypatch, answer):
    """Stub what Main reads to tell whether this pair is being (or was) forgotten; returns the calls made."""
    from main_logic.visit import memory_bridge
    from main_routers.visit_router import runtime as visit_runtime

    asked: list = []

    async def forget_in_progress(config_dir, own_char_uid, peer_uid, *, own_uid):
        asked.append((config_dir, own_char_uid, peer_uid, own_uid))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(memory_bridge, "forget_in_progress", forget_in_progress)
    monkeypatch.setattr(visit_runtime, "runtime_deps", lambda: SimpleNamespace(config_dir=lambda: "cfg"))
    return asked


@pytest.mark.asyncio
async def test_the_diary_names_the_visit_pair(monkeypatch):
    from main_routers.visit_router import debrief

    asked = _forget_state(monkeypatch, False)
    assert await debrief._experience_forget_keys(_VISIT_STATE) == [PAIR_KEY]
    assert asked == [("cfg", "char", "peer", "me")]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, OSError("unreadable")])
async def test_a_diary_for_someone_being_forgotten_names_no_one(monkeypatch, answer):
    """A diary commit retries with no cap; long after the forget it must still not write a card."""
    from main_routers.visit_router import debrief

    _forget_state(monkeypatch, answer)
    assert await debrief._experience_forget_keys(_VISIT_STATE) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("wiped", ["pair_id", "peer_uid"])
async def test_a_diary_whose_visit_no_longer_says_who_it_was_with_names_no_one(monkeypatch, wiped):
    """A finished forget nulls the peer fields of the visit; nothing is left to ask about."""
    from main_routers.visit_router import debrief

    asked = _forget_state(monkeypatch, False)
    assert await debrief._experience_forget_keys({**_VISIT_STATE, wiped: None}) == []
    assert asked == []


def test_the_diary_request_carries_the_pair():
    from main_logic.visit import debrief_writers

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
        progress="watched to 12:30 of 45:00", event_end_at="2026-12-02T12:00:00+05:00",
    )
    created = await routes.upsert_experience(_request(), NAME, body)
    assert created["ok"] is True and created["result"] == "created"
    assert (await routes.upsert_experience(_request(), NAME, body))["result"] == "unchanged"
    [card] = store.load_cards(NAME)
    # Stored as naive local time: the moment the request named, without its offset. (The
    # request's offset is one no CI machine runs in, so dropping it unconverted shows.)
    from datetime import datetime

    stored = datetime.fromisoformat(card["event_end_at"])
    assert card["id"] == created["id"] and stored.tzinfo is None
    assert stored == datetime.fromisoformat("2026-12-02T12:00:00+05:00").astimezone().replace(tzinfo=None)

    # Main numbers its writes; one that arrives after a later one is refused.
    later = body.model_copy(update={"status": "completed", "progress": "", "writer": "main-1", "sequence": 8})
    assert (await routes.upsert_experience(_request(), NAME, later))["result"] == "updated"
    earlier = body.model_copy(update={"progress": "watched to 20:00 of 45:00", "writer": "main-1", "sequence": 7})
    assert (await routes.upsert_experience(_request(), NAME, earlier))["result"] == "stale"
    assert store.load_cards(NAME)[0]["status"] == "completed"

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


async def _submit_game(monkeypatch, payload, *, cache_ok=True, highlights=None, archive_fields=None):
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
        game_archive.update(archive_fields or {})
        result = await archive._submit_game_archive_to_memory(game_archive)
    return result, calls


@pytest.mark.asyncio
async def test_a_finished_game_is_kept_as_a_card(monkeypatch):
    played = {"created_at": "2026-11-20T20:00:00", "ended_at": "2026-11-20T20:25:00"}
    result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": True}, archive_fields=played)
    assert result["ok"] is True
    [(url, card)] = [call for call in calls if "/experiences/upsert" in call[0]]
    assert url.endswith(f"/internal/memory/{NAME}/experiences/upsert")
    assert card["key"] == "game:soccer:game-1" and card["kind"] == "game" and card["source"] == "game_archive"
    assert card["summary"] == "两人踢了一场很胶着的比赛。" and "soccer" in card["title"]
    # The card is dated by the round, days ago here, not by the moment its archive is submitted.
    assert (card["event_start_at"], card["event_end_at"]) == ("2026-11-20T20:00:00", "2026-11-20T20:25:00")


def test_archive_times_become_the_times_the_card_route_takes():
    from datetime import datetime

    from main_routers.game_router.archive import _archive_time_iso

    assert _archive_time_iso(1796000000) == datetime.fromtimestamp(1796000000).isoformat(timespec="seconds")
    assert _archive_time_iso(1796000000.75) == datetime.fromtimestamp(1796000000.75).isoformat(timespec="seconds")
    assert _archive_time_iso("2026-12-01T20:00:00") == "2026-12-01T20:00:00"
    for nothing in (None, "", "yesterday", True, [], float("inf")):
        assert _archive_time_iso(nothing) is None


@pytest.mark.asyncio
async def test_a_game_without_a_summary_is_kept_by_the_records_its_archive_holds(monkeypatch):
    """The highlight step failed or the game reports no summary: the round still happened."""
    highlights = {"important_records": ["小明说这球必进", "悠怡扑出了点球", "第三条不用"],
                  "important_game_events": ["不该用到"], "state_carryback": "", "postgame_tone": "",
                  "memory_summary": ""}
    _result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": True}, highlights=highlights)
    [(_url, card)] = [call for call in calls if "/experiences/upsert" in call[0]]
    assert card["summary"] == "小明说这球必进 悠怡扑出了点球"

    events_only = {**highlights, "important_records": []}
    _result, calls = await _submit_game(monkeypatch, {"soccer_game_memory_archive_enabled": True}, highlights=events_only)
    [(_url, card)] = [call for call in calls if "/experiences/upsert" in call[0]]
    assert card["summary"] == "不该用到"


@pytest.mark.asyncio
async def test_a_game_card_that_could_not_be_written_leaves_the_archive_as_it_is(monkeypatch):
    """The exit waits for the archive, not the card; the card is asked for once."""
    from main_routers.game_router import archive
    from utils import internal_http_client
    from utils.language_utils import language_context

    calls: list = []

    class Client:
        async def post(self, url, **kwargs):
            calls.append(url)
            if "/cache/" in url:
                return _Response({"status": "cached", "count": 1})
            raise ConnectionError("memory server restarting")

    class SessionManager(dict):
        def get(self, _name):
            return None

    async def highlights(target):
        target["memory_highlights"] = {"important_records": [], "important_game_events": [], "state_carryback": "",
                                       "postgame_tone": "", "memory_summary": "两人踢了一场很胶着的比赛。"}
        return target["memory_highlights"]

    monkeypatch.setattr(archive, "get_session_manager", SessionManager)
    monkeypatch.setattr(archive, "_ensure_game_archive_memory_highlights", highlights)
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", Client)
    with language_context("zh-CN"):
        game = archive._build_game_archive({"lanlan_name": NAME, "session_id": "game-1", "game_type": "soccer",
                                            "soccer_game_memory_archive_enabled": True})
        first = await archive._submit_game_archive_to_memory(game)
        assert first["ok"] is True and game["memory_cached"] is True
        again = await archive._submit_game_archive_to_memory(game)
        assert again == first
    # One archive write and one request for the card; the archive that is already kept sends nothing more.
    assert sum("/cache/" in url for url in calls) == 1
    assert sum("/experiences/upsert" in url for url in calls) == 1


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
    assert brief["progress_sequence"] is None  # Unnumbered legacy events.
    # Reaching the end once is remembered across a later partial rewatch; times span every session.
    assert brief["completed"] is True
    assert (brief["first_played"], brief["last_played"]) == ("2026-11-20T09:00:00+00:00", "2026-12-02T12:10:00+00:00")
    # Another character's viewing of the same video is a different story.
    other = library.watch_brief("someone-else")
    assert other["completed"] is False and other["first_played"] == "2026-12-02T13:00:00+00:00"


def test_partial_rewatch_keeps_the_version_that_reached_the_end(tmp_path):
    library = _library(tmp_path)
    with library.connect() as db:
        db.execute("INSERT INTO versions(job,version,source,manifest) VALUES('job-1','v2','src','{}')")
    first = library.start_watch("job-1", "v1", NAME)
    library.record_watch(first, 19, {"type": "ended"})
    second = library.start_watch("job-1", "v2", NAME)
    library.record_watch(second, 1, {"type": "play"})
    other = library.start_watch("job-1", "v2", "Other")
    library.record_watch(other, 30, {"type": "ended"})

    brief = library.watch_brief(second)
    assert brief["completed"] and brief["completed_version"] == "v1"
    assert brief["version"] == "v2" and brief["progress"] == 1
    library.record_watch(second, 7, {"type": "pause"})
    assert library.watch_brief(second)["completed_version"] == "v1"
    library.record_watch(second, 30, {"type": "ended"})
    assert library.watch_brief(first)["completed_version"] == "v2"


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


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same_watch", "replay", "ended", "both_ended", "unplayed", "failed"])
async def test_watch_card_reaches_store_before_an_earlier_save_finishes(tmp_path, monkeypatch, case):
    import asyncio
    from threading import Event

    from app.memory_server import experience_routes as routes, runtime
    from main_routers import watch_together_router as router
    from utils import internal_http_client

    library = _library(tmp_path)
    with library.connect() as db:
        db.execute("INSERT INTO versions(job,version,source,manifest) VALUES('job-1','v2','src','{}')")
        db.execute("INSERT INTO versions(job,version,source,manifest) VALUES('job-1','v3','src','{}')")
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    monkeypatch.setattr(runtime, "experience_store", store)
    monkeypatch.setattr(router, "application_library", lambda: library)
    monkeypatch.setattr(library, "title", lambda job, version: version)
    monkeypatch.setattr("main_routers.shared_state.get_session_manager", lambda: {})
    monkeypatch.setattr("main_logic.watch_together.preparation.session_language", lambda *args: "en")
    monkeypatch.setattr(router, "_watch_card_tail", [])
    state = {"_route_activation_id": "first"}
    monkeypatch.setattr(router, "_active_scene_state", lambda _: state)

    class Client:
        async def post(self, url, *, json, timeout):
            if case == "failed" and json["title"] == "v2":
                return _Response({"ok": False})
            body = routes.ExperienceUpsertRequest(**json)
            return _Response(await routes.upsert_experience(_request(), NAME, body))

    monkeypatch.setattr(internal_http_client, "get_internal_http_client", Client)

    async def watch(**fields):
        data = {"lanlan_name": NAME, **fields}
        return await router.watch(SimpleNamespace(headers={}, json=AsyncMock(return_value=data)))

    old = (await watch(action="start", job="job-1", version="v1"))["id"]
    await watch(id=old, position=8, event={"type": "progress"})
    loop, entered, release = asyncio.get_running_loop(), asyncio.Event(), Event()
    record = library.record_watch

    def save(identifier, *args):
        if identifier == old and args[0] == 19:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
        record(identifier, *args)

    monkeypatch.setattr(library, "record_watch", save)
    event = "ended" if case in {"ended", "both_ended"} else "exit"
    if case == "same_watch":
        event = "pause"
    late = asyncio.create_task(watch(id=old, position=19, event={"type": event}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        new = old
        if case != "same_watch":
            state = {"_route_activation_id": "second"}
            new = (await watch(action="start", job="job-1", version="v2"))["id"]
        if case != "unplayed":
            await watch(id=new, position=7, event={"type": "progress"})
        new_event = "ended" if case == "both_ended" else "pause"
        assert await watch(id=new, position=7, event={"type": new_event}) == {"ok": True}
        if router._watch_card_tail:
            await router._watch_card_tail[-1]
        early = store.load_cards(NAME)
        if case == "ended":
            # A still newer selection without any playback must not change the title.
            library.start_watch("job-1", "v3", NAME)
    finally:
        release.set()
        await late
        if router._watch_card_tail:
            await router._watch_card_tail[-1]
    if case == "same_watch":
        # A later switch projects the same history again with a fresh write
        # number. Its position must still agree with the early card.
        assert "0:07" in early[0]["progress"]
        await watch(action="start", job="job-1", version="v2")
        await router._watch_card_tail[-1]
        [reloaded] = store.load_cards(NAME)
        assert "0:07" in reloaded["progress"]
        return
    [final] = store.load_cards(NAME)
    if case in {"failed", "unplayed"}:
        assert not early and final["title"] == "v1" and "0:19" in final["progress"]
    elif case == "both_ended":
        # A late end for v1 cannot replace the more recent completed v2.
        assert early[0]["title"] == final["title"] == "v2"
        assert early[0]["status"] == final["status"] == "completed"
    else:
        assert len(early) == 1 and early[0]["title"] == "v2" and "0:07" in early[0]["progress"]
        if case == "ended":
            assert final["title"] == "v1" and final["status"] == "completed" and not final["progress"]
            brief = library.watch_brief(new)
            assert brief["version"] == "v2" and brief["progress"] == 7 and brief["completed_version"] == "v1"
        else:
            assert final["title"] == "v2" and "0:07" in final["progress"]


@pytest.mark.asyncio
@pytest.mark.parametrize("position", [58, 7])
async def test_late_card_timeout_cannot_replace_a_newer_progress_snapshot(tmp_path, monkeypatch, position):
    import asyncio
    from threading import Event

    from app.memory_server import experience_routes as routes, runtime
    from main_routers import watch_together_router as router
    from utils import internal_http_client

    library = _library(tmp_path)
    store = ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))
    monkeypatch.setattr(runtime, "experience_store", store)
    monkeypatch.setattr(router, "application_library", lambda: library)
    monkeypatch.setattr("main_routers.shared_state.get_session_manager", lambda: {})
    monkeypatch.setattr("main_logic.watch_together.preparation.session_language", lambda *args: "en")
    monkeypatch.setattr(router, "_watch_card_tail", [])
    state = {"_route_activation_id": "scene"}
    monkeypatch.setattr(router, "_active_scene_state", lambda _: state)
    sent, release_first, requests = asyncio.Event(), asyncio.Event(), []

    class Client:
        async def post(self, url, *, json, timeout):
            body = routes.ExperienceUpsertRequest(**json)
            requests.append(body)
            if len(requests) == 1:
                sent.set()
                await release_first.wait()
                raise TimeoutError
            return _Response(await routes.upsert_experience(_request(), NAME, body))

    monkeypatch.setattr(internal_http_client, "get_internal_http_client", Client)

    async def watch(**fields):
        data = {"lanlan_name": NAME, **fields}
        return await router.watch(SimpleNamespace(headers={}, json=AsyncMock(return_value=data)))

    identifier = (await watch(action="start", job="job-1", version="v1"))["id"]
    await watch(id=identifier, position=8, event={"type": "play"})
    loop, entered, release_save = asyncio.get_running_loop(), asyncio.Event(), Event()
    record = library.record_watch

    def save(watch_id, seconds, event):
        if seconds == 19:
            loop.call_soon_threadsafe(entered.set)
            assert release_save.wait(10)
        record(watch_id, seconds, event)

    monkeypatch.setattr(library, "record_watch", save)
    late = asyncio.create_task(watch(id=identifier, position=19, event={"type": "pause"}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await watch(id=identifier, position=44, event={"type": "pause"})
        await asyncio.wait_for(sent.wait(), 5)
        await watch(id=identifier, position=position, event={"type": "progress"})
    finally:
        release_save.set()
        await late
        release_first.set()
        if router._watch_card_tail:
            await router._watch_card_tail[-1]
    first, refreshed = requests
    assert "0:44" in first.progress and f"0:{position:02d}" in refreshed.progress
    # The first write timed out in Main but can still reach memory after the second.
    result = await routes.upsert_experience(_request(), NAME, first)
    [final] = store.load_cards(NAME)
    assert result["result"] == "stale" and final["progress"] == refreshed.progress
    with library.connect() as db:
        row = db.execute("SELECT events FROM watches WHERE id=?", (identifier,)).fetchone()
    assert first.sequence < refreshed.sequence == json.loads(row["events"])[-1]["_order"]


@pytest.mark.asyncio
async def test_the_watch_request_does_not_wait_for_the_card(monkeypatch):
    """The page is waiting for this answer; memory_server may take seconds."""
    import asyncio

    from main_routers import watch_together_router as router

    started, release, passes = asyncio.Event(), asyncio.Event(), []

    async def slow_write(identifier, data):
        passes.append((identifier, dict(data)))
        started.set()
        await release.wait()

    monkeypatch.setattr(router, "_record_watch_experience", slow_write)
    router._schedule_watch_experience("watch-1", {"event": 1})          # returns at once
    try:
        # A scheduler that never starts the write fails this test instead of hanging it.
        await asyncio.wait_for(started.wait(), timeout=5)
        assert passes == [("watch-1", {"event": 1})] and "watch-1" in router._watch_card_tasks
        # Two more events of the same viewing while that write runs: one more pass, not two more
        # requests, and it goes out with the fields of the latest one.
        router._schedule_watch_experience("watch-1", {"event": 2})
        router._schedule_watch_experience("watch-1", {"event": 3})
        task = router._watch_card_tasks["watch-1"]
    finally:
        release.set()                                                    # whatever failed, no write is left waiting
    await asyncio.wait_for(task, timeout=5)
    assert passes == [("watch-1", {"event": 1}), ("watch-1", {"event": 3})]
    assert "watch-1" not in router._watch_card_tasks and "watch-1" not in router._watch_card_dirty


@pytest.mark.asyncio
async def test_older_save_finishing_last_cannot_replace_a_pending_newer_order(monkeypatch):
    from main_routers import watch_together_router as router

    seen = []

    async def record(identifier, data):
        seen.append(data)

    monkeypatch.setattr(router, "_record_watch_experience", record)
    first, middle, last = [router._card_fields({"render_language": lang}) for lang in ("en", "ja", "ko")]
    for fields in (first, last, middle):
        router._schedule_watch_experience("one", fields)
    await router._watch_card_tasks["one"]
    assert seen == [last]


@pytest.mark.asyncio
async def test_a_write_left_behind_by_a_stopped_loop_does_not_block_the_next_one(monkeypatch):
    """A task of a loop that is gone never finishes; it must not make every later event a no-op."""
    from main_routers import watch_together_router as router

    stranded = SimpleNamespace(done=lambda: False, get_loop=object)     # a task of some other loop
    monkeypatch.setitem(router._watch_card_tasks, "watch-9", stranded)
    monkeypatch.setattr(router, "_watch_card_tail", [stranded])
    written = []

    async def write(identifier, data):
        written.append(identifier)

    monkeypatch.setattr(router, "_record_watch_experience", write)
    router._schedule_watch_experience("watch-9", {})
    task = router._watch_card_tasks["watch-9"]
    assert task is not stranded
    await task
    assert written == ["watch-9"] and "watch-9" not in router._watch_card_tasks


@pytest.mark.asyncio
async def test_writes_of_two_viewings_reach_memory_in_the_order_they_were_asked_for(monkeypatch):
    """Two viewings of one video share a card; the one that was left must not land after the one that replaced it."""
    import asyncio

    from main_routers import watch_together_router as router

    release_old, order = asyncio.Event(), []
    monkeypatch.setattr(router, "_watch_card_tail", [])

    async def write(identifier, data):
        if identifier == "watch-old":
            await release_old.wait()               # memory_server is slow for the first one
        order.append(identifier)

    monkeypatch.setattr(router, "_record_watch_experience", write)
    router._schedule_watch_experience("watch-old", {})
    router._schedule_watch_experience("watch-new", {})
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == []                             # the newer write waits behind the older one
    release_old.set()
    await router._watch_card_tasks["watch-new"]
    assert order == ["watch-old", "watch-new"]


@pytest.mark.asyncio
async def test_a_start_that_resumes_second_ends_the_viewing_the_first_one_began(monkeypatch):
    """Two starts overlap; by the time this one resumes, the other has already put its own viewing in place."""
    from main_routers import watch_together_router as router

    state = {"watch_together_id": "watch-a"}
    scheduled: list = []
    monkeypatch.setattr(router, "_active_scene_state", lambda data: state)
    monkeypatch.setattr(router, "_schedule_watch_experience", lambda identifier, data: scheduled.append(identifier))

    def start_watch(name, *args):
        state["watch_together_id"] = "watch-b"     # the other start finished while this one waited
        return "watch-c"

    monkeypatch.setattr(router, "_library_call", start_watch)

    async def body(_request):
        return {"action": "start", "job": "job-3", "version": "v1", "lanlan_name": NAME}

    monkeypatch.setattr(router, "_same_origin_object", body)
    assert await router.watch(SimpleNamespace()) == {"id": "watch-c"}
    assert scheduled == ["watch-b"] and state["watch_together_id"] == "watch-c"


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["pause", "ended", "exit"])
async def test_an_event_of_the_viewing_answers_before_its_card_is_written(monkeypatch, event):
    import asyncio

    from main_routers import watch_together_router as router

    release, written = asyncio.Event(), []

    async def slow_write(identifier, data):
        await release.wait()
        written.append(identifier)

    state = {"watch_together_id": "watch-1"}
    monkeypatch.setattr(router, "_active_scene_state", lambda data: state)
    monkeypatch.setattr(router, "_library_call", lambda name, *args: None)
    monkeypatch.setattr(router, "_count_watch_event", lambda *args: None)
    monkeypatch.setattr(router, "_record_watch_experience", slow_write)

    async def body(_request):
        return {"id": "watch-1", "position": 12.0, "event": {"type": event}}

    monkeypatch.setattr(router, "_same_origin_object", body)
    assert await asyncio.wait_for(router.watch(SimpleNamespace()), timeout=5) == {"ok": True}
    assert written == []                           # answered while memory_server is still busy
    task = router._watch_card_tasks["watch-1"]
    release.set()
    await task
    assert written == ["watch-1"]


@pytest.mark.asyncio
async def test_an_event_of_a_viewing_that_was_replaced_meanwhile_asks_for_no_write(monkeypatch):
    """Another video started while the record was being saved; the switch already asked for this viewing's last write."""
    from main_routers import watch_together_router as router

    state = {"watch_together_id": "watch-a"}
    scheduled: list = []
    monkeypatch.setattr(router, "_active_scene_state", lambda data: state)
    monkeypatch.setattr(router, "_count_watch_event", lambda *args: None)
    monkeypatch.setattr(router, "_schedule_watch_experience", lambda identifier, data: scheduled.append(identifier))

    def record_watch(name, *args):
        state["watch_together_id"] = "watch-b"     # the next video started while this one was being saved

    monkeypatch.setattr(router, "_library_call", record_watch)

    async def body(_request):
        return {"id": "watch-a", "position": 12.0, "event": {"type": "pause"}}

    monkeypatch.setattr(router, "_same_origin_object", body)
    assert await router.watch(SimpleNamespace()) == {"ok": True}
    assert scheduled == []


@pytest.mark.asyncio
async def test_starting_another_video_sets_its_flags_before_anything_can_wait(monkeypatch):
    from main_routers import watch_together_router as router

    state = {"watch_together_id": "watch-old", "watch_together_automatic": False}
    seen: list = []
    monkeypatch.setattr(router, "_active_scene_state", lambda data: state)
    monkeypatch.setattr(router, "_library_call", lambda name, *args: "watch-new")
    monkeypatch.setattr(router, "_schedule_watch_experience",
                        lambda identifier, data: seen.append((identifier, dict(state))))

    async def must_not_be_awaited(identifier, data):
        raise AssertionError("the start request must not wait for the previous video's card")

    monkeypatch.setattr(router, "_record_watch_experience", must_not_be_awaited)

    async def body(_request):
        return {"action": "start", "job": "job-2", "version": "v1", "lanlan_name": NAME, "automatic": True}

    monkeypatch.setattr(router, "_same_origin_object", body)
    assert await router.watch(SimpleNamespace()) == {"id": "watch-new"}
    # The previous video's card is asked for with the new video's id and flag already in place.
    assert seen == [("watch-old", {"watch_together_id": "watch-new", "watch_together_automatic": True})]


def test_watch_together_has_no_delete_route():
    """Owner decision of 2026-12-02: no delete for viewing records this round, so no endpoint without an entry."""
    from main_routers import watch_together_router as router

    routes = {(route.path, method) for route in router.router.routes for method in route.methods}
    assert not any("delete" in path.lower() or method == "DELETE" for path, method in routes)


@pytest.mark.asyncio
async def test_main_numbers_its_writes_in_the_order_they_were_asked_for(monkeypatch):
    from utils import internal_http_client, shared_experience_client

    bodies: list = []

    class Client:
        async def post(self, url, **kwargs):
            bodies.append(kwargs["json"])
            return _Response({"ok": True, "result": "updated", "id": "exp_1"})

    monkeypatch.setattr(internal_http_client, "get_internal_http_client", Client)
    for progress in ("first", "second", "third"):
        await shared_experience_client.upsert_shared_experience(
            NAME, key="watch:j", kind="video", source="watch_together", title="x", progress=progress)
    assert [body["progress"] for body in bodies] == ["first", "second", "third"]
    assert len({body["writer"] for body in bodies}) == 1
    first, second, third = (body["sequence"] for body in bodies)
    assert first < second < third
    # The request model takes exactly what the client sends.
    from app.memory_server.experience_routes import ExperienceUpsertRequest

    assert ExperienceUpsertRequest(**bodies[0]).writer == bodies[0]["writer"]


@pytest.mark.asyncio
async def test_only_internal_reservations_can_supply_an_earlier_write_number(monkeypatch):
    from utils import shared_experience_client as client

    sent = []

    async def post(name, action, body):
        sent.append(body)
        return {"ok": True}

    monkeypatch.setattr(client, "_post", post)
    before = client.ExperienceWriteOrder()
    await client.upsert_shared_experience(NAME, key="watch:j", writer="fake", sequence=1,
                                          _order=1, _snapshot_sequence=before.sequence)
    await client.upsert_shared_experience(NAME, key="watch:j", _order=before)
    first, later = sent
    assert first["writer"] == later["writer"] != "fake"
    assert first["sequence"] > later["sequence"] == before.sequence
    for invalid in (before.sequence - 1, True, 2**62, str(first["sequence"])):
        await client.upsert_shared_experience(NAME, key="watch:j", _order=before, _snapshot_sequence=invalid)
        assert sent[-1]["sequence"] == before.sequence
    assert all("_order" not in body and "_snapshot_sequence" not in body for body in sent)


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
    # A frame marks the lines that arrive soon after it, not a line typed minutes later.
    assert cross_server._live_frame_recent(0.0, 100.0) is False
    assert cross_server._live_frame_recent(100.0, 105.0) is True
    assert cross_server._live_frame_recent(100.0, 100.0 + cross_server._LIVE_FRAME_MARKS_LINES_FOR_SECONDS + 1) is False
    # The end of a turn ends the mark, unless a line said during that turn is still waiting to be written.
    assert cross_server._live_vision_mark_after_turn_end(True, "") is False
    assert cross_server._live_vision_mark_after_turn_end(True, "看这个") is True
    assert cross_server._live_vision_mark_after_turn_end(False, "看这个") is False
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


def test_a_turns_own_messages_keep_the_mark_in_the_fact_prompt():
    """Per-turn extraction (strong memory off) reads the turn's messages, not the stored rows."""
    from memory.long_term_sync import retirement_source_prompt
    from utils.llm_client import convert_to_messages

    messages = convert_to_messages([
        {"type": "human", "data": {"content": "这个主角好帅", "metadata": {"line_context": "live_vision"}}},
        {"type": "human", "data": {"content": "好的"}},
        {"type": "ai", "data": {"content": "嗯", "metadata": {"line_context": "live_vision"}}},     # not a user line
    ])
    assert all(not getattr(message, "additional_kwargs", None) for message in messages)
    rendered, _ = retirement_source_prompt(None, messages, "", {"human": "小明", "ai": "悠怡"}, lang="zh")
    assert rendered.split("\n") == [
        "[SOURCE 1] human (小明) 〔看屏幕时〕 | 这个主角好帅",
        "[SOURCE 2] human (小明) | 好的",
        "[SOURCE 3] ai (悠怡) | 嗯",
    ]


def test_the_mark_survives_when_long_lines_are_cut_to_the_budget():
    from app.memory_server import rows
    from memory.long_term_sync import retirement_source_prompt
    from utils.llm_client import convert_to_messages

    def row(index):
        data = {"content": f"第{index}句：" + "这部片子的主角真的很帅 " * 60, "metadata": {"line_context": "live_vision"}}
        return ("2026-12-02 20:00:00.000000", "s1", json.dumps({"type": "human", "data": data}))

    messages = convert_to_messages(rows._extract_role_tagged_messages_from_rows([row(i) for i in range(1, 7)]))
    whole, _ = retirement_source_prompt(None, messages, "", {"human": "小明", "ai": "悠怡"}, lang="zh",
                                        per_message_max_tokens=0, total_max_tokens=0)
    # Both caps bite: each body is cut first, then the six lines share a total they do not fit in.
    cut, _ = retirement_source_prompt(None, messages, "", {"human": "小明", "ai": "悠怡"}, lang="zh",
                                      per_message_max_tokens=60, total_max_tokens=240)
    lines = cut.split("\n")
    assert len(cut) < len(whole) // 4
    assert len(lines) == 6
    for index, line in enumerate(lines, 1):
        assert line.startswith(f"[SOURCE {index}] human (小明) 〔看屏幕时〕 | 第{index}")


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
