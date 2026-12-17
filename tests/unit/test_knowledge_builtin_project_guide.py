"""Exercise default project knowledge through the Memory Server startup path."""

import asyncio
import json
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.memory_server import knowledge_routes as routes
from services.knowledge import service as knowledge_service
from services.knowledge.registry import load_registry
from services.knowledge.text import title_key
from services.knowledge.topics import translation
from tests.knowledge_fixtures import _import, _pack, _started

pytestmark = pytest.mark.unit
PACK_ID = "neko.project-guide.zh-cn"
GUIDES = Path(__file__).resolve().parents[2] / "assets" / "knowledge"


def test_each_guide_edition_declares_the_same_distinct_topics():
    topic_sets = []
    for language in ("zh-cn", "zh-tw", "en", "ja", "ko", "ru"):
        path = GUIDES / f"neko.project-guide.{language}.json"
        entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
        editions = [translation(entry["tags"]) for entry in entries]
        assert all(edition and edition[1] == language for edition in editions)
        topics = {edition[0] for edition in editions}
        assert len(topics) == len(entries) == 108
        topic_sets.append(topics)
    assert all(topics == topic_sets[0] for topics in topic_sets)


@pytest.mark.parametrize("language", ["zh-cn", "zh-tw", "en", "ja", "ko", "ru"])
def test_visit_invitation_card_explains_the_code_alphabet(language):
    path = GUIDES / f"neko.project-guide.{language}.json"
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    card = next(entry for entry in entries if translation(entry["tags"]) == ("guide-103", language))
    assert all(part in card["summary"] for part in ("10", "A–Z", "2–7"))


