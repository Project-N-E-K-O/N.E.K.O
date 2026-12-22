# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Model import and delete failures must reach the model manager in the UI language.

The endpoints keep their original ``error`` text and add ``error_code`` plus
``error_params``; the page looks the code up in ``modelManager.fileError``.
"""

import ast
import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from main_routers import live2d_router, mmd_router, pngtuber_router, vrm_router
from main_routers.model_file_errors import MODEL_FILE_ERROR_PREFIX, ModelFileError
from main_routers.pngtuber_importers import PNGTuberImportError, import_pngtuber_package

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOCALES = sorted((ROOT / "static" / "locales").glob("*.json"))
SOURCES = [
    ROOT / "main_routers" / name
    for name in (
        "live2d_router.py", "mmd_router.py", "vrm_router.py", "pngtuber_router.py", "pngtuber_importers/__init__.py",
    )
]
BUILDERS = {"model_file_error", "model_file_error_body", "ModelFileError", "PNGTuberImportError"}
NOT_TEXT_PARAMS = {"status_code", "source_format", "warnings"}


def _used_codes():
    used = {}
    for source in SOURCES:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in BUILDERS:
                code = node.args[0]
                assert isinstance(code, ast.Constant), f"{source.name}:{node.lineno} needs a literal code"
                params = {item.arg for item in node.keywords} - NOT_TEXT_PARAMS
                used.setdefault(code.value, []).append((f"{source.name}:{node.lineno}", params))
    return used


@pytest.mark.parametrize("locale", LOCALES, ids=lambda path: path.stem)
def test_every_code_has_a_text_whose_placeholders_are_all_sent(locale):
    used = _used_codes()
    texts = json.loads(locale.read_text(encoding="utf-8"))["modelManager"]["fileError"]
    assert set(texts) == set(used)
    for code, calls in used.items():
        placeholders = set(re.findall(r"\{\{(\w+)\}\}", texts[code]))
        for where, params in calls:
            assert placeholders <= params, f"{where} does not send {placeholders - params}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    dirs = {name: tmp_path / name for name in ("mmd", "vrm", "pngtuber", "live2d")}
    for folder in dirs.values():
        folder.mkdir()
    (dirs["mmd"] / "animation").mkdir()
    (dirs["vrm"] / "animation").mkdir()
    config = SimpleNamespace(
        project_root=tmp_path / "project",
        mmd_dir=dirs["mmd"], mmd_animation_dir=dirs["mmd"] / "animation", ensure_mmd_directory=lambda: True,
        vrm_dir=dirs["vrm"], vrm_animation_dir=dirs["vrm"] / "animation", ensure_vrm_directory=lambda: True,
        pngtuber_dir=dirs["pngtuber"], ensure_pngtuber_directory=lambda: True,
        live2d_dir=dirs["live2d"], ensure_live2d_directory=lambda: True,
    )
    app = FastAPI()
    for module in (mmd_router, vrm_router, pngtuber_router, live2d_router):
        monkeypatch.setattr(module, "get_config_manager", lambda: config)
        monkeypatch.setattr(module, "_validate_local_mutation_request", lambda *_a, **_k: None, raising=False)
        app.include_router(module.router)
        if hasattr(module, "upload_router"):
            app.include_router(module.upload_router)
    with TestClient(app) as test_client:
        yield test_client


def _zip(**entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name.replace("__", "."), data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "url,name,data,code,params,original",
    [
        ("/api/model/mmd/upload", "a.txt", b"x", "wrong_format", {"formats": ".pmd, .pmx"}, "文件必须是"),
        ("/api/model/mmd/upload_zip", "a.txt", b"x", "wrong_format", {"formats": ".zip"}, "请上传 .zip 文件"),
        ("/api/model/mmd/upload_zip", "a.zip", b"broken", "invalid_zip", None, "ZIP"),
        ("/api/model/mmd/upload_zip", "a.zip", _zip(readme__txt="x"), "no_model_in_zip", None, "ZIP 中未找到"),
        ("/api/model/vrm/upload", "a.txt", b"x", "wrong_format", {"formats": ".vrm"}, "文件必须是.vrm格式"),
        ("/api/model/vrm/upload", "a?.vrm", b"x", "invalid_name", {"name": "a?"}, "无效的模型名称"),
    ],
)
def test_single_file_uploads_send_code_and_keep_the_original_text(client, url, name, data, code, params, original):
    response = client.post(url, files={"file": (name, data)})
    body = response.json()
    assert response.status_code == 400, body
    assert body["success"] is False and original in body["error"]
    assert body["error_code"] == MODEL_FILE_ERROR_PREFIX + code
    assert body.get("error_params") == params


def test_folder_uploads_send_codes(client):
    live2d = client.post("/api/live2d/upload_model", files=[("files", ("cat/readme.txt", b"x"))])
    assert live2d.status_code == 400
    assert live2d.json()["error_code"] == "model_file_config_missing"
    assert live2d.json()["error_params"] == {"formats": ".model3.json"}

    images = client.post("/api/model/pngtuber/upload_model", files=[("files", ("cat/idle.png", b"x"))])
    body = images.json()
    assert images.status_code == 400
    assert body["error_code"] == "model_file_pngtuber_images_only"
    assert body["error"].startswith("检测到图片") and "source_format" in body

    outside = client.post("/api/model/pngtuber/upload_model", files=[("files", ("cat/../idle.png", b"x"))])
    assert outside.status_code == 400
    assert outside.json()["error_code"] == "model_file_invalid_upload_path"
    assert outside.json()["error_params"] == {"file": "cat/../idle.png"}

    package = json.dumps({"model_type": "pngtuber", "pngtuber": {"idle_image": "gone.png"}}).encode()
    missing = client.post("/api/model/pngtuber/upload_model", files=[("files", ("cat/model.json", package))])
    assert missing.status_code == 400
    assert missing.json()["error_code"] == "model_file_pngtuber_image_missing"
    assert missing.json()["error_params"] == {"field": "idle_image", "file": "gone.png"}


def test_deleting_an_absent_or_builtin_model_sends_codes(client):
    absent = client.request("DELETE", "/api/model/mmd/model", json={"url": "/user_mmd/gone.pmx"})
    assert (absent.status_code, absent.json()["error_code"]) == (404, "model_file_model_missing")
    builtin = client.request("DELETE", "/api/model/mmd/model", json={"url": "/static/mmd/a.pmx"})
    assert (builtin.status_code, builtin.json()["error_code"]) == (400, "model_file_builtin_protected")
    vrm = client.request("DELETE", "/api/model/vrm/model", json={"url": "/user_vrm/gone.vrm"})
    assert (vrm.status_code, vrm.json()["error_code"]) == (404, "model_file_model_missing")


def test_deleting_a_folder_that_gained_a_model_points_at_the_model(client, tmp_path):
    folder = tmp_path / "mmd" / "cat"
    folder.mkdir()
    (folder / "cat.pmx").write_bytes(b"x")
    response = client.request("DELETE", "/api/model/mmd/model", json={"url": "/user_mmd/cat"})
    assert (response.status_code, response.json()["error_code"]) == (400, "model_file_folder_has_model")
    assert (folder / "cat.pmx").exists()


def test_importer_error_names_the_files_it_found(tmp_path):
    for name in ("a.save", "b.save"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    with pytest.raises(PNGTuberImportError) as caught:
        import_pngtuber_package(tmp_path, "cat")
    assert isinstance(caught.value, ModelFileError)
    body = caught.value.body()
    assert body["error_code"] == "model_file_pngtuber_multiple_saves"
    assert body["error_params"]["expected"] == "cat.save"
    assert "a.save" in body["error_params"]["files"] and "b.save" in body["error_params"]["files"]
