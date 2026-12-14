"""Model lists must survive file names that are not valid UTF-8 (#3230).

On Linux a folder extracted from a GBK / Shift-JIS archive keeps its raw bytes,
and Python hands it back with lone surrogates. One such entry used to raise
during URL quoting or JSON rendering and empty the whole list. All names here
are synthetic and live under ``tmp_path``.
"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from main_routers import live2d_router, mmd_router, vrm_router
from utils.url_utils import drop_non_utf8_entries, is_utf8_text


pytestmark = pytest.mark.unit

# "你好世界" in GBK: valid bytes on disk, invalid as UTF-8.
BAD_NAME_BYTES = "你好世界".encode("gbk")
BAD_NAME = BAD_NAME_BYTES.decode("utf-8", "surrogateescape")


def _make_bad_path(directory, suffix: bytes = b"", *, is_dir: bool = False):
    """Create ``directory/<GBK bytes><suffix>``; skip where the filesystem refuses raw bytes."""
    if sys.platform == "win32":
        pytest.skip("Windows file names are UTF-16; non-UTF-8 byte names cannot occur")
    target = os.path.join(os.fsencode(directory), BAD_NAME_BYTES + suffix)
    try:
        if is_dir:
            os.mkdir(target)
        else:
            with open(target, "wb") as file_obj:
                file_obj.write(b"x")
    except OSError as exc:  # e.g. APFS rejects invalid UTF-8 names
        pytest.skip(f"filesystem rejects non-UTF-8 names: {exc}")
    return os.fsdecode(target)


def test_helpers_detect_surrogate_escaped_names():
    assert is_utf8_text("猫娘 #1%.vrm")
    assert not is_utf8_text(BAD_NAME)
    kept, skipped = drop_non_utf8_entries([
        {"name": "ok", "path": "/user_live2d/ok/ok.model3.json", "size": 1},
        {"name": BAD_NAME, "path": "/user_live2d/x/x.model3.json"},
        {"name": "x", "path": f"/user_live2d/{BAD_NAME}/x.model3.json"},
    ])
    assert [entry["name"] for entry in kept] == ["ok"]
    assert skipped == 2


@pytest.fixture
def live2d_client(tmp_path, monkeypatch):
    live2d_dir = tmp_path / "live2d"
    live2d_dir.mkdir()
    vrm_dir = tmp_path / "vrm"
    vrm_dir.mkdir()
    workshop_root = tmp_path / "workshop"
    workshop_root.mkdir()
    config = SimpleNamespace(
        live2d_dir=live2d_dir,
        readable_live2d_dir=None,
        vrm_dir=vrm_dir,
        ensure_live2d_directory=lambda: True,
        ensure_vrm_directory=lambda: True,
    )
    monkeypatch.setattr(live2d_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(live2d_router, "get_workshop_path", lambda: str(workshop_root))
    app = FastAPI()
    app.include_router(live2d_router.router)
    with TestClient(app) as client:
        yield client, config, workshop_root


def test_live2d_models_keep_valid_entries_next_to_non_utf8_ones(live2d_client, monkeypatch):
    client, _, workshop_root = live2d_client
    monkeypatch.setattr(live2d_router, "find_models", lambda: [
        {"name": "Good #1", "display_name": "Good #1",
         "path": "/user_live2d/Good #1/Good #1.model3.json", "source": "documents"},
        {"name": BAD_NAME, "display_name": BAD_NAME,
         "path": f"/user_live2d/{BAD_NAME}/{BAD_NAME}.model3.json", "source": "documents"},
    ])
    item = workshop_root / "123"
    item.mkdir()
    (item / "Shop.model3.json").write_text("{}", encoding="utf-8")
    _make_bad_path(item, b".model3.json")
    bad_subdir = _make_bad_path(item, is_dir=True)
    with open(os.path.join(os.fsencode(bad_subdir), BAD_NAME_BYTES + b".model3.json"), "wb") as file_obj:
        file_obj.write(b"{}")
    monkeypatch.setattr(live2d_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "123"}],
    }))

    full = client.get("/api/live2d/models")
    assert full.status_code == 200
    assert sorted(model["path"] for model in full.json()) == [
        "/user_live2d/Good%20%231/Good%20%231.model3.json",
        "/workshop/123/Shop.model3.json",
    ]
    simple = client.get("/api/live2d/models", params={"simple": True}).json()
    assert simple["success"] is True
    assert sorted(simple["models"]) == ["Good #1", "Shop"]


def test_live2d_lists_isolate_invalid_workshop_path_before_quoting(live2d_client, monkeypatch):
    client, _, _ = live2d_client

    def discovered():
        return [{"name": name, "path": f"/workshop/123/{folder}/Avatar.model3.json", "source": "workshop"}
                for name, folder in (("space", "A B"), ("percent", "A%20B"), ("invalid", BAD_NAME))]

    monkeypatch.setattr(live2d_router, "find_models", discovered)
    monkeypatch.setattr(live2d_router, "get_subscribed_workshop_items", AsyncMock(return_value={"items": []}))
    warning = Mock()
    monkeypatch.setattr(live2d_router.logger, "warning", warning)
    assert {row["name"]: row["path"] for row in client.get("/api/live2d/models").json()} == {
        "space": "/workshop/123/A%20B/Avatar.model3.json", "percent": "/workshop/123/A%2520B/Avatar.model3.json",
    }
    simple = client.get("/api/live2d/models", params={"simple": True}).json()
    assert simple["success"] and set(simple["models"]) == {"space", "percent"}
    assert [call.args for call in warning.call_args_list].count(("跳过 1 个文件名不是合法 UTF-8 的 Live2D 模型",)) == 2


def test_live2d_user_models_skip_non_utf8_entries(live2d_client):
    client, config, _ = live2d_client
    good = config.live2d_dir / "Good"
    good.mkdir()
    (good / "Good.model3.json").write_text("{}", encoding="utf-8")
    bad = _make_bad_path(config.live2d_dir, is_dir=True)
    with open(os.path.join(os.fsencode(bad), b"a.model3.json"), "wb") as file_obj:
        file_obj.write(b"{}")
    (config.vrm_dir / "Avatar.vrm").write_bytes(b"glTF")
    _make_bad_path(config.vrm_dir, b".vrm")

    response = client.get("/api/live2d/user_models")
    assert response.status_code == 200
    assert sorted(model["name"] for model in response.json()["models"]) == ["Avatar", "Good"]


def test_vrm_models_skip_non_utf8_entries(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    static_vrm = project_root / "static" / "vrm"
    static_vrm.mkdir(parents=True)
    user_dir = tmp_path / "user_vrm"
    user_dir.mkdir()
    item = tmp_path / "workshop" / "123"
    (item / "nested").mkdir(parents=True)
    (user_dir / "猫娘 #1%.vrm").write_bytes(b"glTF")
    (item / "Shop.vrm").write_bytes(b"glTF")
    for directory in (static_vrm, user_dir, item, item / "nested"):
        _make_bad_path(directory, b".vrm")
    bad_subdir = _make_bad_path(item, is_dir=True)
    with open(os.path.join(os.fsencode(bad_subdir), b"a.vrm"), "wb") as file_obj:
        file_obj.write(b"glTF")
    config = SimpleNamespace(project_root=project_root, vrm_dir=user_dir, ensure_vrm_directory=lambda: True)
    monkeypatch.setattr(vrm_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(vrm_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "123"}],
    }))
    app = FastAPI()
    app.include_router(vrm_router.router)
    with TestClient(app) as client:
        response = client.get("/api/model/vrm/models")
    assert response.status_code == 200
    assert sorted(model["url"] for model in response.json()["models"]) == [
        "/user_vrm/%E7%8C%AB%E5%A8%98%20%231%25.vrm",
        "/workshop/123/Shop.vrm",
    ]


def test_mmd_models_skip_non_utf8_entries(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    static_mmd = project_root / "static" / "mmd"
    static_mmd.mkdir(parents=True)
    mmd_dir = tmp_path / "mmd"
    (mmd_dir / "Good").mkdir(parents=True)
    (mmd_dir / "Good" / "Good.pmx").write_bytes(b"pmx")
    item = tmp_path / "workshop" / "123"
    item.mkdir(parents=True)
    (item / "Shop.pmx").write_bytes(b"pmx")
    for directory in (static_mmd, mmd_dir / "Good", item):
        _make_bad_path(directory, b".pmx")
    _make_bad_path(mmd_dir, is_dir=True)  # would be listed as a broken top-level folder
    config = SimpleNamespace(project_root=project_root, mmd_dir=mmd_dir, mmd_animation_dir=mmd_dir / "animation")
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "123"}],
    }))
    app = FastAPI()
    app.include_router(mmd_router.router)
    with TestClient(app) as client:
        response = client.get("/api/model/mmd/models")
    assert response.status_code == 200
    assert sorted(model["url"] for model in response.json()["models"]) == [
        "/user_mmd/Good/Good.pmx",
        "/workshop/123/Shop.pmx",
    ]


@pytest.mark.parametrize("layout", ["file", "subdir", "top_dir"])
def test_mmd_folder_with_only_a_skipped_model_is_not_listed_as_broken(tmp_path, monkeypatch, layout):
    """A skipped model must not turn its folder into deletable 'import residue'."""
    mmd_dir = tmp_path / "mmd"
    good = mmd_dir / "Good"
    good.mkdir(parents=True)
    if layout == "file":
        _make_bad_path(good, b".pmx")
    elif layout == "subdir":
        bad_subdir = _make_bad_path(good, is_dir=True)
        with open(os.path.join(os.fsencode(bad_subdir), b"m.pmx"), "wb") as file_obj:
            file_obj.write(b"pmx")
    else:
        bad_top = _make_bad_path(mmd_dir, is_dir=True)
        with open(os.path.join(os.fsencode(bad_top), b"m.pmx"), "wb") as file_obj:
            file_obj.write(b"pmx")
        (good / "Good.pmx").write_bytes(b"pmx")
    config = SimpleNamespace(project_root=tmp_path / "project", mmd_dir=mmd_dir,
                             mmd_animation_dir=mmd_dir / "animation")
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items",
                        AsyncMock(return_value={"success": True, "items": []}))
    app = FastAPI()
    app.include_router(mmd_router.router)
    with TestClient(app) as client:
        models = client.get("/api/model/mmd/models").json()["models"]
    assert not [model for model in models if model.get("broken")]
    expected = ["/user_mmd/Good/Good.pmx"] if layout == "top_dir" else []
    assert [model["url"] for model in models] == expected


@pytest.mark.parametrize("link", ["dangling", "loop"])
def test_mmd_models_skip_broken_model_links(tmp_path, monkeypatch, link):
    """One dangling or looping .pmx link must not empty the whole MMD list."""
    project_root = tmp_path / "project"
    static_mmd = project_root / "static" / "mmd"
    static_mmd.mkdir(parents=True)
    mmd_dir = tmp_path / "mmd"
    (mmd_dir / "Good").mkdir(parents=True)
    (mmd_dir / "Good" / "Good.pmx").write_bytes(b"pmx")
    item = tmp_path / "workshop" / "123"
    item.mkdir(parents=True)
    (item / "Shop.pmx").write_bytes(b"pmx")
    try:
        for directory in (static_mmd, mmd_dir / "Good", item):
            target = "missing.pmx" if link == "dangling" else "Bad.pmx"
            (directory / "Bad.pmx").symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    config = SimpleNamespace(project_root=project_root, mmd_dir=mmd_dir, mmd_animation_dir=mmd_dir / "animation")
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(mmd_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [{"installedFolder": str(item), "publishedFileId": "123"}],
    }))
    app = FastAPI()
    app.include_router(mmd_router.router)
    with TestClient(app) as client:
        response = client.get("/api/model/mmd/models")
    assert response.status_code == 200
    assert sorted(model["url"] for model in response.json()["models"]) == [
        "/user_mmd/Good/Good.pmx",
        "/workshop/123/Shop.pmx",
    ]


@pytest.mark.parametrize("link", ["dangling", "loop"])
def test_vrm_workshop_models_skip_broken_model_links(tmp_path, monkeypatch, link):
    """A broken .vrm link in one Workshop item must not hide that item or later ones."""
    project_root = tmp_path / "project"
    (project_root / "static" / "vrm").mkdir(parents=True)
    user_dir = tmp_path / "user_vrm"
    user_dir.mkdir()
    first = tmp_path / "workshop" / "100"
    (first / "nested").mkdir(parents=True)
    second = tmp_path / "workshop" / "200"
    second.mkdir()
    (first / "First.vrm").write_bytes(b"glTF")
    (first / "nested" / "Nested.vrm").write_bytes(b"glTF")
    (second / "Second.vrm").write_bytes(b"glTF")
    try:
        for directory in (first, first / "nested"):
            target = "missing.vrm" if link == "dangling" else "Bad.vrm"
            (directory / "Bad.vrm").symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    config = SimpleNamespace(project_root=project_root, vrm_dir=user_dir, ensure_vrm_directory=lambda: True)
    monkeypatch.setattr(vrm_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(vrm_router, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True, "items": [
            {"installedFolder": str(first), "publishedFileId": "100"},
            {"installedFolder": str(second), "publishedFileId": "200"},
        ],
    }))
    app = FastAPI()
    app.include_router(vrm_router.router)
    with TestClient(app) as client:
        response = client.get("/api/model/vrm/models")
    assert response.status_code == 200
    assert sorted(model["url"] for model in response.json()["models"]) == [
        "/workshop/100/First.vrm",
        "/workshop/100/nested/Nested.vrm",
        "/workshop/200/Second.vrm",
    ]