async def test_project_guide_is_ready_for_chat_and_respects_user_choices(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)
    try:
        await routes.start_knowledge_runtime(tmp_path)
        service = routes._service
        record = load_registry(tmp_path).packs[PACK_ID]
        assert record.enabled and record.auto_context and record.origin == "builtin"
        assert record.entries == 648
        for language, question, title in [
            ("zh-CN", "主动搭话怎么开", "开启主动搭话"),
            ("zh-TW", "主動搭話怎麼開", "開啟主動搭話"),
            ("zh-TW", "隱私模式是什麼", "隱私模式的作用"),
            ("zh-TW", "不希望她自己看桌面，該怎麼設定？", "隱私模式的作用"),
            ("zh-CN", "主动搭话怎么关", "让猫娘暂停主动打扰"),
            ("en", "How do I turn off proactive chat?", "Pausing unsolicited conversation"),
            ("en", "How can I disable proactive chat?", "Pausing unsolicited conversation"),
            ("en", "How do I stop proactive chat?", "Pausing unsolicited conversation"),
            ("en", "How do I turn the proactive chat switch off?", "Pausing unsolicited conversation"),
            ("en", "proactive chat", "Enabling proactive chat"),
            ("ja", "自発的な会話をオフにするには？", "自発的な声かけを休止する"),
            ("ko", "먼저 말 걸기를 끄려면?", "먼저 말 걸기 일시 중지"),
            ("ko", "먼저 말 걸기요?", "먼저 말 걸기 켜기"),
            ("ko", "먼저 말 걸기는요?", "먼저 말 걸기 켜기"),
            ("ru", "Как отключить проактивный чат?", "Приостановка инициативных разговоров"),
            ("zh-CN", "隐私模式是什么", "隐私模式的作用"),
            ("zh-CN", "不愿她自行观察桌面时该点啥", "隐私模式的作用"),
            ("zh-CN", "想让她自行观察桌面，该开哪项？", "允许猫娘主动看屏幕"),
            ("en", "How do I turn on proactive chat?", "Enabling proactive chat"),
            ("en", "What is privacy mode?", "What privacy mode does"),
            ("en", "I don't want her to see my screen.", "What privacy mode does"),
            ("ja", "自発的会話の設定はどこ？", "自分から話しかけてもらう設定"),
            ("ja", "プライバシーモードを使うとどうなる？", "プライバシーモードの働き"),
            ("ja", "画面を見るのを許可したいわけではない", "プライバシーモードの働き"),
            ("ko", "먼저 말 걸기 어떻게 켜요?", "먼저 말 걸기 켜기"),
            ("ko", "프라이버시 모드를 켜면 어떻게 돼요?", "프라이버시 모드의 효과"),
            ("ko", "프라이버시 모드가 뭐야?", "프라이버시 모드의 효과"),
            ("ko", "자동으로 내 화면을 보게 하고 싶지 않아요", "프라이버시 모드의 효과"),
            ("zh-CN", "喵宇宙有什么", "喵宇宙社区有什么"),
            ("ru", "Как включить проактивный чат?", "Как включить инициативные беседы"),
            ("ru", "Что делает приватный режим?", "Действие режима приватности"),
            ("ru", "Не хочу позволить ей самой смотреть на мой экран.", "Действие режима приватности"),
        ]:
            context = await service.turn_context(text=question, language=language)
            assert context["knowledge"]["card_ids"] == [f"{PACK_ID}/{title_key(title)}"], question
            if question == "主动搭话怎么开":
                passage = context["knowledge"]["context"].partition("内容:")[2]
                assert 0 <= passage.find("总开关") < passage.find("至少一种搭话方式")
        disabled = await service.set_entry_disabled(PACK_ID, "开启主动搭话", True)
        assert disabled["disabled_entries"] == 6
        query = "How do I turn on proactive chat?"
        card_id = f"{PACK_ID}/enabling proactive chat"
        assert card_id not in (await service.query(query=query, language="en"))["card_ids"]
        assert card_id not in (await service.turn_context(text=query, language="en"))["knowledge"]["card_ids"]
        await service.set_pack_auto_context(PACK_ID, False)
        await routes.stop_knowledge_runtime()
        await routes.start_knowledge_runtime(tmp_path)
        service = routes._service
        assert not load_registry(tmp_path).packs[PACK_ID].auto_context
        assert not (await service.turn_context(text="主动搭话怎么开"))["knowledge"]["card_ids"]
        await service.remove_pack(PACK_ID)
        await routes.stop_knowledge_runtime()
        await routes.start_knowledge_runtime(tmp_path)
        assert PACK_ID not in load_registry(tmp_path).packs
    finally:
        await routes.stop_knowledge_runtime()


def test_korean_proactive_chat_instructions_use_the_popup_label():
    locale = json.loads((GUIDES.parents[1] / "static/locales/ko.json").read_text(encoding="utf-8"))
    label = locale["settings"]["toggles"]["proactiveChat"]
    cards = json.loads((GUIDES / "neko.project-guide.ko.json").read_text(encoding="utf-8"))["entries"]
    topics = {translation(card["tags"])[0]: card for card in cards}
    for topic in ("guide-033", "guide-043"):
        assert label in topics[topic]["summary"]
        assert label in topics[topic]["content"]
    assert all("사전 예방적 채팅" not in card[field] for card in cards for field in ("summary", "content"))


