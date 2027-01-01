"""Extra full-chat route and outgoing-frame counts for the native fixture only."""

import asyncio
import json
from pathlib import Path
import argparse
import sys

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.routing import Route

BROWSER = Path(__file__).resolve().parents[1] / "yui15_browser"


def desktop_fixture(browser):
    base = browser.fixture
    templates = Jinja2Templates(directory=browser.ROOT)

    def create(origin, locale, manual):
        app = base(origin, locale, manual)
        counts = {"stream_data": 0, "connections": 0}

        async def full(request: Request):
            return templates.TemplateResponse(request, "templates/chat.html", {
                "vrm_defaults": browser.VRM_DEFAULTS, "static_asset_version": "offline",
                "react_chat_asset_version": "offline", "initial_chat_host_kind": "full",
                "initial_chat_surface_mode": "full",
            }, headers={"Permissions-Policy": "microphone=(), camera=(), display-capture=(), geolocation=()"})

        async def traffic(request: Request):
            from fastapi.responses import JSONResponse
            return JSONResponse(counts)

        app.router.routes[:0] = [Route("/chat_full", full), Route("/qa/traffic", traffic)]

        async def measured(scope, receive, send):
            if scope["type"] != "websocket":
                return await app(scope, receive, send)
            counts["connections"] += 1

            async def counted():
                event = await receive()
                if event.get("type") == "websocket.receive" and event.get("text"):
                    if json.loads(event["text"]).get("action") == "stream_data":
                        counts["stream_data"] += 1
                return event

            return await app(scope, counted, send)

        return measured

    return create


if __name__ == "__main__":
    sys.path.insert(0, str(BROWSER))
    import host as browser
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
