# -*- coding: utf-8 -*-
"""Unit tests for user chat stickers: prompts, local store, auto-vision, and router."""

from __future__ import annotations

import asyncio
import base64
import io
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from PIL import Image

from config.prompts import prompts_sticker
from config.prompts.prompts_visit import VISIT_FORBIDDEN_TERMS
from utils.legacy_vision import (
    ChatModelImageUnsupported,
    ImageModelChoice,
    _reset_for_tests as reset_legacy_vision_for_tests,
    mark_chat_image_refused,
)
from utils.sticker_vision import (
    STICKER_VISION_SYSTEM_MAX_TOKENS,
    describe_sticker_image,
    is_sticker_vision_available,
    prepare_sticker_vision_data_url,
)
from utils.user_sticker_store import (
    BUILTIN_CAT_STICKERS,
    USER_STICKER_LIMITS,
    USER_STICKER_MAX_MULTIPART_BODY_BYTES,
    UserStickerStore,
    UserStickerStoreError,
    prepare_sticker_upload,
)

from tests.support.cut_off_work import until_cut_off


def _make_png(width: int = 64, height: int = 64, color=(255, 180, 120, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_animated_gif(frames: int = 3, size: tuple[int, int] = (48, 48)) -> bytes:
    imgs = [
        Image.new("RGBA", size, ((i * 29) % 256, (i * 67 + 40) % 256, (i * 113 + 80) % 256, 255))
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
        disposal=2,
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

    assert len(prompts_sticker.STICKER_VISION_SYSTEM_PROMPT.encode("utf-8")) <= STICKER_VISION_SYSTEM_MAX_TOKENS
    for prompt in prompts_sticker.STICKER_VISION_USER_PROMPTS.values():
        assert len(prompt.encode("utf-8")) <= prompts_sticker.STICKER_VISION_USER_PROMPT_MAX_TOKENS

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


def test_build_sticker_turn_text_large_batch_preserves_tail_stickers():
    items = [
        {
            "label": f"图{i:02d}",
            "description": f"第{i:02d}张表情包的详细画面描述，" + ("这是一段很长的背景神态文字说明" * 6),
        }
        for i in range(1, 21)
    ]
    prompt_text, memory_text = prompts_sticker.build_sticker_turn_text(items, language="zh-CN")
    assert "(1) 图01" in prompt_text
    assert "(20) 图20" in prompt_text
    assert prompt_text.endswith("]")
    assert "图20" in memory_text


def test_build_sticker_turn_text_monotonic_with_label_prefixed_desc_and_emoji_memory_summary(monkeypatch):
    from config import PERSONA_RENDER_ENCODING
    from utils import tokenize as _tok
    from utils.tokenize import count_tokens, truncate_to_tokens

    # Follow tests/unit/test_truncate_at_boundary.py: skip only the BPE test if
    # the tiktoken table is unavailable offline (heuristic path has its own test).
    enc = _tok._get_encoder(PERSONA_RENDER_ENCODING)
    if enc is None:
        pytest.skip("tiktoken encoding unavailable; heuristic path covered separately")
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda _encoding=PERSONA_RENDER_ENCODING: enc)
    monkeypatch.setattr("config._runtime._truncate_to_tokens", truncate_to_tokens)

    emoji_label = "🦄🦥🪸🪼开心"
    items = [
        {"label": emoji_label, "description": f"{emoji_label} 可爱的白猫正在开心地转圈"}
        for _ in range(15)
    ] + [{"label": emoji_label, "description": "可爱的白猫正在开心地转圈"}]
    prompt_text, _ = prompts_sticker.build_sticker_turn_text(items, language="zh-CN")
    assert "(16)" in prompt_text
    assert prompt_text.endswith("]")
    assert "白猫" in prompt_text
    assert count_tokens(prompt_text) <= prompts_sticker.STICKER_TURN_MAX_TOKENS

    # 24 multi-emoji labels exceed STICKER_MEMORY_MAX_TOKENS -> keep complete entries + (+N) suffix.
    heavy_items = [{"label": "🦄🦥🪸🪼🪻🫏", "description": "desc"} for _ in range(24)]
    _, heavy_mem = prompts_sticker.build_sticker_turn_text(heavy_items, language="zh-CN")
    assert heavy_mem.endswith("]")
    assert "(+" in heavy_mem
    assert "🦄🦥🪸🪼🪻🫏" in heavy_mem
    assert count_tokens(heavy_mem) <= prompts_sticker.STICKER_MEMORY_MAX_TOKENS


def test_build_sticker_turn_text_heuristic_fallback_respects_budget(monkeypatch):
    from utils.tokenize import count_tokens, truncate_to_tokens

    # Force byte-heuristic fallback (encoder unavailable) and confirm strict budget compliance.
    monkeypatch.setattr("utils.tokenize._get_encoder", lambda _encoding="o200k_base": None)
    monkeypatch.setattr("config._runtime._truncate_to_tokens", truncate_to_tokens)

    items = [
        {"label": f"图{i:02d}", "description": f"第{i:02d}张表情包描述内容" * 4}
        for i in range(1, 12)
    ]
    prompt_text, mem_text = prompts_sticker.build_sticker_turn_text(items, language="zh-CN")
    assert count_tokens(prompt_text) <= prompts_sticker.STICKER_TURN_MAX_TOKENS
    assert count_tokens(mem_text) <= prompts_sticker.STICKER_MEMORY_MAX_TOKENS
    assert "(11) 图11" in prompt_text
    assert prompt_text.endswith("]")


# ── Local store tests ───────────────────────────────────────────────────────


def test_store_lists_only_5_builtin_cats_and_serves_trimmed_png(tmp_path):
    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    catalog = store.list_stickers(language="zh-CN")
    assert catalog["degraded"] is False  # A new library has no manifest yet.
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


def test_sticker_edits_in_one_millisecond_keep_commit_order(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    monkeypatch.setattr("utils.user_sticker_store.time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    created = store.create_sticker(prepare_sticker_upload(_make_png()), label="猫", description="小猫")
    sid = created["id"]
    first = store.update_sticker(sid, label="困猫")
    second = UserStickerStore(cm).update_sticker(sid, description="小猫在打哈欠")
    assert created["updatedAt"] < first["updatedAt"] < second["updatedAt"]
    saved = next(item for item in store.list_stickers()["items"] if item["id"] == sid)
    assert saved == second
    assert (saved["label"], saved["description"]) == ("困猫", "小猫在打哈欠")


def test_stored_sticker_label_survives_preferences_and_description_edits(tmp_path):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    created = store.create_sticker(prepare_sticker_upload(_make_png()), label="【 (猫) 】", description="小猫")
    sid = created["id"]
    assert created["label"] == "(猫)"
    for catalog in (
        store.list_stickers(),
        store.update_preferences(order=[sid]),
        store.update_preferences(hidden_builtins=["builtin-cat-calm"]),
    ):
        assert next(item["label"] for item in catalog["items"] if item["id"] == sid) == "(猫)"
    assert store.update_sticker(sid, description="小猫在打哈欠")["label"] == "(猫)"
    manifest = json.loads((cm.user_stickers_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["items"][sid]["label"] == "(猫)"
    assert store.update_sticker(sid, label="「鱼」")["label"] == "鱼"


def test_sticker_edit_replaces_an_oversized_timestamp_without_losing_the_manifest(tmp_path, monkeypatch):
    import json
    import sys

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    prepared = prepare_sticker_upload(_make_png())
    sid = store.create_sticker(prepared, label="猫", description="小猫")["id"]
    other = store.create_sticker(prepared, label="鱼", description="小鱼")
    path = cm.user_stickers_dir / "manifest.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    # The old value fits Python's digit limit, but incrementing it adds a digit.
    digits = min(sys.get_int_max_str_digits() or 4300, 4300)
    raw["items"][sid]["updatedAt"] = int("9" * digits)
    path.write_text(json.dumps(raw), encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(UserStickerStoreError):
        store.update_sticker(sid, label="")
    assert path.read_bytes() == original

    monkeypatch.setattr("utils.user_sticker_store.time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    updated = store.update_sticker(sid, label="困猫")
    assert updated["updatedAt"] == 1_800_000_000_000
    saved = {item["id"]: item for item in store.list_stickers()["items"]}
    assert saved[sid] == updated
    assert saved[other["id"]] == other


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


def test_prepare_sticker_upload_and_vision_apply_exif_transpose():
    img = Image.new("RGB", (200, 100), (120, 180, 240))
    exif = Image.Exif()
    exif[274] = 6  # Orientation: Rotate 90 CW (displayed as 100x200)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    raw_jpeg = buf.getvalue()

    prepared = prepare_sticker_upload(raw_jpeg)
    assert (prepared.width, prepared.height) == (100, 200)
    with Image.open(io.BytesIO(prepared.data)) as saved:
        assert saved.size == (100, 200)
        assert saved.getexif().get(274) is None

    data_url = prepare_sticker_vision_data_url(raw_jpeg)
    b64_payload = data_url.split(",", 1)[1]
    with Image.open(io.BytesIO(base64.b64decode(b64_payload))) as vision_img:
        assert vision_img.size == (100, 200)


def test_prepare_sticker_upload_rejects_oversized_gif_frame_excess_frames_and_truncated_gif(monkeypatch):
    # 1. Excess frames (> maxAnimatedFrames) are explicitly rejected instead of skipping tail.
    too_many_gif = _make_animated_gif(frames=USER_STICKER_LIMITS["maxAnimatedFrames"] + 1, size=(4, 4))
    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(too_many_gif)
    assert exc_info.value.code == "animation_too_many_frames"

    # 2. Truncated multi-frame GIF (can trigger IndexError / OSError on n_frames or frame decode)
    #    must convert cleanly into structured image_invalid.
    long_gif = _make_animated_gif(frames=130, size=(8, 8))
    truncated_gif = long_gif[:-33]
    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(truncated_gif)
    assert exc_info.value.code == "image_invalid"

    # 3. Frame 2 expanding beyond maxImagePixels must be rejected BEFORE calling frame.load().
    base_gif = _make_animated_gif(frames=2, size=(4, 4))
    load_called = {"frame2": False}

    class _SafeFrame:
        size = (4, 4)
        tile = ()

        def load(self):
            return None

    class _BombFrame:
        size = (4097, 4097)
        tile = ()

        def load(self):
            load_called["frame2"] = True

    monkeypatch.setattr(
        "utils.user_sticker_store.ImageSequence.Iterator",
        lambda _img: iter([_SafeFrame(), _BombFrame()]),
    )
    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(base_gif)
    assert exc_info.value.code == "image_too_large_pixels"
    assert load_called["frame2"] is False

    # 4. Cumulative animated pixel budget rejects multi-frame high-res decode bombs BEFORE frame.load().
    load_count = {"n": 0}

    class _HeavyFrame:
        size = (3000, 3000)  # 9M pixels per frame (< 16M single-frame cap), 8 frames = 72M > 64M total cap
        tile = ()

        def load(self):
            load_count["n"] += 1

    monkeypatch.setattr(
        "utils.user_sticker_store.ImageSequence.Iterator",
        lambda _img: iter([_HeavyFrame() for _ in range(8)]),
    )
    with pytest.raises(UserStickerStoreError) as exc_info:
        prepare_sticker_upload(base_gif)
    assert exc_info.value.code == "animation_too_many_pixels"
    assert load_count["n"] == 7


@pytest.mark.parametrize("field", ["items", "order", "hiddenBuiltins"])
@pytest.mark.parametrize("damage", ["missing", "null", "wrong_type"])
def test_incomplete_sticker_manifest_is_display_only(tmp_path, field, damage):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    created = store.create_sticker(prepare_sticker_upload(_make_png()), label="cat", description="test")
    store.update_preferences(hidden_builtins=["builtin-cat-calm"])
    path = cm.user_stickers_dir / "manifest.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    if damage == "missing":
        del raw[field]
    elif damage == "null":
        raw[field] = None
    else:
        raw[field] = [] if field == "items" else {}
    path.write_text(json.dumps(raw), encoding="utf-8")
    before = path.read_bytes()

    catalog = store.list_stickers()
    assert catalog["degraded"] is True
    assert catalog["orderAvailable"] is (field != "order")
    assert catalog["hiddenBuiltinsAvailable"] is (field != "hiddenBuiltins")
    assert "builtin-cat-calm" in catalog["order"]
    if field != "items":
        assert created["id"] in catalog["order"]
    if field != "hiddenBuiltins":
        assert catalog["hiddenBuiltins"] == ["builtin-cat-calm"]
    with pytest.raises(UserStickerStoreError) as exc:
        store.update_preferences(hidden_builtins=["builtin-cat-happy"])
    assert (exc.value.code, exc.value.status_code) == ("manifest_corrupted", 503)
    assert path.read_bytes() == before


def test_sticker_catalog_distinguishes_temporary_fallback_from_empty_preferences(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    store.update_preferences(hidden_builtins=["builtin-cat-calm"])
    manifest_path = cm.user_stickers_dir / "manifest.json"
    read_text = Path.read_text

    def fail_manifest_read(path, *args, **kwargs):
        if path == manifest_path:
            raise PermissionError
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fail_manifest_read)
        catalog = store.list_stickers()
        assert catalog["degraded"] is True
        assert catalog["hiddenBuiltins"] == []
        assert catalog["hiddenBuiltinsAvailable"] is False
        assert catalog["orderAvailable"] is False
    restored = store.list_stickers()
    assert restored["degraded"] is False
    assert restored["hiddenBuiltinsAvailable"] is True
    assert restored["orderAvailable"] is True
    assert restored["hiddenBuiltins"] == ["builtin-cat-calm"]


@pytest.mark.parametrize("field", ["order", "hiddenBuiltins"])
@pytest.mark.parametrize(
    "unknown", ["builtin-cat-future", "sticker-00000000-0000-4000-8000-000000000001", {"invalid": True}]
)
def test_unknown_sticker_preference_keeps_known_preferences_usable(tmp_path, field, unknown):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    original = store.update_preferences(order=["builtin-cat-sad"], hidden_builtins=["builtin-cat-calm"])
    path = cm.user_stickers_dir / "manifest.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[field].insert(0, unknown)
    path.write_text(json.dumps(raw), encoding="utf-8")

    catalog = store.list_stickers()
    assert catalog["degraded"] is False
    assert catalog["orderAvailable"] is True
    assert catalog["hiddenBuiltinsAvailable"] is True
    assert catalog["order"] == original["order"]
    assert catalog["hiddenBuiltins"] == ["builtin-cat-calm"]
    assert catalog["items"] == original["items"]
    assert json.loads(path.read_text(encoding="utf-8")) == raw

    # The next write drops unknown IDs without changing the other preference.
    if field == "order":
        store.update_preferences(hidden_builtins=[])
    else:
        store.update_preferences(order=["builtin-cat-happy"])
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted[field] == original[field]
    assert not {"degraded", "orderAvailable", "hiddenBuiltinsAvailable"}.intersection(persisted)


def test_sticker_preferences_stay_readable_when_a_picture_fails_after_commit(tmp_path, monkeypatch):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    created = store.create_sticker(prepare_sticker_upload(_make_png()), label="猫", description="小猫")
    image = cm.user_stickers_dir / "files" / f"{created['id']}.png"
    write = store._write_manifest_locked

    def lose_image_after_save(manifest):
        write(manifest)
        image.unlink()

    monkeypatch.setattr(store, "_write_manifest_locked", lose_image_after_save)
    order = ["builtin-cat-sad", created["id"], "builtin-cat-calm"]
    saved = store.update_preferences(order=order, hidden_builtins=["builtin-cat-calm"])
    for catalog in (saved, store.list_stickers()):
        assert catalog["degraded"] is True
        assert catalog["orderAvailable"] is True
        assert catalog["hiddenBuiltinsAvailable"] is True
        assert catalog["order"][:3] == order
        assert [item["id"] for item in catalog["items"]] == [sid for sid in catalog["order"] if sid != created["id"]]
        assert catalog["hiddenBuiltins"] == ["builtin-cat-calm"]
    manifest = json.loads((cm.user_stickers_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "hiddenBuiltinsAvailable" not in manifest and "orderAvailable" not in manifest
    assert created["id"] in manifest["items"]


def test_store_manifest_isolates_corrupted_numeric_fields_and_sweeps_orphans(tmp_path, monkeypatch):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    created1 = store.create_sticker(prepare_sticker_upload(_make_png()), label="正常一", description="描述一")
    created2 = store.create_sticker(prepare_sticker_upload(_make_png()), label="正常二", description="描述二")

    # Corrupt numeric fields (including non-finite 1e999 -> inf) in one manifest entry -> catalog still loads cleanly.
    manifest_path = cm.user_stickers_dir / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw["items"][created1["id"]]["width"] = "abc"
    raw["items"][created1["id"]]["height"] = -5
    raw["items"][created1["id"]]["sizeBytes"] = "bad"
    raw["items"][created1["id"]]["createdAt"] = float("inf")
    manifest_path.write_text(
        json.dumps(raw).replace("Infinity", "1e999"),
        encoding="utf-8",
    )

    listing = store.list_stickers(language="zh-CN")
    by_id = {it["id"]: it for it in listing["items"]}
    assert created1["id"] in by_id and created2["id"] in by_id
    assert by_id[created1["id"]]["width"] == 0
    assert by_id[created1["id"]]["height"] == 0

    # Simulate unlink failing transiently during delete_sticker -> tracked in pendingCleanup,
    # counts toward maxTotalBytes as the SOLE reason for rejection, and sweeps once unlocked.
    deleted_file = cm.user_stickers_dir / "files" / f"{created2['id']}.png"
    surviving_file = cm.user_stickers_dir / "files" / f"{created1['id']}.png"
    orig_unlink = Path.unlink
    block_unlink = {"active": True}

    def _flaky_unlink(self, *args, **kwargs):
        if block_unlink["active"] and self == deleted_file:
            raise OSError("temporarily locked")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _flaky_unlink)
    store.delete_sticker(created2["id"])
    assert deleted_file.exists()

    next_prepared = prepare_sticker_upload(_make_png())
    exact_cap = surviving_file.stat().st_size + len(next_prepared.data) + deleted_file.stat().st_size - 1
    monkeypatch.setitem(USER_STICKER_LIMITS, "maxTotalBytes", exact_cap)
    # With deleted_file still locked, surviving + pendingCleanup + next_prepared == exact_cap + 1 -> rejected.
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.create_sticker(next_prepared, label="超配额", description="测试")
    assert exc_info.value.code == "sticker_quota_exceeded"

    # Once lock releases, retrying under the EXACT SAME exact_cap sweeps deleted_file and succeeds!
    block_unlink["active"] = False
    store.create_sticker(next_prepared, label="恢复后", description="成功入库")
    assert not deleted_file.exists()

    # Corrupted manifest.json must refuse mutating calls instead of overwriting or deleting existing images!
    assert surviving_file.exists()

    # 1. Malformed `items` section (list instead of dict) must fail strict writable read.
    bad_items_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    bad_items_raw["items"] = []
    manifest_path.write_text(json.dumps(bad_items_raw), encoding="utf-8")
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.create_sticker(prepare_sticker_upload(_make_png()), label="拒绝写", description="保护清单")
    assert exc_info.value.code == "manifest_corrupted"
    assert exc_info.value.status_code == 503

    # 2. Restoring valid JSON + simulating transient stat() failure on surviving_file must ALSO refuse writes.
    manifest_path.write_text(json.dumps(raw).replace("Infinity", "1e999"), encoding="utf-8")
    # Ensure created2 is removed from raw so only surviving_file is expected.
    raw_valid = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_valid["items"].pop(created2["id"], None)
    manifest_path.write_text(json.dumps(raw_valid), encoding="utf-8")
    orig_stat = Path.stat

    def _flaky_stat(self, *args, **kwargs):
        if self == surviving_file:
            raise OSError("transient stat failure")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _flaky_stat)
    assert store.list_stickers()["degraded"] is True
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.update_preferences(hidden_builtins=["builtin-cat-calm"])
    assert exc_info.value.code == "manifest_corrupted"
    monkeypatch.setattr(Path, "stat", orig_stat)

    # 3. Corrupted JSON refuses mutations while read-only list degrades cleanly.
    manifest_path.write_text("{corrupted json", encoding="utf-8")
    # Read-only listing still degrades cleanly to built-ins.
    degraded = store.list_stickers(language="zh-CN")
    assert degraded["degraded"] is True
    assert len(degraded["items"]) == 5
    # Mutating create_sticker refuses and leaves surviving_file untouched!
    with pytest.raises(UserStickerStoreError) as exc_info:
        store.create_sticker(prepare_sticker_upload(_make_png()), label="不误删", description="保护旧图")
    assert exc_info.value.code == "manifest_corrupted"
    assert exc_info.value.status_code == 503
    assert surviving_file.exists()


def test_read_sticker_file_tolerates_unrelated_missing_file_and_rollback_retains_pending_cleanup(
    tmp_path, monkeypatch
):
    import json

    cm = _make_config_manager(tmp_path)
    store = UserStickerStore(cm)
    a = store.create_sticker(prepare_sticker_upload(_make_png()), label="贴纸A", description="A")
    b = store.create_sticker(prepare_sticker_upload(_make_png()), label="贴纸B", description="B")

    # Delete A's image file behind the store's back: read_sticker_file(B) must still succeed!
    file_a = cm.user_stickers_dir / "files" / f"{a['id']}.png"
    file_a.unlink()
    data_b, mime_b, _ = store.read_sticker_file(b["id"])
    assert mime_b == "image/png"
    assert len(data_b) > 0

    # Restore clean single-item manifest with an existing locked pendingCleanup entry P.
    manifest_path = cm.user_stickers_dir / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw["items"].pop(a["id"], None)
    old_p = cm.user_stickers_dir / "files" / "sticker-00000000-0000-4000-8000-000000000001.png"
    old_p.write_bytes(b"old-p")
    raw["pendingCleanup"] = [old_p.name]
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")

    # During create_sticker: initial sweep fails to unlink old_p; write-ahead succeeds;
    # final commit fails; rollback fails to unlink new target N while old_p CAN now be unlinked.
    # N MUST remain in pendingCleanup when rollback persists the trimmed list!
    orig_unlink = Path.unlink
    orig_write = store._write_manifest_locked
    state = {"writes": 0, "p_locked": True}

    def _controlled_write(m):
        state["writes"] += 1
        if state["writes"] == 2:
            # Final commit fails; simultaneously unlock old_p so rollback sweep sees swept_changed=True.
            state["p_locked"] = False
            raise OSError("simulated final commit failure")
        return orig_write(m)

    def _controlled_unlink(self, *args, **kwargs):
        if self == old_p and state["p_locked"]:
            raise OSError("p locked initially")
        if self != old_p and self.parent == cm.user_stickers_dir / "files":
            raise OSError("new target N locked during rollback")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(store, "_write_manifest_locked", _controlled_write)
    monkeypatch.setattr(Path, "unlink", _controlled_unlink)

    with pytest.raises(OSError, match="simulated final commit failure"):
        store.create_sticker(prepare_sticker_upload(_make_png()), label="新图N", description="N")

    after = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert old_p.name not in after["pendingCleanup"]
    assert any(name.endswith(".png") and name != f"{b['id']}.png" for name in after["pendingCleanup"])


def test_user_stickers_preserved_in_legacy_runtime_inventory_not_cloudsave(tmp_path):
    from utils.cloudsave_runtime._shared import LEGACY_RUNTIME_DIR_NAMES, MANAGED_CLOUDSAVE_PREFIXES
    from utils.cloudsave_runtime.legacy_migration import (
        _copy_runtime_root_entries,
        runtime_root_has_user_content,
    )

    assert "user_stickers" in LEGACY_RUNTIME_DIR_NAMES
    assert not any(p.startswith("user_stickers") for p in MANAGED_CLOUDSAVE_PREFIXES)

    src = tmp_path / "src_root"
    dst = tmp_path / "dst_root"
    (src / "user_stickers" / "files").mkdir(parents=True)
    (src / "user_stickers" / "manifest.json").write_text('{"version": 1, "items": {}}', encoding="utf-8")
    (src / "user_stickers" / "files" / "sample.png").write_bytes(b"png")

    assert runtime_root_has_user_content(src) is True
    _copy_runtime_root_entries(src, dst)
    assert (dst / "user_stickers" / "manifest.json").is_file()
    assert (dst / "user_stickers" / "files" / "sample.png").read_bytes() == b"png"


# ── Auto-vision tests ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_describe_sticker_image_parses_json_and_enforces_short_label(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    fake_choice = SimpleNamespace(
        config={"model": "gpt-4o-mini", "api_key": "k", "base_url": "https://api.example/v1"},
        vision_skipped=False,
    )
    captured_kwargs = {}
    sent = []

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def ainvoke(self, messages, **kwargs):
            sent.append(messages)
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
    assert len(sent) == 1
    system, user = sent[0]
    assert system["role"] == "system"
    assert system["content"].startswith("======以下为")
    assert system["content"].splitlines()[-1].startswith("======以上为")
    assert user["content"][0]["text"] == prompts_sticker.STICKER_VISION_USER_PROMPTS["zh"]
    assert user["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert result.label == "超绝震惊大瞪"
    assert len(result.label) < 7
    assert "不敢相信的橘猫" in result.description
    assert "temperature" not in captured_kwargs
    assert captured_kwargs["max_completion_tokens"] > 0
    assert captured_kwargs["timeout"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    '{"label":"好耶","description":"  "}',
    '{"label":null,"description":"小猫在欢呼"}',
    '{"error":"invalid request"}',
])
async def test_incomplete_sticker_caption_is_not_reported_as_success(tmp_path, monkeypatch, content):
    choice = ImageModelChoice(conversation={"model": "vision", "api_key": "k"}, legacy=None)
    monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: choice)
    monkeypatch.setattr(
        "utils.sticker_vision.run_image_call", AsyncMock(return_value=SimpleNamespace(content=content))
    )
    result = await describe_sticker_image(_make_config_manager(tmp_path), _make_png(), filename="123456.png")
    assert result.status == "failed"
    assert result.label and result.description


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


@pytest.mark.asyncio
async def test_sticker_vision_respects_refusal_cache_legacy_route_and_total_timeout(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    chat_cfg = {"model": "text-only-chat", "api_key": "k", "base_url": "https://chat.example/v1"}
    legacy_cfg = {"model": "legacy-vl", "api_key": "k2", "base_url": "https://vl.example/v1", "is_custom": True}
    reset_legacy_vision_for_tests()
    try:
        mark_chat_image_refused(chat_cfg, "test_setup")

        # 1. Non-legacy route with cached refusal -> unavailable/unsupported.
        chat_only_choice = ImageModelChoice(conversation=chat_cfg, legacy=None)
        monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: chat_only_choice)
        assert is_sticker_vision_available(cm) is False
        refused_res = await describe_sticker_image(cm, _make_png(), language="zh-CN", filename="摸鱼.png")
        assert refused_res.status == "unsupported"
        assert refused_res.label == "摸鱼"

        # 2. Separate legacy vision route is NOT masked by chat model refusal cache.
        legacy_choice = ImageModelChoice(conversation=chat_cfg, legacy=legacy_cfg)
        monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: legacy_choice)
        assert is_sticker_vision_available(cm) is True

        # 3. Direct ChatModelImageUnsupported from run_image_call classifies as unsupported (not failed).
        fresh_choice = ImageModelChoice(
            conversation={"model": "fresh-chat", "api_key": "k3", "base_url": "https://fresh.example/v1"},
            legacy=None,
        )
        monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: fresh_choice)

        async def _raise_unsupported(*_args, **_kwargs):
            raise ChatModelImageUnsupported("sticker_describe")

        monkeypatch.setattr("utils.sticker_vision.run_image_call", _raise_unsupported)
        unsupported_res = await describe_sticker_image(cm, _make_png(), language="zh-CN", filename="发呆.png")
        assert unsupported_res.status == "unsupported"

        # 4. Overall asyncio.timeout caps slow/trickling upstream responses and falls back cleanly.
        monkeypatch.setattr("utils.sticker_vision.STICKER_VISION_TIMEOUT_SECONDS", 0.05)

        async def _slow_call(*_args, **_kwargs):
            await until_cut_off()
            return SimpleNamespace(content='{"label": "晚了", "description": "超时了"}')

        monkeypatch.setattr("utils.sticker_vision.run_image_call", _slow_call)
        timeout_res = await describe_sticker_image(cm, _make_png(), language="zh-CN", filename="等等.png")
        assert timeout_res.status == "failed"
        assert timeout_res.label == "等等"
    finally:
        reset_legacy_vision_for_tests()


# ── FastAPI router tests ────────────────────────────────────────────────────


@pytest.fixture
def sticker_client(tmp_path, monkeypatch):
    from main_routers import sticker_router
    from main_routers.system_router import _shared as system_shared

    cm = _make_config_manager(tmp_path)
    monkeypatch.setattr(sticker_router, "get_config_manager", lambda: cm)
    monkeypatch.setattr(system_shared, "AUTOSTART_CSRF_TOKEN", "sticker-test-token")
    monkeypatch.setattr(sticker_router, "is_sticker_vision_available", lambda _cm: True)

    app = FastAPI()
    app.include_router(sticker_router.router)
    origin = "http://127.0.0.1:48911"
    with TestClient(app, base_url=origin, client=("127.0.0.1", 50000), headers={"Origin": origin}) as client:
        yield client


@pytest.mark.parametrize(("form", "content", "status", "label", "description"), [
    ({"label": "好耶", "description": "小猫在欢呼"}, '{}', "manual", "好耶", "小猫在欢呼"),
    ({}, '{}', "failed", "cat", "cat"),
    ({"label": "好耶"}, '{"description":"小猫在欢呼"}', "ok", "好耶", "小猫在欢呼"),
    ({"description": "小猫在欢呼"}, '{"label":"好耶","description":""}', "ok", "好耶", "小猫在欢呼"),
    ({"label": "好耶"}, '{"label":"其他"}', "failed", "好耶", "其他"),
    ({"description": "小猫在欢呼"}, '{"description":"其他"}', "failed", "cat", "小猫在欢呼"),
])
def test_sticker_upload_only_requires_missing_fields_from_vision(
    sticker_client, monkeypatch, form, content, status, label, description,
):
    choice = ImageModelChoice(conversation={"model": "vision", "api_key": "k"}, legacy=None)
    monkeypatch.setattr("utils.sticker_vision.resolve_image_model", lambda _cm: choice)
    image_call = AsyncMock(return_value=SimpleNamespace(content=content))
    monkeypatch.setattr("utils.sticker_vision.run_image_call", image_call)
    response = sticker_client.post(
        "/api/stickers",
        headers={"X-CSRF-Token": "sticker-test-token"},
        files={"file": ("cat.png", _make_png(), "image/png")},
        data=form,
    )
    assert response.status_code == 201
    if status == "manual":
        image_call.assert_not_called()
    else:
        image_call.assert_awaited_once()
    body = response.json()
    assert body["visionStatus"] == body["item"]["visionStatus"] == status
    assert body["item"]["label"] == label
    assert body["item"]["description"] == description
    catalog = sticker_client.get("/api/stickers").json()
    assert catalog["degraded"] is False
    saved = next(item for item in catalog["items"] if item["id"] == body["item"]["id"])
    assert (saved["visionStatus"], saved["label"], saved["description"]) == (status, label, description)


def test_sticker_router_end_to_end(sticker_client, monkeypatch):
    from main_routers import sticker_router

    client = sticker_client
    fake_vision = AsyncMock(
        return_value=SimpleNamespace(
            label="递鱼干",
            description="一只双手奉上小鱼干、眼神期待的小猫",
            status="ok",
        )
    )
    monkeypatch.setattr(sticker_router, "describe_sticker_image", fake_vision)

    # GET /api/stickers
    r_list = client.get("/api/stickers?language=zh-CN")
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["ok"] is True
    assert body["visionAvailable"] is True
    assert len(body["items"]) == 5

    # Same-origin uploads still need the token, before vision or storage runs.
    upload = {"file": ("fish.png", _make_png(), "image/png")}
    rejected = client.post("/api/stickers", files=upload)
    assert rejected.status_code == 403
    assert rejected.json()["error_code"] == "csrf_validation_failed"
    fake_vision.assert_not_awaited()

    # POST /api/stickers triggers auto vision & saves <7 char label + full description
    client.headers["X-CSRF-Token"] = "sticker-test-token"
    r_create = client.post(
        "/api/stickers",
        files=upload,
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


@pytest.mark.asyncio
async def test_sticker_multipart_middleware_enforces_limit_preflight_and_multichunk():
    from utils.asgi_body_limit import InboundBodySizeLimitMiddleware

    handler_called = {"count": 0}
    preflight_allowed = {"allow": False}

    def _preflight(scope):
        if not preflight_allowed["allow"]:
            return JSONResponse(status_code=403, content={"detail": "forbidden"})
        cts = [v.strip().lower() for k, v in (scope.get("headers") or ()) if k.lower() == b"content-type"]
        if len(cts) != 1 or not cts[0].startswith(b"multipart/form-data"):
            return JSONResponse(status_code=415, content={"detail": "expected multipart/form-data"})
        return None

    app = FastAPI()

    @app.post("/api/stickers")
    async def _dummy_upload(file: UploadFile = File(...)):
        await file.read()
        await file.close()
        handler_called["count"] += 1
        return {"ok": True}

    app.add_middleware(
        InboundBodySizeLimitMiddleware,
        max_multipart_body_bytes=USER_STICKER_MAX_MULTIPART_BODY_BYTES,
        multipart_path_prefix="/api/stickers",
        multipart_methods=("POST",),
        multipart_preflight=_preflight,
    )
    # Direct ASGI harness returning (status, receive_call_count) so preflight and
    # multi-chunk cumulative limits are verified without TestClient collapsing chunks.
    async def _invoke_asgi(
        chunks: list[bytes],
        *,
        content_type: bytes = b"multipart/form-data; boundary=b",
    ) -> tuple[int, int]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/stickers",
            "raw_path": b"/api/stickers",
            "query_string": b"",
            "headers": [(b"content-type", content_type)],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 48911),
        }
        idx = {"i": 0, "calls": 0}

        async def _receive():
            idx["calls"] += 1
            i = idx["i"]
            idx["i"] += 1
            if i < len(chunks):
                return {
                    "type": "http.request",
                    "body": chunks[i],
                    "more_body": i + 1 < len(chunks),
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        status_holder = {"status": 0}

        async def _send(message):
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message["status"])

        await app(scope, _receive, _send)
        return status_holder["status"], idx["calls"]

    # 1. Preflight rejects unauthorized upload with 403 BEFORE reading any ASGI body chunk.
    st_unauth, recv_unauth = await _invoke_asgi([b"never-read"])
    assert st_unauth == 403
    assert recv_unauth == 0
    assert handler_called["count"] == 0

    # 2. Non-multipart POST is rejected with 415 BEFORE reading any ASGI body chunk.
    preflight_allowed["allow"] = True
    st_wrong_ct, recv_wrong_ct = await _invoke_asgi(
        [b"field=value" * 1000],
        content_type=b"application/x-www-form-urlencoded",
    )
    assert st_wrong_ct == 415
    assert recv_wrong_ct == 0
    assert handler_called["count"] == 0

    # 3. Valid small multipart upload succeeds and executes the handler once.
    client = TestClient(app)
    r_ok = client.post(
        "/api/stickers",
        files={"file": ("ok.png", _make_png(), "image/png")},
    )
    assert r_ok.status_code == 200
    assert handler_called["count"] == 1

    # 4a. 5 chunks of 1 MiB each (each < 4.25 MiB cap, cumulative 5 MiB > cap) -> 413, handler NOT called.
    over_chunks = [
        b'--b\r\nContent-Disposition: form-data; name="file"; filename="big.png"\r\nContent-Type: image/png\r\n\r\n'
        + (b"x" * (1024 * 1024)),
        b"x" * (1024 * 1024),
        b"x" * (1024 * 1024),
        b"x" * (1024 * 1024),
        (b"x" * (1024 * 1024)) + b"\r\n--b--\r\n",
    ]
    st_over, recv_over = await _invoke_asgi(over_chunks)
    assert st_over == 413
    assert recv_over == len(over_chunks)
    assert handler_called["count"] == 1

    # 4b. Multi-chunk valid upload under cap -> 200, handler runs once more.
    png_bytes = _make_png()
    mid = len(png_bytes) // 2
    ok_chunks = [
        b'--b\r\nContent-Disposition: form-data; name="file"; filename="small.png"\r\nContent-Type: image/png\r\n\r\n'
        + png_bytes[:mid],
        png_bytes[mid:] + b"\r\n--b--\r\n",
    ]
    st_ok, recv_ok = await _invoke_asgi(ok_chunks)
    assert st_ok == 200
    assert recv_ok >= 2
    assert handler_called["count"] == 2