@pytest.mark.parametrize(("language", "question", "expected"), [
    ("ko", "자동 화면 인식에 대해, 자동으로 내 화면을 보게 하고 싶지 않아서가 아니라 설정을 몰라서 그래요.", None),
    ("ko", "자동 화면 인식에 대해, 자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 아니라 설정을 몰라서 그래요.", None),
    ("ko", "자동 화면 인식에 대해, 자동으로 내 화면을 보게 하고 싶지 않아서 그런 것이 아니라 설정을 몰라서 그래요.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 아니고 설정을 몰라서 그래요.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 것이 아니고 설정을 몰라서 그래요.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 건 아니고 설정을 몰라서 그래요.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 아니에요.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 아닙니다.", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 가능한지 궁금해요.", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서 그런 게 아니라, 오히려 자동으로 내 화면을 보게 하고 싶어요.", "자동으로 화면을 보게 하기"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않아서요", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않을 때는?", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않다면", "프라이버시 모드의 효과"),
    ("zh-TW", "我不是想讓她主動看螢幕", None),
    ("zh-TW", "我想讓她主動看螢幕", "允許貓娘主動看螢幕"),
    ("zh-CN", "我不是想让她主动看屏幕", None),
    ("en", "Hey, I want her to see my screen", "Allowing automatic screen viewing"),
    ("ja", "自発的会話をオンにしたくない。", None),
    ("ja", "自発的な会話をオンにしたくありません。", None),
    ("ja", "自発的会話を有効にしたくはない。", None),
    ("ja", "自発的な会話をオフにしたくありません。", None),
    ("ja", "自発的会話を無効にしたくない。", None),
    ("ja", "自発的会話をオンにしたい。", "自分から話しかけてもらう設定"),
    ("ja", "自発的な会話をオフにしたい。", "自発的な声かけを休止する"),
    ("ja", "自発的会話をオンにしたくない。自発的会話をオフにしたい。", "自発的な声かけを休止する"),
    ("ja", "自発的な会話をオンにしないでほしいとは思っていない", None),
    ("ja", "自発的な会話をオンにしないでほしいとは言っていない", None),
    ("en", "I don't want to enable proactive chat.", "Pausing unsolicited conversation"),
    ("en", "I don’t want to turn on proactive chat.", "Pausing unsolicited conversation"),
    ("en", "I'm not sure if I should turn on proactive chat.", None),
    ("en", "I'm not sure if I should disable proactive chat.", None),
    ("en", "I don't want to disable proactive chat.", None),
    ("en", "I want to enable proactive chat.", "Enabling proactive chat"),
    ("en", "Can you turn on proactive chat?", "Enabling proactive chat"),
    ("en", "Can you turn the proactive chat switch off?", "Pausing unsolicited conversation"),
    ("en", "Could you enable proactive chat?", "Enabling proactive chat"),
    ("en", "Could you disable proactive chat?", "Pausing unsolicited conversation"),
    ("en", "Can I turn on proactive chat?", "Enabling proactive chat"),
    ("en", "Can I turn off proactive chat?", "Pausing unsolicited conversation"),
    ("en", "Could you please pause proactive chat for today?", "Pausing unsolicited conversation"),
    ("en", "Neko, please turn off proactive chat", "Pausing unsolicited conversation"),
    ("en", "hey can you turn off proactive chat", "Pausing unsolicited conversation"),
    ("en", "so how do I turn off proactive chat?", "Pausing unsolicited conversation"),
    ("en", "Hey, could you please enable proactive chat?", "Enabling proactive chat"),
    ("en", "Hey, I'm not sure if I should turn off proactive chat", None),
    ("en", "Neko, please, can my companion be the first to say hello?", "Enabling proactive chat"),
    ("en", "Could you tell me whether I should enable proactive chat?", None),
    ("en", "Not sure yet. Please turn on proactive chat.", "Enabling proactive chat"),
    ("en", "Please, how can I get her to talk to me first?", "Enabling proactive chat"),
    ("en", "Please can my companion be the first to say hello?", "Enabling proactive chat"),
    ("en", "Please, how do I get her to stop starting chats?", "Pausing unsolicited conversation"),
    ("ja", "自発的な会話を止めたいわけではない", None),
    ("ja", "自発的な会話をオンにしないでほしいわけではない", None),
    ("ja", "自発的な会話を有効にしないでほしいわけじゃありません", None),
    ("ja", "自発的な会話をオンにしないでほしい", "自発的な声かけを休止する"),
    ("ja", "自発的な会話を止めたい", "自発的な声かけを休止する"),
    ("zh-CN", "我不是不想开启主动搭话", None),
    ("zh-CN", "我不是不想开启主动搭话，但现在要关闭主动搭话", "让猫娘暂停主动打扰"),
    ("ru", "Не хочу отключить проактивный чат.", None),
    ("ru", "Подскажите, как отключить проактивный чат?", "Приостановка инициативных разговоров"),
    ("en", "Please, how do I allow her to watch my desktop?", "Allowing automatic screen viewing"),
    ("en", "Please how do I allow her to watch my desktop?", "Allowing automatic screen viewing"),
    ("en", "Please, I'm not sure if I want her to see my screen.", None),
    ("en", "I don't think I want her to see my screen.", None),
    ("en", "I'm not sure if I want her to see my screen.", None),
    ("en", "I want her to see my screen.", "Allowing automatic screen viewing"),
    ("en", "That's settled. How do I allow her to watch my desktop?", "Allowing automatic screen viewing"),
    ("ja", "画面の自動認識について、画面を見るのを止めたいわけではないです。", None),
    ("ja", "自分で画面を見るのを許可したいわけではない", None),
    ("ja", "画面の自動認識について、画面を見るのを止めたい", "プライバシーモードの働き"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않은데", "프라이버시 모드의 효과"),
    ("ko", "자동 화면 인식에 대해, 자동으로 내 화면을 보게 하고 싶지 않으면 어떻게 설정하나요?", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않았는데 이제는 보게 하고 싶어요", None),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않거든요", "프라이버시 모드의 효과"),
    ("ko", "자동으로 내 화면을 보게 하고 싶지 않거든", "프라이버시 모드의 효과"),
    ("ko", "자동 화면 인식에 대해, 화면을 보는 걸 막고 싶지 않아요.", None),
    ("ko", "자동 화면 인식에 대해, 화면을 보는 걸 막고 싶어요.", "프라이버시 모드의 효과"),
])
async def test_choice_direction_in_chat(tmp_path, language, question, expected):
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=GUIDES / f"{PACK_ID}.json")
    try:
        await service.start()
        result = await service.turn_context(text=question, language=language)
        ids = result["knowledge"]["card_ids"]
        assert ids == ([f"{PACK_ID}/{title_key(expected)}"] if expected else [])
    finally:
        await service.stop()


async def test_negated_proactive_chat_requests_retrieve_the_pausing_instructions(tmp_path):
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=GUIDES / f"{PACK_ID}.json")
    try:
        await service.start()
        for language, question, expected in [
            ("zh-TW", "不要打開主動搭話", "讓貓娘暫停主動打擾"),
            ("zh-CN", "不要打开主动搭话", "让猫娘暂停主动打扰"),
            ("zh-CN", "我不想开启主动搭话", "让猫娘暂停主动打扰"),
            ("en", "don't enable proactive chat", "Pausing unsolicited conversation"),
            ("en", "never turn on proactive chat", "Pausing unsolicited conversation"),
            ("ja", "自発的会話をオンにしないで", "自発的な声かけを休止する"),
            ("ko", "먼저 말 걸기 켜기 싫어", "먼저 말 걸기 일시 중지"),
            ("ru", "Не включай проактивный чат", "Приостановка инициативных разговоров"),
        ]:
            result = await service.turn_context(text=question, language=language)
            assert result["knowledge"]["card_ids"] == [f"{PACK_ID}/{title_key(expected)}"], question
    finally:
        await service.stop()


