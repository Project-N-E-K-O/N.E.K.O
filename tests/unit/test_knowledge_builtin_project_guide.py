"""Exercise default project knowledge through the Memory Server startup path."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.memory_server import knowledge_routes as routes
from services.knowledge.registry import load_registry, save_registry
from services.knowledge.text import title_key
from tests.knowledge_fixtures import _import, _pack, _started

pytestmark = pytest.mark.unit
PACK_ID = "neko.project-guide.zh-cn"
GUIDES = Path(__file__).resolve().parents[2] / "assets" / "knowledge"


async def test_project_guide_is_ready_for_chat_and_respects_user_choices(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)
    try:
        await routes.start_knowledge_runtime(tmp_path)
        service = routes._service
        record = load_registry(tmp_path).packs[PACK_ID]
        assert record.enabled and record.auto_context and record.origin == "builtin"
        assert record.entries == 540
        for language, question, title in [
            ("zh-CN", "主动搭话怎么开", "开启主动搭话"),
            ("zh-CN", "隐私模式是什么", "隐私模式的作用"),
            ("en", "How do I turn on proactive chat?", "Enabling proactive chat"),
            ("en", "What is privacy mode?", "What privacy mode does"),
            ("ja", "自発的会話の設定はどこ？", "自分から話しかけてもらう設定"),
            ("ja", "プライバシーモードを使うとどうなる？", "プライバシーモードの働き"),
            ("ko", "먼저 말 걸기 어떻게 켜요?", "먼저 말 걸기 켜기"),
            ("ko", "프라이버시 모드를 켜면 어떻게 돼요?", "프라이버시 모드의 효과"),
            ("ru", "Как включить проактивный чат?", "Как включить инициативные беседы"),
            ("ru", "Что делает приватный режим?", "Действие режима приватности"),
        ]:
            context = await service.turn_context(text=question, language=language)
            assert context["knowledge"]["card_ids"] == [f"{PACK_ID}/{title_key(title)}"], question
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


async def test_chinese_only_upgrade_keeps_preferences_and_card_opt_outs(tmp_path, monkeypatch):
    legacy = json.loads((GUIDES / f"{PACK_ID}.json").read_text(encoding="utf-8"))
    service = await _started(tmp_path)
    try:
        await _import(service, legacy)
        await service.set_entry_disabled(PACK_ID, "开启主动搭话", True)
        await service.set_pack_local_embedding(PACK_ID, False)
    finally:
        await service.stop()
    registry = load_registry(tmp_path)
    prior = replace(registry.packs[PACK_ID], origin="builtin", enabled=False, auto_context=False)
    save_registry(tmp_path, replace(registry.with_pack(prior), project_guide_initialized=True))

    monkeypatch.setattr(routes, "_resolve_embedding_service", lambda: None)
    try:
        await routes.start_knowledge_runtime(tmp_path)
        record = load_registry(tmp_path).packs[PACK_ID]
        assert record.entries == 540
        assert record.installed_at == prior.installed_at
        assert not record.enabled and not record.auto_context and not record.local_embedding
        assert set(record.disabled_titles) == {
            title_key(title) for title in (
                "开启主动搭话", "Enabling proactive chat", "自分から話しかけてもらう設定",
                "먼저 말 걸기 켜기", "Как включить инициативные беседы",
            )
        }
    finally:
        await routes.stop_knowledge_runtime()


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
            short = await http.post(url, json={"text": "主动搭话怎么开", "budget_ms": 50})
            assert short.status_code == 503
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
