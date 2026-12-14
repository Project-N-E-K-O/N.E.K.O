"""The existing API must preserve explicit empty lists and filename-based sharing."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from main_routers import mmd_router


@pytest.mark.asyncio
async def test_emotion_mapping_roundtrip_keeps_disabled_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: object())
    monkeypatch.setattr(mmd_router, "_ensure_mmd_directory", lambda _: tmp_path)
    mapping = {emotion: [] for emotion in ["neutral", "happy", "sad", "angry", "surprised", "relaxed", "fear"]}
    mapping["happy"] = ["瞳小"]
    request = AsyncMock()
    request.json.return_value = {"model": "花火3.0", "mapping": mapping}

    response = await mmd_router.update_emotion_mapping(request)
    assert response.status_code == 200
    assert json.loads(mmd_router.get_emotion_mapping("花火3.0").body)["mapping"] == mapping
    assert json.loads((tmp_path / "emotion_config/花火3.0.json").read_text(encoding="utf-8")) == mapping
    assert json.loads(mmd_router.get_emotion_mapping("花火").body)["mapping"] == {}
    assert not (tmp_path / "emotion_config/花火.json").exists()

    # The same stem still addresses the same file, independent of source or character.
    mapping["happy"] = []
    response = await mmd_router.update_emotion_mapping(request)
    assert response.status_code == 200
    assert json.loads(mmd_router.get_emotion_mapping("花火3.0").body)["mapping"] == mapping
    assert len(list((tmp_path / "emotion_config").glob("*.json"))) == 1


@pytest.mark.asyncio
async def test_workshop_mmd_models_encode_literal_percent_and_keep_raw_paths(tmp_path, monkeypatch):
    """Literal %xx Workshop MMD names use escaped URLs; ordinary names keep raw paths."""
    project_root = tmp_path / "project"
    (project_root / "static" / "mmd").mkdir(parents=True)
    user_mmd = tmp_path / "user_mmd"
    user_mmd.mkdir()
    item = tmp_path / "workshop" / "200"
    (item / "测试 model" / "Models").mkdir(parents=True)
    raw_hash = item / "测试 model" / "Models" / "Avatar#1.pmx"
    raw_space = item / "测试 model" / "Models" / "a b.pmx"
    literal_pct = item / "测试 model" / "Models" / "100%20 Avatar..v2.pmx"
    nested_pct_dir = item / "dir%20v1" / "Plain.pmx"
    nested_pct_dir.parent.mkdir(parents=True)
    for target in (raw_hash, raw_space, literal_pct, nested_pct_dir):
        target.write_bytes(target.name.encode("utf-8"))

    outside = tmp_path / "outside.pmx"
    outside.write_bytes(b"outside")
    try:
        (item / "Escape.pmx").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass

    config = SimpleNamespace(
        project_root=project_root,
        mmd_dir=user_mmd,
        mmd_animation_dir=user_mmd / "animation",
        app_docs_dir=tmp_path / "docs",
    )
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "200"}],
    }))

    response = await mmd_router.get_mmd_models()
    assert response.status_code == 200
    models = json.loads(response.body)["models"]
    by_name = {model["name"]: model for model in models}
    assert "Escape" not in by_name
    assert by_name["Avatar#1"]["url"] == "/workshop/200/测试 model/Models/Avatar#1.pmx"
    assert by_name["a b"]["url"] == "/workshop/200/测试 model/Models/a b.pmx"
    assert by_name["100%20 Avatar..v2"]["url"] == (
        "/workshop/200/" + quote("测试 model/Models/100%20 Avatar..v2.pmx", safe="/")
    )
    assert by_name["Plain"]["url"] == "/workshop/200/" + quote("dir%20v1/Plain.pmx", safe="/")


@pytest.mark.asyncio
async def test_workshop_mmd_emotion_mapping_accepts_encoded_urls_and_rejects_traversal(tmp_path, monkeypatch):
    """Encoded Workshop MMD URLs save cleanly; encoded traversal and slashes are refused."""
    project_root = tmp_path / "project"
    (project_root / "static" / "mmd").mkdir(parents=True)
    user_mmd = tmp_path / "user_mmd"
    user_mmd.mkdir()
    item = tmp_path / "workshop" / "200"
    literal_pct = item / "测试 model" / "Models" / "100%20 Avatar..v2.pmx"
    literal_pct.parent.mkdir(parents=True)
    literal_pct.write_bytes(b"pmx-pct")
    pct_dir = item / "测试%20dir" / "Plain.pmx"
    pct_dir.parent.mkdir(parents=True)
    pct_dir.write_bytes(b"pmx-dir")
    outside = tmp_path / "workshop" / "Outside.pmx"
    outside.write_bytes(b"outside")

    config = SimpleNamespace(
        project_root=project_root,
        mmd_dir=user_mmd,
        mmd_animation_dir=user_mmd / "animation",
        app_docs_dir=tmp_path / "docs",
    )
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "200"}],
    }))

    for name, rel in (
        ("100%20 Avatar..v2", "测试 model/Models/100%20 Avatar..v2.pmx"),
        ("Plain", "测试%20dir/Plain.pmx"),
    ):
        req = AsyncMock()
        req.json.return_value = {
            "model": name,
            "model_url": "/workshop/200/" + quote(rel, safe="/"),
            "mapping": {"happy": ["笑い"]},
        }
        resp = await mmd_router.update_emotion_mapping(req)
        assert resp.status_code == 200, (name, resp.body)
        assert json.loads(mmd_router.get_emotion_mapping(name).body)["mapping"] == {"happy": ["笑い"]}

    for bad_url in (
        "/workshop/200/%2e%2e/Outside.pmx",
        "/workshop/200/sub%2f..%2f..%2fOutside.pmx",
        "/workshop/200/%ff/Outside.pmx",
    ):
        req = AsyncMock()
        req.json.return_value = {
            "model": "Outside",
            "model_url": bad_url,
            "mapping": {"happy": ["笑い"]},
        }
        resp = await mmd_router.update_emotion_mapping(req)
        assert resp.status_code == 400, bad_url
        assert not (user_mmd / "emotion_config" / "Outside.json").exists()


@pytest.mark.asyncio
async def test_workshop_mmd_mapping_prefers_canonical_encoded_identity_over_literal_sibling(tmp_path, monkeypatch):
    """Removing dir%20v1/Plain.pmx must return 404 even when dir%2520v1/Plain.pmx exists."""
    project_root = tmp_path / "project"
    (project_root / "static" / "mmd").mkdir(parents=True)
    user_mmd = tmp_path / "user_mmd"
    user_mmd.mkdir()
    item = tmp_path / "workshop" / "200"
    first = item / "dir%20v1" / "Plain.pmx"
    sibling = item / "dir%2520v1" / "Plain.pmx"
    first.parent.mkdir(parents=True)
    sibling.parent.mkdir(parents=True)
    first.write_bytes(b"first")
    sibling.write_bytes(b"sibling")

    config = SimpleNamespace(
        project_root=project_root,
        mmd_dir=user_mmd,
        mmd_animation_dir=user_mmd / "animation",
        app_docs_dir=tmp_path / "docs",
    )
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "200"}],
    }))

    listed = json.loads((await mmd_router.get_mmd_models()).body)["models"]
    urls_by_rel = {model["rel_path"]: model["url"] for model in listed}
    assert urls_by_rel["dir%20v1/Plain.pmx"] == "/workshop/200/dir%2520v1/Plain.pmx"
    assert urls_by_rel["dir%2520v1/Plain.pmx"] == "/workshop/200/dir%252520v1/Plain.pmx"

    first.unlink()

    req = AsyncMock()
    req.json.return_value = {
        "model": "Plain",
        "model_url": urls_by_rel["dir%20v1/Plain.pmx"],
        "mapping": {"happy": ["笑い"]},
    }
    resp = await mmd_router.update_emotion_mapping(req)
    assert resp.status_code == 404
    assert not (user_mmd / "emotion_config" / "Plain.json").exists()

    req_sibling = AsyncMock()
    req_sibling.json.return_value = {
        "model": "Plain",
        "model_url": urls_by_rel["dir%2520v1/Plain.pmx"],
        "mapping": {"happy": ["笑い"]},
    }
    resp_sibling = await mmd_router.update_emotion_mapping(req_sibling)
    assert resp_sibling.status_code == 200