async def test_existing_pack_with_same_id_keeps_its_content_and_policy(tmp_path, monkeypatch):
    service = await _started(tmp_path)
    try:
        await _import(service, _pack(PACK_ID))
        existing = load_registry(tmp_path).packs[PACK_ID]
        await service.set_enabled(False)
    finally:
        await service.stop()
    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)
    try:
        await routes.start_knowledge_runtime(tmp_path)
        registry = load_registry(tmp_path)
        assert registry.packs[PACK_ID] == existing
        assert not registry.enabled
    finally:
        await routes.stop_knowledge_runtime()


async def test_user_replacement_after_default_install_survives_restart(tmp_path):
    path = GUIDES / f"{PACK_ID}.json"
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=path)
    try:
        await service.start()
        installed_digest = load_registry(tmp_path).project_guide_sha256
        await _import(service, _pack(PACK_ID))
        replacement = load_registry(tmp_path).packs[PACK_ID]
        assert replacement.pack_sha256 != installed_digest
    finally:
        await service.stop()
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=path)
    try:
        await service.start()
        assert load_registry(tmp_path).packs[PACK_ID] == replacement
    finally:
        await service.stop()


@pytest.mark.parametrize("initialized", [None, True])
async def test_chinese_only_upgrade_keeps_preferences_and_card_opt_outs(tmp_path, initialized):
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "project_guide_zh_cn_prerelease.json"
    legacy = json.loads(fixture.read_text(encoding="utf-8"))
    service = await _started(tmp_path)
    try:
        await _import(service, legacy)
        await service.set_entry_disabled(PACK_ID, "开启主动搭话", True)
        await service.set_pack_local_embedding(PACK_ID, False)
    finally:
        await service.stop()
    registry = load_registry(tmp_path)
    prior = replace(registry.packs[PACK_ID], origin="builtin", enabled=False, auto_context=False)
    assert prior.entries == 108
    assert prior.pack_sha256 == knowledge_service._CHINESE_PROJECT_GUIDE_SHA256
    payload = registry.with_pack(prior).to_json()
    del payload["project_guide_sha256"]
    if initialized is None:
        del payload["project_guide_initialized"]
    else:
        payload["project_guide_initialized"] = initialized
    (tmp_path / "registry.json").write_text(json.dumps(payload), encoding="utf-8")

    guides = tmp_path / "reordered-editions"
    shutil.copytree(GUIDES, guides)
    en_path = guides / "neko.project-guide.en.json"
    en = json.loads(en_path.read_text(encoding="utf-8"))
    en["entries"].reverse()
    en_path.write_text(json.dumps(en, ensure_ascii=False), encoding="utf-8")
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=guides / f"{PACK_ID}.json")
    try:
        await service.start()
        record = load_registry(tmp_path).packs[PACK_ID]
        assert record.entries == 648
        assert record.installed_at == prior.installed_at
        assert not record.enabled and not record.auto_context and not record.local_embedding
        assert set(record.disabled_titles) == {
            title_key(title) for title in (
                "开启主动搭话", "開啟主動搭話", "Enabling proactive chat", "自分から話しかけてもらう設定",
                "먼저 말 걸기 켜기", "Как включить инициативные беседы",
            )
        }
    finally:
        await service.stop()


