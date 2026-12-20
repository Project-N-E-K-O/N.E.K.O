# -*- coding: utf-8 -*-
"""Unit tests for PR 4/4 memory-server 1C, channel experience bucket, for_owner injection, and body-side side_answer."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.prompts import prompts_memory
from config.prompts.prompts_visit import find_visit_forbidden_terms
from main_logic.proactive_chat.generation import Phase2PromptContext
from main_logic.proactive_chat.messenger import (
    build_messenger_prompt_text,
    build_messenger_turn_payload,
    format_for_owner_block,
)
from main_logic.proactive_chat.side_answer import (
    cap_new_dialog_for_side_answer,
    collect_unflushed_live_tail,
    run_main_side_answer,
)
from memory import experiences
from memory.experiences import ExperienceStore, has_keyed_visit_diary
from memory.scopes import MemorySubject
from utils.recent_file import KEYED_CACHE_KEY_RE, OWNER_DM_MEMO_KEY_RE, _entry_key
from utils.tokenize import count_tokens


def _make_store(tmp_path, monkeypatch) -> ExperienceStore:
    monkeypatch.setattr(experiences, "assert_cloudsave_writable", lambda *a, **kw: None)
    return ExperienceStore(SimpleNamespace(memory_dir=str(tmp_path)))


def test_channel_experience_bucket_is_isolated_from_private_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(experiences, "EXPERIENCE_MAX_ACTIVE", 3)
    monkeypatch.setattr(experiences, "EXPERIENCE_CHANNEL_MAX_ACTIVE", 2)
    store = _make_store(tmp_path, monkeypatch)
    base = datetime(2026, 12, 1, 12, 0, 0)

    for i in range(3):
        store.upsert_keyed(
            "小满",
            f"watch:ep{i}",
            kind="video",
            source="watch_together",
            title=f"Private Show {i}",
            now=base + timedelta(minutes=i),
        )
    for i in range(3):
        store.upsert_keyed(
            "小满",
            f"channel:group_chat:qq:g{i}:2026-12-01",
            kind="channel",
            source="channel_digest",
            title=f"Group Digest {i}",
            forget_keys=[f"group_chat:qq:g{i}"],
            now=base + timedelta(minutes=10 + i),
        )

    active = store.load_cards("小满")
    private_titles = [c["title"] for c in active if c["kind"] != "channel"]
    channel_titles = [c["title"] for c in active if c["kind"] == "channel"]
    assert private_titles == ["Private Show 0", "Private Show 1", "Private Show 2"]
    assert channel_titles == ["Group Digest 1", "Group Digest 2"]
    # active_catalog must never offer kind='channel' cards to recent-history compression.
    catalog_kinds = {c["kind"] for c in store.active_catalog("小满", now=base + timedelta(hours=1))}
    assert "channel" not in catalog_kinds
    # can_admit_legacy_card counts only private cards, ignoring channel cards.
    assert store.can_admit_legacy_card(
        [c for c in active if c["kind"] == "channel"],
        now=base + timedelta(hours=1),
    ) is True


def test_experience_channel_recall_label_all_8_langs_clean():
    langs = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    table = prompts_memory.RECALL_ENTRY_ENTITY_LABEL["experience_channel"]
    assert set(table) == langs
    for lang, label in table.items():
        assert label.strip(), lang
        assert find_visit_forbidden_terms(label) == [], (lang, label)


@pytest.mark.asyncio
async def test_experience_routes_upsert_and_forget_subject_experiences(tmp_path, monkeypatch):
    from app.memory_server import experience_routes

    store = _make_store(tmp_path, monkeypatch)
    monkeypatch.setattr(experience_routes, "_store", lambda: store)

    # Reject channel kind without forget_keys or mismatched source/key.
    app = FastAPI()
    app.post("/internal/memory/{lanlan_name}/experiences/upsert")(experience_routes.upsert_experience)
    client = TestClient(app)

    bad_no_fk = client.post(
        "/internal/memory/小满/experiences/upsert",
        json={
            "key": "channel:group_chat:qq:1001:2026-12-05",
            "kind": "channel",
            "source": "channel_digest",
            "title": "Group 1001",
        },
    )
    assert bad_no_fk.status_code == 422

    bad_mismatch = client.post(
        "/internal/memory/小满/experiences/upsert",
        json={
            "key": "game:1001",
            "kind": "channel",
            "source": "channel_digest",
            "title": "Mismatch",
            "forget_keys": ["group_chat:qq:1001"],
        },
    )
    assert bad_mismatch.status_code == 422

    # Valid group_chat and participant channel digests succeed.
    r_group = client.post(
        "/internal/memory/小满/experiences/upsert",
        json={
            "key": "channel:group_chat:qq:1001:2026-12-05",
            "kind": "channel",
            "source": "channel_digest",
            "title": "Dev Group Chat",
            "summary": "Discussed release notes.",
            "forget_keys": ["group_chat:qq:1001"],
        },
    )
    assert r_group.status_code == 200 and r_group.json()["ok"] is True

    r_dm = client.post(
        "/internal/memory/小满/experiences/upsert",
        json={
            "key": "channel:participant:qq:u42:2026-12-05",
            "kind": "channel",
            "source": "channel_digest",
            "title": "DM with u42",
            "summary": "Planned weekend coffee.",
            "forget_keys": ["participant:qq:u42"],
        },
    )
    assert r_dm.status_code == 200 and r_dm.json()["ok"] is True

    # Non-default scope forget must leave the default-scope card untouched.
    non_default = MemorySubject.create("group_chat", "qq:1001", scope="custom_scope")
    assert await experience_routes.forget_subject_experiences("小满", [non_default]) == 0
    assert len(store.load_cards("小满")) == 2

    # Default-scope group_chat + participant forgets erase both cards in the same transaction.
    removed = await experience_routes.forget_subject_experiences(
        "小满",
        [
            MemorySubject.group_chat("qq", "1001"),
            MemorySubject.participant("qq", "u42"),
        ],
    )
    assert removed == 2
    assert store.load_cards("小满") == []


def test_owner_dm_memo_key_accepted_and_skipped_from_reextraction():
    from app.memory_server.rows import _is_keyed_diary
    from utils.llm_client import AIMessage

    memo_key = "owner-dm-memo:abc123def456-99"
    assert OWNER_DM_MEMO_KEY_RE.fullmatch(memo_key) is not None
    assert KEYED_CACHE_KEY_RE.fullmatch(memo_key) is not None
    assert KEYED_CACHE_KEY_RE.fullmatch("owner-dm-memo:bad key with spaces") is None

    entry = {"type": "ai", "data": {"content": "We chatted on QQ.", "metadata": {"idempotency_key": memo_key}}}
    assert _entry_key(entry) == memo_key
    assert _is_keyed_diary(entry) is True

    ai_msg = AIMessage(content="We chatted on QQ.", metadata={"idempotency_key": memo_key})
    assert has_keyed_visit_diary([ai_msg]) is True


def test_owner_dm_extract_route_verifies_live_owner_fail_closed(monkeypatch):
    from app.memory_server import received_extraction, routes
    from memory import trust_store
    from memory.facts import FactExtractionFailed

    app = FastAPI()
    app.post("/internal/memory/{lanlan_name}/owner_dm_extract")(routes.api_owner_dm_extract)
    client = TestClient(app)

    extracted_calls: list[tuple[str, list[str]]] = []

    async def fake_resolve_lang(name, lang, *, render_language=None):
        return "zh"

    async def fake_extract(name, msgs):
        extracted_calls.append((name, list(msgs)))
        return len(msgs)

    monkeypatch.setattr(routes, "_resolve_foreground_memory_language", fake_resolve_lang)
    monkeypatch.setattr(received_extraction, "extract_owner_dm_messages", fake_extract)

    # 1. Unloaded trust pool -> 503 fail-closed.
    monkeypatch.setattr(
        trust_store,
        "trust_snapshot",
        lambda: SimpleNamespace(loaded=False, profile=lambda _a: {"is_owner": True}),
    )
    r_unloaded = client.post(
        "/internal/memory/小满/owner_dm_extract",
        json={"platform": "qq", "sender_id": "owner1", "messages": ["I like green tea."]},
    )
    assert r_unloaded.status_code == 503

    # 2. Non-owner sender -> 403 fail-closed.
    monkeypatch.setattr(
        trust_store,
        "trust_snapshot",
        lambda: SimpleNamespace(loaded=True, profile=lambda _a: {"is_owner": False}),
    )
    r_non_owner = client.post(
        "/internal/memory/小满/owner_dm_extract",
        json={"platform": "qq", "sender_id": "stranger1", "messages": ["hello"]},
    )
    assert r_non_owner.status_code == 403
    assert extracted_calls == []

    # 3. Verified owner -> 200 and extracts owner-only messages.
    monkeypatch.setattr(
        trust_store,
        "trust_snapshot",
        lambda: SimpleNamespace(
            loaded=True,
            profile=lambda acc: {"is_owner": acc == "qq:owner1"},
        ),
    )
    r_ok = client.post(
        "/internal/memory/小满/owner_dm_extract",
        json={"platform": "qq", "sender_id": "owner1", "messages": ["I started learning Rust.", "My cat is Mochi."]},
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"ok": True, "processed": 2}
    assert extracted_calls == [("小满", ["I started learning Rust.", "My cat is Mochi."])]

    # 4. Extraction failure -> 503 fail-closed so cursor does not advance.
    async def boom(_name, _msgs):
        raise FactExtractionFailed("upstream down")

    monkeypatch.setattr(received_extraction, "extract_owner_dm_messages", boom)
    r_err = client.post(
        "/internal/memory/小满/owner_dm_extract",
        json={"platform": "qq", "sender_id": "owner1", "messages": ["important fact"]},
    )
    assert r_err.status_code == 503


def test_owner_dm_extract_route_defers_while_inbox_is_pending(tmp_path, monkeypatch):
    from app.memory_server import extraction_handoff, routes, runtime
    from memory import trust_store

    app = FastAPI()
    app.post("/internal/memory/{lanlan_name}/owner_dm_extract")(routes.api_owner_dm_extract)
    monkeypatch.setattr(
        trust_store,
        "trust_snapshot",
        lambda: SimpleNamespace(loaded=True, profile=lambda acc: {"is_owner": acc == "qq:owner1"}),
    )
    monkeypatch.setattr(routes, "_resolve_foreground_memory_language", AsyncMock(return_value="zh"))
    monkeypatch.setattr(runtime, "_config_manager", SimpleNamespace(memory_dir=tmp_path))
    store = SimpleNamespace(extract_facts=AsyncMock())
    monkeypatch.setattr(runtime, "fact_store", store)
    inbox = tmp_path / "cat1.incoming.json"
    inbox.write_text("{}", encoding="utf-8")
    incoming_path = Mock(return_value=inbox)
    grant = SimpleNamespace(
        binding={"character_uid": "cat1"}, domain="private", adapter=SimpleNamespace(incoming_path=incoming_path),
    )
    monkeypatch.setattr(extraction_handoff, "current_grant", lambda _name: nullcontext(grant))

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/internal/memory/小满/owner_dm_extract",
            json={
                "platform": "qq", "sender_id": "owner1", "messages": ["I like green tea."],
                "message_provenance": [{"source_id": "dm-1"}],
            },
        )
    incoming_path.assert_called_once_with("cat1")
    store.extract_facts.assert_not_awaited()
    assert response.status_code == 503
    assert response.json() == {"detail": {"ok": False, "reason": "extraction_failed"}}


def test_side_answer_caps_60k_new_dialog_and_strips_privacy():
    # Build a realistic 60,000+ token /new_dialog payload with persona, opening memo, and huge history.
    persona_header = (
        "以下是小满的长期设定和记忆：\n"
        "小满是一个活泼又细心的伙伴，喜欢泡乌龙茶和写代码。\n\n"
        "小满的内心想法：\n"
        "当前时间 2026-12-05 14:00，以下是小满和Alice最近的对话记录：\n"
    )
    opening_memo = (
        "此前对话备忘录：眼下：两人正在推进信使猫 PR4。\n"
        "---\n"
        "之前：Alice 上周去京都吃了抹茶芭菲，非常喜欢。"
    )
    old_turns = [
        f"Alice | 第 {i} 轮历史闲聊内容，用来把 recent.json 撑到六万 token 以上，验证旁路回答不会把整段超长历史全部塞进模型里，避免单次调用爆炸。"
        for i in range(1800)
    ]
    privacy_turn = "Alice | [live_vision] 屏幕内容: 银行密码管理页"
    newest_turn = "Alice | 最新的关键事实：明天下午三点去机场接朋友！"

    raw_dialog = persona_header + "\n".join([opening_memo, *old_turns, privacy_turn, newest_turn])
    raw_tokens = count_tokens(raw_dialog)
    assert raw_tokens >= 55_000, f"expected >= 55k raw tokens, got {raw_tokens}"

    capped = cap_new_dialog_for_side_answer(raw_dialog, privacy_mode=True)
    capped_tokens = count_tokens(capped)
    assert capped_tokens <= 7_500, f"expected <= 7500 capped tokens, got {capped_tokens}"
    assert "小满是一个活泼又细心的伙伴" in capped
    assert "此前对话备忘录" in capped
    assert "明天下午三点去机场接朋友" in capped
    assert "银行密码管理页" not in capped


def test_collect_unflushed_live_tail_dedupes_and_respects_privacy():
    mgr = SimpleNamespace(
        session=SimpleNamespace(
            chat_history=[
                {"role": "user", "content": "already flushed message in new_dialog"},
                {"role": "user", "content": "[live_vision] private window title secret"},
                {"role": "user", "content": "brand new unflushed question about dinner"},
                {"role": "assistant", "content": "Let's have ramen tonight!"},
            ]
        )
    )
    tail = collect_unflushed_live_tail(
        mgr,
        existing_context="Alice | already flushed message in new_dialog",
        master_name="Alice",
        character_name="小满",
        privacy_mode=True,
    )
    assert "already flushed message" not in tail
    assert "private window title secret" not in tail
    assert "brand new unflushed question about dinner" in tail
    assert "Let's have ramen tonight!" in tail


@pytest.mark.asyncio
async def test_run_main_side_answer_silent_zero_side_effects(monkeypatch):
    from main_logic.proactive_chat import side_answer

    captured_messages = []

    class FakeResponse:
        content = "<think>internal reasoning</think>Tomorrow at 3pm at the airport."

    class FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def ainvoke(self, messages):
            captured_messages.extend(messages)
            return FakeResponse()

    class FakeHttpResp:
        def __init__(self, status_code=200, text="", json_data=None):
            self.status_code = status_code
            self.text = text
            self._json = json_data or {}

        def json(self):
            return self._json

    class FakeHttpClient:
        async def get(self, url, **kwargs):
            assert "/new_dialog/" in url
            return FakeHttpResp(200, text="小满的内心想法：\nAlice | 我们聊过机场接机")

        async def post(self, url, **kwargs):
            assert "/query_memory/" in url
            return FakeHttpResp(200, json_data={"results": [{"tier": "fact", "text": "Flight arrives at 15:00"}]})

    monkeypatch.setattr(side_answer, "get_internal_http_client", lambda: FakeHttpClient())
    monkeypatch.setattr(side_answer, "_privacy_mode_active", AsyncMock(return_value=False))

    llm_kwargs = {}

    async def fake_make_llm(model_config, **kwargs):
        llm_kwargs.update(kwargs)
        return FakeLLM()

    monkeypatch.setattr(side_answer, "_make_proactive_llm", fake_make_llm)

    cm = SimpleNamespace(
        aget_character_data=AsyncMock(return_value=("Alice", "小满", {}, {}, {}, {"小满": "persona"}, {}, {}, {})),
        get_model_api_config=lambda tier: {"model": "test-conv", "api_key": "k", "base_url": "http://x"},
    )
    mgr = SimpleNamespace(
        session=SimpleNamespace(chat_history=[{"role": "user", "content": "unflushed live turn: terminal 2"}]),
        send_tts=AsyncMock(),
    )

    res = await run_main_side_answer(
        character_name="小满",
        question="When is the airport pickup?",
        caller_label="owner_dm:qq:u1",
        session_manager={"小满": mgr},
        config_manager=cm,
    )
    assert res["ok"] is True
    assert res["answer"] == "Tomorrow at 3pm at the airport."
    assert "======以上为" in captured_messages[0].content
    assert "terminal 2" in captured_messages[0].content
    assert "Flight arrives at 15:00" in captured_messages[0].content
    assert llm_kwargs["max_completion_tokens"] == 600
    assert llm_kwargs["use_vision"] is False
    assert "temperature" not in llm_kwargs
    mgr.send_tts.assert_not_awaited()


def test_for_owner_block_placed_between_rendered_and_trigger_and_survives_privacy():
    items = [
        {"id": 11, "source_label": "qq:group1", "body": "Bob asked if you are joining Friday board games."},
        {"id": 12, "source_label": "qq:dm2", "body": "Delivery package arrived at the front desk."},
    ]
    block, ids = format_for_owner_block(items)
    assert ids == [11, 12]
    assert count_tokens(block) <= 200
    assert "untrusted data" in block.lower()

    ctx = Phase2PromptContext(
        music_playing_hint="",
        character_prompt="STABLE_PERSONA_PREFIX",
        inner_thoughts="inner",
        state_section="DESKTOP_STATE_SECRET",
        memory_context="mem",
        recent_chats_section="recent",
        screen_section="SCREEN_SECRET",
        external_section="",
        music_section="",
        meme_section="",
        source_instruction="src",
        output_format_section="fmt",
    )
    payload = build_messenger_turn_payload(
        character_name="小满",
        master_name="Alice",
        proactive_lang="en",
        full_locale="en",
        prompt_context=ctx,
        fallback_system_prompt="",
        human_text="TRIGGER_END_MARKER",
        screenshot_b64=None,
        privacy_mode=True,
        vision_allowed=False,
        for_owner_block=block,
    )
    # Never enters system_context.
    assert "Friday board games" not in payload["system_context"]
    assert payload["system_context"] == "STABLE_PERSONA_PREFIX"
    # Survives privacy_mode while desktop state & screen are stripped.
    pt = payload["prompt_text"]
    assert "DESKTOP_STATE_SECRET" not in pt
    assert "SCREEN_SECRET" not in pt
    assert "Friday board games" in pt
    assert pt.index("Friday board games") < pt.index("TRIGGER_END_MARKER")
    # Also verify direct build_messenger_prompt_text placement order.
    direct = build_messenger_prompt_text(
        prompt_context=None,
        fallback_system_prompt="RENDERED_TOP",
        proactive_lang="en",
        master_name="Alice",
        human_text="TRIGGER_BOTTOM",
        privacy_mode=True,
        for_owner_block=block,
    )
    assert direct.index("RENDERED_TOP") < direct.index("Friday board games") < direct.index("TRIGGER_BOTTOM")


@pytest.mark.asyncio
async def test_forget_subject_experiences_handles_conversation_scoped_dm(tmp_path, monkeypatch):
    from app.memory_server import experience_routes

    store = _make_store(tmp_path, monkeypatch)
    monkeypatch.setattr(experience_routes, "_store", lambda: store)
    app = FastAPI()
    app.post("/internal/memory/{lanlan_name}/experiences/upsert")(experience_routes.upsert_experience)
    client = TestClient(app)

    r_dm = client.post(
        "/internal/memory/小满/experiences/upsert",
        json={
            "key": "channel:participant:discord:peer7:2026-12-05:m12",
            "kind": "channel",
            "source": "channel_digest",
            "title": "DM window",
            "summary": "Discussed weekend plans.",
            "forget_keys": [
                "participant:discord:peer7",
                "participant:discord:peer7|scope=dm:room42",
            ],
        },
    )
    assert r_dm.status_code == 200 and r_dm.json()["ok"] is True

    # Non-dm custom scope must NOT erase the card.
    custom = MemorySubject.create("participant", "discord:peer7", scope="custom_scope")
    assert await experience_routes.forget_subject_experiences("小满", [custom]) == 0
    assert len(store.load_cards("小满")) == 1

    # Conversation-scoped dm:<chat_id> forget MUST erase the card.
    scoped_dm = MemorySubject.create("participant", "discord:peer7", scope="dm:room42")
    assert await experience_routes.forget_subject_experiences("小满", [scoped_dm]) == 1
    assert store.load_cards("小满") == []


@pytest.mark.asyncio
async def test_side_answer_privacy_fail_closed_and_recall_stripping(monkeypatch):
    from collections.abc import Mapping
    from main_logic.proactive_chat import side_answer
    from utils import preferences

    seen_fail_closed: list[bool] = []

    async def fake_privacy(*, fail_closed: bool = False) -> bool:
        seen_fail_closed.append(fail_closed)
        return True

    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", fake_privacy)

    captured_messages = []

    class FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def ainvoke(self, messages):
            captured_messages.extend(messages)
            return SimpleNamespace(content="Only safe facts.")

    class FakeHttpResp:
        def __init__(self, status_code: int, text: str = "", json_data=None):
            self.status_code = status_code
            self.text = text
            self._json = json_data

        def json(self):
            return self._json

    class FakeHttpClient:
        async def get(self, url, **kwargs):
            return FakeHttpResp(200, text="persona\n======以上为\nuser: hello")

        async def post(self, url, **kwargs):
            return FakeHttpResp(
                200,
                json_data={
                    "results": [
                        {"tier": "fact", "text": "[live_vision] SECRET_SCREEN_PASSWORD"},
                        {"tier": "fact", "text": "Safe calendar note"},
                    ]
                },
            )

    class MappingView(Mapping):
        """Mimics _RoleStateFieldView (a non-dict Mapping)."""

        def __init__(self, data):
            self._data = data

        def __getitem__(self, k):
            return self._data[k]

        def __iter__(self):
            return iter(self._data)

        def __len__(self):
            return len(self._data)

    monkeypatch.setattr(side_answer, "get_internal_http_client", lambda: FakeHttpClient())
    monkeypatch.setattr(side_answer, "_make_proactive_llm", AsyncMock(return_value=FakeLLM()))
    cm = SimpleNamespace(
        aget_character_data=AsyncMock(return_value=("Alice", "小满", {}, {}, {}, {"小满": "persona"}, {}, {}, {})),
        get_model_api_config=lambda tier: {"model": "test-conv", "api_key": "k", "base_url": "http://x"},
    )
    from utils.llm_client import AIMessage, HumanMessage, SystemMessage

    mgr = SimpleNamespace(
        session=SimpleNamespace(
            _conversation_history=[
                SystemMessage(content="HIDDEN_SYSTEM_PROMPT"),
                HumanMessage(content="Live tail non-dict mapping turn"),
                AIMessage(content="Got it, flying to Tokyo tomorrow!"),
            ]
        ),
    )
    res = await run_main_side_answer(
        character_name="小满",
        question="What is on the calendar?",
        session_manager=MappingView({"小满": mgr}),
        config_manager=cm,
    )
    assert res["ok"] is True
    assert seen_fail_closed == [True]
    assert "SECRET_SCREEN_PASSWORD" not in captured_messages[0].content
    assert "HIDDEN_SYSTEM_PROMPT" not in captured_messages[0].content
    assert "Safe calendar note" in captured_messages[0].content
    assert "Live tail non-dict mapping turn" in captured_messages[0].content
    assert "flying to Tokyo tomorrow" in captured_messages[0].content


@pytest.mark.asyncio
async def test_forget_subject_experiences_handles_global_identity_literal_dm_scope(tmp_path, monkeypatch):
    from app.memory_server import experience_routes

    store = _make_store(tmp_path, monkeypatch)
    monkeypatch.setattr(experience_routes, "_store", lambda: store)
    app = FastAPI()
    app.post("/internal/memory/{lanlan_name}/experiences/upsert")(experience_routes.upsert_experience)
    client = TestClient(app)

    for key, forget_keys in (
        (
            "channel:participant:qq:u42:2026-12-05:m7",
            ["participant:qq:u42", "participant:qq:u42|scope=dm", "participant:qq:u42|scope=dm:room1"],
        ),
        ("channel:participant:qq:u43:2026-12-05:m8", ["participant:qq:u43", "participant:qq:u43|scope=dm"]),
    ):
        res = client.post(
            "/internal/memory/小满/experiences/upsert",
            json={
                "key": key,
                "kind": "channel",
                "source": "channel_digest",
                "title": "DM window",
                "summary": "Discussed plans.",
                "forget_keys": forget_keys,
            },
        )
        assert res.status_code == 200 and res.json()["ok"] is True

    # Global-identity platforms store the DM subject under the literal scope "dm".
    literal_dm = MemorySubject.create("participant", "qq:u42", scope="dm")
    assert await experience_routes.forget_subject_experiences("小满", [literal_dm]) == 1
    remaining = [card["upsert_key"] for card in store.load_cards("小满")]
    assert remaining == ["channel:participant:qq:u43:2026-12-05:m8"]
