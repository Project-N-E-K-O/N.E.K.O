# -*- coding: utf-8 -*-
"""Unit tests for user chat stickers: prompts, local store, auto-vision, and router."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from config.prompts import prompts_sticker
from config.prompts.prompts_visit import VISIT_FORBIDDEN_TERMS
from utils.sticker_vision import (
    describe_sticker_image,
    prepare_sticker_vision_data_url,
)
from utils.user_sticker_store import (
    BUILTIN_CAT_STICKERS,
    USER_STICKER_LIMITS,
    UserStickerStore,
    UserStickerStoreError,
    prepare_sticker_upload,
)


def _make_png(width: int = 64, height: int = 64, color=(255, 180, 120, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_animated_gif(frames: int = 3, size: tuple[int, int] = (48, 48)) -> bytes:
    imgs = [
        Image.new("RGBA", size, (40 * i, 120, 220, 255))
        for i in range(frames)
    ]
    buf = io.BytesIO()
    imgs[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=imgs[1:],
        duration=80,
        loop=0,
    )
    return buf.getvalue()


def _make_config_manager(tmp_path: Path) -> SimpleNamespace:
    stickers_dir = tmp_path / "user_stickers"
    project_root = Path(__file__).resolve().parents[2]
    return SimpleNamespace(
        app_docs_dir=tmp_path,
        anchor_root=tmp_path,
        user_stickers_dir=stickers_dir,
        project_root=project_root,
        load_root_state=lambda: {"mode": "normal"},
        ensure_user_stickers_directory=lambda: (stickers_dir.mkdir(parents=True, exist_ok=True), True)[1],
    )


# ── Prompt & i18n contracts ─────────────────────────────────────────────────


def test_sticker_prompts_cover_all_8_locales_and_respect_limits():
    expected_locales = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    tables = [
        prompts_sticker.STICKER_VISION_USER_PROMPTS,
        prompts_sticker.BUILTIN_STICKER_AI_DESCRIPTIONS,
        prompts_sticker.BUILTIN_STICKER_DEFAULT_LABELS,
        prompts_sticker.STICKER_TURN_SINGLE_TEMPLATES,
        prompts_sticker.STICKER_TURN_BATCH_TEMPLATES,
        prompts_sticker.STICKER_MEMORY_SINGLE_TEMPLATES,
        prompts_sticker.STICKER_MEMORY_BATCH_TEMPLATES,
        prompts_sticker.STICKER_FALLBACK_LABEL,
    ]
    for table in tables:
        assert expected_locales.issubset(table.keys())

    # Every default & fallback label must be strictly < 7 characters.
    for loc, label in prompts_sticker.STICKER_FALLBACK_LABEL.items():
        assert 1 <= len(label) < 7, f"fallback label too long for {loc}: {label!r}"
    for loc, mapping in prompts_sticker.BUILTIN_STICKER_DEFAULT_LABELS.items():
        assert set(mapping.keys()) == {spec.sticker_id for spec in BUILTIN_CAT_STICKERS}
        for sid, label in mapping.items():
            assert 1 <= len(label) < 7, f"builtin label too long for {loc}/{sid}: {label!r}"

    # No objectifying terms (e.g. master / 主人) anywhere in sticker prompts.
    for loc, forbidden in VISIT_FORBIDDEN_TERMS.items():
        check_texts = [
            prompts_sticker.STICKER_VISION_USER_PROMPTS.get(loc, ""),
            prompts_sticker.STICKER_TURN_SINGLE_TEMPLATES.get(loc, ""),
            prompts_sticker.STICKER_TURN_BATCH_TEMPLATES.get(loc, ""),
            prompts_sticker.STICKER_MEMORY_SINGLE_TEMPLATES.get(loc, ""),
            prompts_sticker.STICKER_MEMORY_BATCH_TEMPLATES.get(loc, ""),
            *prompts_sticker.BUILTIN_STICKER_AI_DESCRIPTIONS.get(loc, {}).values(),
        ]
        joined = "\n".join(check_texts).lower()
        is_cjk = loc in {"zh", "zh-TW", "ja", "ko"}
        for term in forbidden:
            if is_cjk:
                assert term.lower() not in joined, f"Forbidden term {term!r} found in {loc}"
            else:
                assert not re.search(rf"\b{re.escape(term.lower())}\b", joined), (
                    f"Forbidden term {term!r} found in {loc}"
                )


def test_normalize_sticker_label_enforces_under_7_chars():
    assert prompts_sticker.normalize_sticker_label("  「超级开心转圈圈呀」 ") == "超级开心转圈"
    assert len(prompts_sticker.normalize_sticker_label("1234567890")) == 6
    assert prompts_sticker.normalize_sticker_label("\x00\ud800  好耶 ") == "好耶"


def test_build_sticker_turn_text_single_and_batch():
    single_prompt, single_mem = prompts_sticker.build_sticker_turn_text(
        [{"label": "开心转圈", "description": "一只笑得满脸花瓣的白色小猫"}],
        language="zh-CN",
    )
    assert "一只笑得满脸花瓣的白色小猫" in single_prompt
    assert "开心转圈" in single_mem
    assert "花瓣" not in single_mem

    batch_prompt, batch_mem = prompts_sticker.build_sticker_turn_text(
        [
            {"label": "吓一跳", "description": "张大嘴巴吓一跳的小猫"},
            {"label": "气鼓鼓", "description": "头顶冒蒸汽气鼓鼓的小猫"},
        ],
        language="zh-CN",
    )
    assert "2" in batch_prompt
    assert "张大嘴巴吓一跳的小猫" in batch_prompt
    assert "头顶冒蒸汽气鼓鼓的小猫" in batch_prompt
    assert "吓一跳" in batch_mem and "气鼓鼓" in batch_mem


# ── Local store tests ───────────────────────────────────────────────────────


def test_store_lists_only_5_builtin_cats_and_serves_trimmed_png(tmp_path):
    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    catalog = store.list_stickers(language="zh-CN")
    ids = [item["id"] for item in catalog["items"]]
    assert ids == [
        "builtin-cat-happy",
        "builtin-cat-calm",
        "builtin-cat-angry",
        "builtin-cat-sad",
        "builtin-cat-surprise",
    ]
    assert all(not sid.startswith("builtin-yui") for sid in ids)
    assert all(item["kind"] == "builtin" and item["labelKey"].startswith("chat.stickerBuiltin") for item in catalog["items"])

    data, mime, etag = store.read_sticker_file("builtin-cat-happy")
    assert mime == "image/png"
    assert len(etag) == 16
    with Image.open(io.BytesIO(data)) as img:
        assert max(img.size) <= 256


def test_store_crud_preserves_gif_animation_and_downscales_huge_static(tmp_path):
    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)

    # Oversized static PNG auto-scales to <= 512px.
    prepared_big = prepare_sticker_upload(_make_png(900, 600))
    assert prepared_big.animated is False
    assert max(prepared_big.width, prepared_big.height) == 512

    created = store.create_sticker(
        prepared_big,
        label="超级无敌开心大笑",  # must be clamped to 6 chars
        description="一只举着小鱼干欢呼的小猫",
        vision_status="ok",
    )
    assert len(created["label"]) == 6
    assert created["description"] == "一只举着小鱼干欢呼的小猫"
    assert created["kind"] == "custom"

    # Animated GIF preserves frames intact.
    gif_bytes = _make_animated_gif(frames=4)
    prepared_gif = prepare_sticker_upload(gif_bytes)
    assert prepared_gif.animated is True
    assert prepared_gif.mime == "image/gif"
    assert prepared_gif.data == gif_bytes

    created_gif = store.create_sticker(prepared_gif, label="晃尾巴", description="开心地左右晃尾巴动图")
    served_bytes, served_mime, _ = store.read_sticker_file(created_gif["id"])
    assert served_mime == "image/gif"
    with Image.open(io.BytesIO(served_bytes)) as img:
        assert getattr(img, "n_frames", 1) == 4

    # Update label & description.
    updated = store.update_sticker(created["id"], label="小鱼干!", description="递给你一块香脆小鱼干")
    assert updated["label"] == "小鱼干!"
    assert updated["description"] == "递给你一块香脆小鱼干"

    # Order & hidden built-in persistence.
    reordered = store.update_preferences(
        order=[created["id"], "builtin-cat-sad"],
        hidden_builtins=["builtin-cat-angry"],
    )
    assert reordered["order"][0] == created["id"]
    assert reordered["hiddenBuiltins"] == ["builtin-cat-angry"]

    # Authoritative prompt resolution looks up stored full description by ID.
    prompt_text, mem_text, count = store.resolve_stickers_for_prompt(
        [{"id": created["id"], "label": "ignored", "description": "ignored"}, "builtin-cat-happy"],
        language="zh-CN",
    )
    assert count == 2
    assert "递给你一块香脆小鱼干" in prompt_text
    assert "粉色小花" in prompt_text
    assert "小鱼干!" in mem_text

    # Built-ins cannot be edited or deleted; path traversal rejected.
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.delete_sticker("builtin-cat-happy")
    assert exc_info.value.code == "builtin_sticker_immutable"

    with pytest.raises(UserStickerStoreError) as exc_info:
        store.read_sticker_file("../manifest.json")
    assert exc_info.value.status_code == 404

    # Delete custom sticker removes record and file.
    deleted_id = store.delete_sticker(created["id"])
    assert deleted_id == created["id"]
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.read_sticker_file(created["id"])
    assert exc_info.value.status_code == 404


def test_prepare_sticker_upload_rejects_bad_format_and_oversize():
    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(b"not an image at all")
    assert exc_info.value.code == "image_invalid"

    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(b"x" * (USER_STICKER_LIMITS["maxImageBytes"] + 1))
    assert exc_info.value.status_code == 413


# ── Auto-vision tests ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_describe_sticker_image_parses_json_and_enforces_short_label(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    fake_choice = SimpleNamespace(
        config={"model": "gpt-4o-mini", "api_key": "k", "base_url": "https://api.example/v1"},
        vision_skipped=False,
    )
    captured_kwargs = {}

    class _FakeClient:
        async def ainvoke(self, messages, **kwargs):
            return SimpleNamespace(
                content='```json\n{"label": "超绝震惊大瞪眼", "description": "一只瞪圆双眼举起爪子表示不敢相信的橘猫，配文真的假的"}\n```'
            )

    async def _fake_create_llm(**kwargs):
        captured_kwargs.update(kwargs)
        return _FakeClient()

    async def _fake_run_image_call(choice, fn, *, where, has_image):
        return await fn(choice.config)

    monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: fake_choice)
    monkeypatch.setattr("utils.sticker_vision.run_image_call", _fake_run_image_call)
    monkeypatch.setattr("utils.sticker_vision.create_chat_llm_async", _fake_create_llm)

    result = await describe_sticker_image(cm, _make_animated_gif(frames=2), language="zh-CN", filename="shock.gif")
    assert result.status == "ok"
    assert result.label == "超绝震惊大瞪"
    assert len(result.label) < 7
    assert "不敢相信的橘猫" in result.description
    assert "temperature" not in captured_kwargs
    assert captured_kwargs["max_completion_tokens"] > 0
    assert captured_kwargs["timeout"] > 0


@pytest.mark.asyncio
async def test_describe_sticker_image_degrades_gracefully_when_unavailable(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    monkeypatch.setattr(
        "utils.sticker_vision.resolve_image_model",
        lambda _cm: SimpleNamespace(config={"model": "", "api_key": ""}, vision_skipped=False),
    )
    result = await describe_sticker_image(cm, _make_png(), language="zh-CN", filename="小鱼干表情.png")
    assert result.status == "unavailable"
    assert result.label == "小鱼干表情"
    assert len(result.label) < 7


def test_prepare_sticker_vision_data_url_flattens_animated_gif():
    data_url = prepare_sticker_vision_data_url(_make_animated_gif(frames=3))
    assert data_url.startswith("data:image/jpeg;base64,")


# ── FastAPI router tests ────────────────────────────────────────────────────


def test_sticker_router_end_to_end(tmp_path, monkeypatch):
    from main_routers import sticker_router

    cm = _make_config_manager(tmp_path)
    monkeypatch.setattr(sticker_router, "get_config_manager", lambda: cm)
    monkeypatch.setattr(sticker_router, "_validate_local_mutation_request", lambda _req: None)
    monkeypatch.setattr(sticker_router, "is_sticker_vision_available", lambda _cm: True)

    fake_vision = AsyncMock(
        return_value=SimpleNamespace(
            label="递鱼干",
            description="一只双手奉上小鱼干、眼神期待的小猫",
            status="ok",
        )
    )
    monkeypatch.setattr(sticker_router, "describe_sticker_image", fake_vision)

    app = FastAPI()
    app.dependency_overrides[sticker_router.verify_local_access] = lambda: None
    app.include_router(sticker_router.router)
    client = TestClient(app)

    # GET /api/stickers
    r_list = client.get("/api/stickers?language=zh-CN")
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["ok"] is True
    assert body["visionAvailable"] is True
    assert len(body["items"]) == 5

    # POST /api/stickers triggers auto vision & saves <7 char label + full description
    r_create = client.post(
        "/api/stickers",
        files={"file": ("fish.png", _make_png(), "image/png")},
        data={"language": "zh-CN"},
    )
    assert r_create.status_code == 201
    created = r_create.json()["item"]
    assert created["label"] == "递鱼干"
    assert created["description"] == "一只双手奉上小鱼干、眼神期待的小猫"
    assert r_create.json()["visionStatus"] == "ok"
    fake_vision.assert_awaited_once()

    # GET /api/stickers/{id}/file with ETag + 304
    r_file = client.get(f"/api/stickers/{created['id']}/file")
    assert r_file.status_code == 200
    assert r_file.headers["x-content-type-options"] == "nosniff"
    etag = r_file.headers["etag"]
    r_304 = client.get(f"/api/stickers/{created['id']}/file", headers={"If-None-Match": etag})
    assert r_304.status_code == 304

    # PATCH /api/stickers/{id} allows user to edit label & description
    r_patch = client.patch(
        f"/api/stickers/{created['id']}",
        json={"label": "送小鱼", "description": "诚恳送上小鱼干"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["item"]["label"] == "送小鱼"

    # PUT /api/stickers/order
    r_order = client.put(
        "/api/stickers/order",
        json={"order": ["builtin-cat-happy", created["id"]], "hiddenBuiltins": ["builtin-cat-sad"]},
    )
    assert r_order.status_code == 200
    assert r_order.json()["order"][0] == "builtin-cat-happy"
    assert r_order.json()["hiddenBuiltins"] == ["builtin-cat-sad"]

    # DELETE /api/stickers/{id}
    r_del = client.delete(f"/api/stickers/{created['id']}")
    assert r_del.status_code == 200
    assert r_del.json()["deletedId"] == created["id"]