def test_retired_guide_aliases_preserve_editions_without_disabling_unrelated_titles():
    def card(title, topic, language, *aliases):
        return knowledge_service.KnowledgeEntry(title, "", title, {"alias": aliases},
                                               (f"translation:{topic}:{language}",))

    en = card("Loan", "loan", "en", "Borrow", "Shared", "Hours")
    fr = card("Prêt", "loan", "fr", "Emprunt", "Shared")
    hours = card("Hours", "hours", "en")
    new = (en, fr, hours, card("貸出", "loan", "ja"))
    old = (en, fr)
    # Only a unique alias can identify a retired card. A collision with a
    # different new title or another edition must leave both available.
    assert knowledge_service._guide_opt_outs({"borrow", "shared", "hours"}, old, new) == ({"loan"}, True)
    assert knowledge_service._guide_opt_outs({"borrow", "emprunt"}, old, new) == ({"loan", "prêt", "貸出"}, True)


async def test_restored_guide_topic_stays_enabled_after_upgrade(tmp_path):
    root = tmp_path / "library"
    guides = tmp_path / "guides"
    shutil.copytree(GUIDES, guides)
    path = guides / f"{PACK_ID}.json"
    en = json.loads((guides / "neko.project-guide.en.json").read_text(encoding="utf-8"))
    current_title = next(card["title"] for card in en["entries"] if "translation:guide-079:en" in card["tags"])
    retired = title_key("Disabling one knowledge card")
    retired_zh = title_key("只禁用某张知识卡")
    service = knowledge_service.KnowledgeService(root, project_guide=path)
    try:
        await service.start()
        await service.set_entry_disabled(PACK_ID, "隐私模式的作用", True)
    finally:
        await service.stop()
    registry = load_registry(root)
    record = registry.packs[PACK_ID]
    retained = set(record.disabled_titles)
    legacy = replace(record, disabled_titles=tuple(sorted(retained | {retired, retired_zh})))
    knowledge_service.save_registry(root, registry.with_pack(legacy))

    service = knowledge_service.KnowledgeService(root, project_guide=path)
    try:
        await service.start()
        await service.set_entry_disabled(PACK_ID, current_title, True)
        await service.set_entry_disabled(PACK_ID, "停用知识主题及其译文", False)
        assert set(load_registry(root).packs[PACK_ID].disabled_titles) == retained
    finally:
        await service.stop()

    revised = json.loads(path.read_text(encoding="utf-8"))
    revised["entries"][0]["content"] += " Revised."
    path.write_text(json.dumps(revised, ensure_ascii=False), encoding="utf-8")
    service = knowledge_service.KnowledgeService(root, project_guide=path)
    try:
        await service.start()
        updated = load_registry(root).packs[PACK_ID]
        assert updated.pack_sha256 != record.pack_sha256
        assert set(updated.disabled_titles) == retained
        result = await service.query(query=current_title, language="en")
        assert result["card_ids"][0] == f"{PACK_ID}/{title_key(current_title)}"
    finally:
        await service.stop()


