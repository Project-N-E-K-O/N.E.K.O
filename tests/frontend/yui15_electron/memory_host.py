"""Read-only, synthetic memory for the native day 11 source walkthrough."""
import argparse
import asyncio
import importlib.util
from pathlib import Path
import sys

from fastapi import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parent))
from host import BROWSER, desktop_fixture

spec = importlib.util.spec_from_file_location("browser_host", BROWSER / "host.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)
base = browser.fixture


def fixture(origin, locale, manual):
    app = base(origin, locale, manual)
    who = browser.NAME
    example = {"id": "candy", "kind": "persona", "entity": "user", "strength": 4, "text": "你爱吃草莓糖"}
    reads = {"overview": 0, "lineage": 0}
    paths = {
        "/api/memory/recent_files": {"files": ["recent_" + who + ".json"]},
        "/api/memory/recent_file": {"content": "[]", "fingerprint": "practice", "identity_token": "demo"},
        "/api/characters/card-metas": {"metas": {who: {"origin": "self"}}},
        "/api/memory/star_map/" + who: {"success": True, "clusters": [], "points": []},
        "/api/memory/overview/" + who: {
            "success": True, "character_name": who,
            "imprint": {"stats": {"companion_days": 11, "total_messages": 1, "facts_total": 1,
                                  "imprint_persona_count": 1, "confirmed_reflections_count": 0}},
            "memories": {"groups": {"about_you": [example], "relationship": [], "growth": []}},
        },
        "/api/memory/lineage/" + who: {
            "success": True, "target": example,
            "steps": {"conversations": [{"role": "human", "text": "给悠怡买的草莓糖"}],
                      "facts": [], "reflections": []},
        },
        "/qa/memory": reads,
    }

    async def read(request: Request):
        key = request.url.path
        if key == "/api/memory/lineage/" + who:
            if request.query_params.get("entry_id") != "candy" or request.query_params.get("kind") != "persona":
                return JSONResponse({"success": False}, status_code=404)
            reads["lineage"] += 1
        if key == "/api/memory/overview/" + who:
            reads["overview"] += 1
        return JSONResponse(paths[key])

    app.router.routes[:0] = [Route(key, read, methods=["GET"]) for key in paths]
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = fixture
    browser.fixture = desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
