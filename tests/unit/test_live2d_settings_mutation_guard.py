"""The Live2D settings endpoints only take writes from this app's own pages.

A page of any website can send a POST with a text/plain body to the local
service without asking first, and the endpoints read JSON whatever the content
type says. The instance access layer lets local requests through, so each of
these endpoints has to check the origin and the shared token itself.
"""

import json
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from main_routers import live2d_router
from main_routers.system_router import _shared
from utils.instance_access import InstanceAccessMiddleware

pytestmark = pytest.mark.unit

ORIGIN = "http://127.0.0.1:48911"
TOKEN = "right"
CONFIG = {"FileReferences": {"Motions": {}, "Expressions": [{"Name": "smile", "File": "smile.exp3.json"}]}}
WRITES = {
    "/api/live2d/model_config/M": CONFIG,
    "/api/live2d/model_config_by_id/100": CONFIG,
    "/api/live2d/emotion_mapping/M": {"motions": {}, "expressions": {"happy": ["smile.exp3.json"]}},
    "/api/live2d/save_model_parameters/M": {"parameters": {"ParamAngleX": 9}},
}


@pytest.fixture
def model_dir(tmp_path, monkeypatch):
    path = tmp_path / "M"
    path.mkdir()
    (path / "M.model3.json").write_text(json.dumps({"FileReferences": {"Moc": "M.moc3"}}), encoding="utf-8")
    (path / "smile.exp3.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(live2d_router, "_resolve_safe_model_directory", lambda _name: (str(path), "/user_live2d"))
    monkeypatch.setattr(live2d_router, "find_workshop_item_by_id", lambda _id: (str(path), "/workshop"))
    monkeypatch.setattr(live2d_router, "_is_live2d_search_root", lambda _path: False)
    config = SimpleNamespace(live2d_dir=tmp_path, readable_live2d_dir=None, app_docs_dir=tmp_path / "docs", _workshop_config_lock=threading.RLock())
    monkeypatch.setattr(live2d_router, "get_config_manager", lambda: config)
    monkeypatch.setattr(_shared, "AUTOSTART_CSRF_TOKEN", TOKEN)
    return path


def _files(path):
    return {item.name: item.read_bytes() for item in path.iterdir()}


def _post(url, headers):
    app = FastAPI()
    app.include_router(live2d_router.router)
    app.add_middleware(InstanceAccessMiddleware)
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000))
    return client.post(url, content=json.dumps(WRITES[url]), headers=headers)


@pytest.mark.parametrize("url", WRITES)
@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example", "Content-Type": "text/plain"},                          # what a website can send unasked
        {"Origin": "null", "Content-Type": "text/plain"},                                          # the same from a sandboxed frame
        {"Referer": "https://evil.example/page", "Content-Type": "text/plain"},
        {"Origin": "https://evil.example", "X-CSRF-Token": TOKEN},
        {"Origin": ORIGIN, "Content-Type": "application/json"},
        {"Origin": ORIGIN, "X-CSRF-Token": "wrong"},
    ],
    ids=["website", "sandboxed-frame", "website-referer", "website-with-token", "no-token", "wrong-token"],
)
def test_nothing_is_written_for_anyone_else(model_dir, url, headers):
    before = _files(model_dir)
    response = _post(url, headers)
    assert _files(model_dir) == before
    assert response.status_code == 403
    assert response.json()["success"] is False and response.json()["error_code"] == "csrf_validation_failed"


@pytest.mark.parametrize("url", WRITES)
@pytest.mark.parametrize("where", [{"Origin": ORIGIN}, {"Referer": ORIGIN + "/l2d"}], ids=["browser", "desktop-window"])
def test_the_apps_own_pages_still_save(model_dir, url, where):
    """The desktop windows send no Origin; the page they are on is in the Referer."""
    before = _files(model_dir)
    response = _post(url, {**where, "X-CSRF-Token": TOKEN, "Content-Type": "application/json"})
    assert response.status_code == 200 and response.json()["success"] is True, response.text
    assert _files(model_dir) != before