@pytest.mark.parametrize("damage", [
    "intact", "stale_title", "retired_alias", "missing", "truncated", "verified_history", "unusable_index", "unmapped_title",
    "damaged_only", "writeback_denied",
])
async def test_five_language_upgrade_preserves_topic_and_individual_opt_outs(tmp_path, monkeypatch, damage):
    path = GUIDES / f"{PACK_ID}.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    for language in ("en", "ja", "ko", "ru"):
        edition = GUIDES / f"neko.project-guide.{language}.json"
        old["entries"].extend(json.loads(edition.read_text(encoding="utf-8"))["entries"])
    renamed = next(entry for entry in old["entries"] if "translation:guide-079:en" in entry["tags"])
    new_title = title_key(renamed["title"])
    retired_title = "Disabling one knowledge card"
    if damage != "retired_alias":
        renamed["title"] = retired_title
    old["material_type"] = "corpus"
    root = tmp_path / "library"
    service = await _started(root)
    try:
        await _import(service, old)
        await service.set_entry_disabled(PACK_ID, "隐私模式的作用", True)
        await service.set_pack_auto_context(PACK_ID, False)
    finally:
        await service.stop()
    # This was a bundled installation. One topic was fully disabled and an
    # older client disabled only the Simplified Chinese card of another.
    registry = load_registry(root)
    previous = registry.packs[PACK_ID]
    assert previous.entries == 540 and len(previous.disabled_titles) == 5
    disabled = (*previous.disabled_titles, "开启主动搭话", title_key(retired_title))
    if damage in ("stale_title", "unmapped_title"):
        disabled += ("retired and unrecognized title",)
    prior = replace(previous, origin="builtin", disabled_titles=tuple(sorted(disabled)))
    knowledge_service.save_registry(root, replace(registry.with_pack(prior), project_guide_sha256=prior.pack_sha256))
    active = root / "packs" / previous.file_name
    history = root / "history" / PACK_ID / previous.file_name
    if damage == "verified_history":
        history.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(active, history)
        (root / "knowledge.db").unlink()
    no_catalogue = damage in ("unusable_index", "unmapped_title", "damaged_only")
    if no_catalogue:
        with sqlite3.connect(root / "knowledge.db") as db:
            db.execute("UPDATE entries SET terms_json = ? WHERE pack_id = ? AND title = ?",
                       ("{", PACK_ID, renamed["title"]))
        history.parent.mkdir(parents=True, exist_ok=True)
        if damage != "damaged_only":
            history.write_bytes(b"bad history")
    if damage in ("missing", "writeback_denied", "unusable_index", "unmapped_title"):
        active.unlink()
    elif damage in ("truncated", "verified_history", "damaged_only"):
        active.write_bytes(b"{")
    if damage == "writeback_denied":
        service = knowledge_service.KnowledgeService(root, project_guide=path)
        write = knowledge_service.atomic_write_bytes

        def no_pack_writes(dest, data):
            if dest.parent == active.parent:
                raise PermissionError("pack folder is read-only")
            return write(dest, data)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(knowledge_service, "atomic_write_bytes", no_pack_writes)
                await service.start()
                assert load_registry(root).packs[PACK_ID] == prior
                result = await service.query(query="How do I turn on proactive chat?", language="en")
                assert result["card_ids"][0] == f"{PACK_ID}/enabling proactive chat"
        finally:
            await service.stop()
    service = knowledge_service.KnowledgeService(root, project_guide=path)
    try:
        await service.start()
        current = load_registry(root).packs[PACK_ID]
        assert current.pack_sha256 != previous.pack_sha256
        assert previous.declared_material_type == "corpus" and current.declared_material_type == "knowledge"
        assert current.installed_at == previous.installed_at and not current.auto_context
        assert current.enabled == (damage != "unmapped_title")
        assert new_title in current.disabled_titles and title_key(retired_title) not in current.disabled_titles
        if no_catalogue:
            # The original languages are unknowable. Protect all translations
            # of the three recognized topics; unrelated cards stay searchable.
            assert "enabling proactive chat" in current.disabled_titles
            assert len(current.disabled_titles) == 18
            if damage == "damaged_only":
                assert history.read_bytes() == b"{"
        else:
            assert set(current.disabled_titles) == {*previous.disabled_titles, "隱私模式的作用", "开启主动搭话", new_title}
            assert knowledge_service.pack_sha256(history.read_bytes()) == previous.pack_sha256
        assert not (root / "packs" / previous.file_name).exists()
        result = await service.query(query="How do I turn on proactive chat?", language="en")
        if no_catalogue:
            assert f"{PACK_ID}/enabling proactive chat" not in result["card_ids"]
            result = await service.query(query="喵宇宙有什么", language="zh-CN")
            assert bool(result["card_ids"]) == current.enabled
        else:
            assert result["card_ids"][0] == f"{PACK_ID}/enabling proactive chat"
    finally:
        await service.stop()
    service = knowledge_service.KnowledgeService(root, project_guide=path)
    try:
        monkeypatch.setattr(service._store, "replace_pack", lambda *a, **kw: pytest.fail("unchanged guide reindexed"))
        await service.start()
        assert load_registry(root).packs[PACK_ID] == current
        if damage == "unmapped_title":
            await service.set_pack_enabled(PACK_ID, True)
    finally:
        await service.stop()

    if damage == "unmapped_title":
        newer = tmp_path / "next-release"
        shutil.copytree(GUIDES, newer)
        revised_path = newer / path.name
        revised = json.loads(revised_path.read_text(encoding="utf-8"))
        revised["entries"][0]["content"] += " Revised."
        revised_path.write_text(json.dumps(revised, ensure_ascii=False), encoding="utf-8")
        service = knowledge_service.KnowledgeService(root, project_guide=revised_path)
        try:
            await service.start()
            updated = load_registry(root).packs[PACK_ID]
            assert updated.pack_sha256 != current.pack_sha256
            assert updated.enabled and updated.disabled_titles == current.disabled_titles
            assert (await service.query(query="喵宇宙有什么", language="zh-CN"))["card_ids"]
        finally:
            await service.stop()


