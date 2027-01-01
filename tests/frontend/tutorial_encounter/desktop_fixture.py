"""Offline theater inventory for the native day-15 scenario. No show can start."""

import argparse
import asyncio
from pathlib import Path
from runpy import run_path
import sys

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

FRONTEND = Path(__file__).resolve().parents[1]


def install(app):
    counts = {"begin": 0, "finish": 0, "writes": 0, "browses": 0}

    async def stats(request):
        return JSONResponse(counts)

    async def stories(request):
        counts["browses"] += 1
        return JSONResponse({
            "ok": True, "character_id": "demo-actor",
            "stories": [{
                "story_id": "demo-rain", "title": "Synthetic station",
                "display_intro": {"background": "Station", "player_identity": "Actor", "catgirl_identity": "Storyteller"},
            }],
        })

    async def empty(request):
        return JSONResponse({"ok": True, "active": False, "enabled": False, "stories": [], "archives": []})

    app.router.routes[:0] = [
        Route("/qa/encounter", stats),
        Route("/api/theater-numeric/stories", stories),
        Route("/api/theater-numeric/{resource:path}", empty),
    ]

    @app.middleware("http")
    async def count_actions(request: Request, next_handler):
        path = request.url.path
        if request.method == "POST" and path.startswith("/api/icebreaker/tutorial-theater/"):
            action = path.rsplit("/", 1)[-1]
            if action in ("begin", "finish"):
                counts[action] += 1
        if request.method != "GET" and path.startswith("/api/theater"):
            counts["writes"] += 1
        return await next_handler(request)


if __name__ == "__main__":
    sys.path.insert(0, str(FRONTEND / "yui15_browser"))
    import host as browser

    browser.PAGES.add("theater")
    base = browser.fixture

    def fixture(origin, locale, manual):
        app = base(origin, locale, manual)
        install(app)
        return app

    browser.fixture = fixture
    # Reuse the desktop fixture's websocket counters. It shares its filename
    # with the browser host, so keep the two modules in separate namespaces.
    desktop = run_path(str(FRONTEND / "yui15_electron" / "host.py"))
    browser.fixture = desktop["desktop_fixture"](browser)
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    asyncio.run(browser.run(parser.parse_args()))