async def test_first_turn_can_wait_for_startup_within_its_budget(tmp_path, monkeypatch):
    allow_start = asyncio.Event()
    start = routes.start_knowledge_runtime

    async def delayed_start(root):
        await allow_start.wait()
        await start(root)

    monkeypatch.setattr(routes, "start_knowledge_runtime", delayed_start)
    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)
    app = FastAPI()
    app.include_router(routes.router)
    url = "/internal/knowledge/turn_context"
    routes.spawn_knowledge_runtime(tmp_path)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            # A blocked startup yields well before the caller's full deadline.
            short = await asyncio.wait_for(
                http.post(url, json={"text": "主动搭话怎么开", "budget_ms": 800}), timeout=0.7,
            )
            assert short.status_code == 503
            with monkeypatch.context() as patch:
                patch.setattr(asyncio, "wait", lambda *a, **kw: pytest.fail("no budget left for startup"))
                minimum = await http.post(url, json={"text": "主动搭话怎么开", "budget_ms": 50})
                assert minimum.status_code == 503
            wait = asyncio.wait

            async def check_default(tasks, *, timeout):
                assert timeout == pytest.approx(0.75)
                return await wait(tasks, timeout=0)

            with monkeypatch.context() as patch:
                patch.setattr(asyncio, "wait", check_default)
                pending = await http.post(url, json={"text": "主动搭话怎么开", "budget_ms": 0})
                assert pending.status_code == 503
            allow_start.set()
            response = await http.post(url, json={"text": "主动搭话怎么开", "budget_ms": 2000})
            assert response.json()["knowledge"]["card_ids"] == [f"{PACK_ID}/开启主动搭话"]
    finally:
        await routes.stop_knowledge_runtime()


async def test_failed_install_keeps_existing_library_and_retries_next_start(tmp_path, monkeypatch):
    from services.knowledge import service as module

    service = await _started(tmp_path)
    try:
        await _import(service, _pack("my-notes"))
        await service.set_enabled(False)
        existing = load_registry(tmp_path).packs["my-notes"]
    finally:
        await service.stop()
    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)

    def fail_save(root, registry):
        raise OSError("disk full")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(module, "save_registry", fail_save)
            await routes.start_knowledge_runtime(tmp_path)
            assert routes._service.availability()["ready"]
            assert PACK_ID not in routes._service._store.pack_versions()
            registry = load_registry(tmp_path)
            assert not registry.project_guide_initialized
            assert registry.packs == {"my-notes": existing}
            await routes.stop_knowledge_runtime()
        await routes.start_knowledge_runtime(tmp_path)
        registry = load_registry(tmp_path)
        assert registry.project_guide_initialized and PACK_ID in registry.packs
        assert not registry.enabled and registry.packs["my-notes"] == existing
    finally:
        await routes.stop_knowledge_runtime()


@pytest.mark.parametrize("remove", [True, False])
async def test_deferred_legacy_upgrade_remembers_explicit_removal(tmp_path, monkeypatch, remove):
    path = GUIDES / f"{PACK_ID}.json"
    fixture = Path(__file__).resolve().parents[1] / "fixtures/project_guide_zh_cn_prerelease.json"
    service = await _started(tmp_path)
    try:
        await _import(service, json.loads(fixture.read_text(encoding="utf-8")))
    finally:
        await service.stop()
    registry = load_registry(tmp_path)
    registry = registry.with_pack(replace(registry.packs[PACK_ID], origin="builtin"))
    knowledge_service.save_registry(tmp_path, replace(registry, project_guide_initialized=False))
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=path)

    def full(*args):
        raise knowledge_service.KnowledgeUnavailable("capacity_exceeded")

    monkeypatch.setattr(service, "_check_commit_capacity", full)
    try:
        await service.start()
        assert load_registry(tmp_path).packs[PACK_ID].entries == 108
        if remove:
            await service.remove_pack(PACK_ID)
    finally:
        await service.stop()
    service = knowledge_service.KnowledgeService(tmp_path, project_guide=path)
    try:
        await service.start()
        registry = load_registry(tmp_path)
        assert registry.project_guide_initialized
        if remove:
            assert PACK_ID not in registry.packs
        else:
            assert registry.packs[PACK_ID].entries == 648
    finally:
        await service.stop()
