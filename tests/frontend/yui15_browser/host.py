"""Single-use loopback fixture for the stock Yui tutorial. No user config or Core."""

from __future__ import annotations

import argparse
import asyncio
from datetime import date, timedelta
import os
from pathlib import Path
import socket
import sys
import threading
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

ROOT = Path(__file__).resolve().parents[3]
MODEL = "/static/yui-lolita/yui-lolita.model3.json"
NAME = "林悠怡"
# model_manager.html formats each slider value even in a Live2D-only session.
# Mirror config/character_defaults.py without importing the user's config package.
VRM_DEFAULTS = {
    "ambient": 0.83, "main": 1.91, "fill": 0.0, "rim": 0.0, "top": 0.0, "bottom": 0.0,
    "exposure": 1.1, "toneMapping": 7, "outlineWidthScale": 1.0,
}
PAGES = {
    "index", "chat", "drawing_guess_demo", "settings_window", "memory_browser", "model_manager",
    "character_card_manager", "avatar_tool_editor", "voice_identity", "card_maker",
}
LANGUAGES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es")


def fixture(origin: str, locale: str, manual: bool) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=ROOT)
    app.mount("/static", StaticFiles(directory=ROOT / "static"))
    uid, csrf = uuid4().hex, uuid4().hex
    store = {
        "storeVersion": 1, "revision": 1, "initialized": True,
        "state": {
            "version": 3, "autoStopped": manual, "firstSeenDate": date.today().isoformat(),
            "completedRounds": [], "skippedRounds": [], "legacyMigrationCompleted": True,
        },
    }
    # Optional calendar tests seed only yesterday's history. Today's choice
    # is made by the stock home page, using the actual local calendar.
    if not manual and (seed := os.environ.get("YUI15_NATURAL_DAY")):
        day = int(seed)
        if not 1 <= day <= 15:
            raise ValueError("YUI15_NATURAL_DAY must be 1..15")
        today = date.today()
        if day > 1:
            store["state"].update(
                firstSeenDate=(today - timedelta(days=day - 1)).isoformat(),
                completedRounds=list(range(1, day)),
                lastAutoShownRound=day - 1,
                lastAutoShownDate=(today - timedelta(days=1)).isoformat(),
            )
    ready = {"ok": True, "status": "ready", "ready": True, "lifecycle_state": "ready"}
    character = {"_reserved": {"character_uid": uid, "avatar": {"model_type": "live2d"}}}
    responses = {
        "system/status": ready, "storage/location/bootstrap": ready, "storage/location/status": ready,
        "config/page_config": {
            "success": True, "lanlan_name": NAME, "character_uid": uid, "switch_revision": 1,
            "master_name": "访客", "master_display_name": "访客", "autostart_csrf_token": csrf,
            "model_type": "live2d", "model_path": MODEL,
        },
        "config/preferences": [],
        "config/steam_language": {"success": True, "uiLanguage": locale},
        "config/conversation-settings": {
            "success": True, "settings": {"proactiveChatEnabled": False, "mergeMessagesEnabled": True},
        },
        "characters": {"当前猫娘": NAME, "猫娘": {NAME: character}},
        "characters/current_catgirl": {"current_catgirl": NAME, "switch_revision": 1},
        "characters/current_live2d_model": {"success": True, "model_info": {"path": MODEL}},
        f"characters/character/{NAME}/language-preference": {"success": True, "language": locale},
        "click-guide/state": {"choice": None, "pending": False, "revision": 0},
        "agent/builtin/activity": {"activity": []}, "avatar-tools": {"tools": []},
        "audio-message/status": {"available": False},
    }

    # Day 5 uses only the bundled model. Keep the catalogue local and let
    # the real model manager fetch, decode and animate the assets itself.
    if os.environ.get("YUI15_NATURAL_DAY") == "5":
        folder = ROOT / "static" / "yui-lolita"
        # As in the production roster, the stored path is relative to the
        # Live2D root, while the catalogue contains browser-loadable URLs.
        binding = MODEL.removeprefix("/static/")
        character.update(model_type="live2d", live2d=folder.name)
        character["_reserved"]["avatar"].update(
            asset_source="local", asset_source_id="", live2d={"model_path": binding},
        )
        model = {"name": folder.name, "display_name": folder.name, "path": MODEL, "source": "static"}
        responses["live2d/models"] = [model]
        responses["live2d/model_files/yui-lolita"] = {
            "success": True,
            "expression_files": sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.exp3.json")),
            "motion_files": sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.motion3.json")),
        }
        # The manager checks the resolver against the roster before loading.
        responses["characters/current_live2d_model"] = {
            "success": True, "catgirl_name": NAME, "character_uid": uid,
            "model_type": "live2d", "model_name": folder.name, "model_info": model,
        }
        # No uploaded portrait. The real wardrobe falls back to its bundled art.
        responses[f"characters/catgirl/{NAME}/card-face"] = JSONResponse(
            {"success": False, "error": "卡面不存在"}, status_code=404,
        )

    # Opt in only for the photo/profile browser tests. No application config,
    # uploaded assets, user credentials or real memory records are available.
    if os.environ.get("YUI15_PHOTO_QA") == "1":
        nickname = {
            "zh-CN": "昵称", "zh-TW": "暱稱", "en": "Nickname", "ja": "ニックネーム",
            "ko": "닉네임", "es": "Apodo", "pt": "Apelido", "ru": "Прозвище",
        }[locale]
        responses["characters"]["主人"] = {"档案名": "QA", nickname: "Paper Cat"}
        responses["characters/master/avatar"] = {
            "success": True, "choice": "cartoon-girl", "revision": "0", "custom_url": "",
            "url": "/static/assets/user-avatars/cartoon-girl.webp",
            "presets": [
                {"id": "cartoon-" + item, "url": f"/static/assets/user-avatars/cartoon-{item}.webp"}
                for item in ("girl", "boy")
            ],
        }

    @app.middleware("http")
    async def only_this_host(request: Request, next_handler):
        if "http://" + request.headers.get("host", "") != origin or request.headers.get("origin", origin) != origin:
            return Response(status_code=403)
        return await next_handler(request)

    @app.get("/")
    @app.get("/{page}")
    async def document(request: Request, page: str = "index"):
        if page not in PAGES:
            return Response(status_code=404)
        template = "drawing_guess" if page == "drawing_guess_demo" else page
        return templates.TemplateResponse(request, f"templates/{template}.html", {
            "vrm_defaults": VRM_DEFAULTS, "static_asset_version": "offline", "react_chat_asset_version": "offline",
            "tutorial_encounter": (ROOT / "static/tutorial/encounter/stage.html").is_file(),
        }, headers={"Content-Security-Policy": (
            "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self' data: blob: " + origin.replace("http:", "ws:")
        ), "Permissions-Policy": "microphone=(), camera=(), display-capture=(), geolocation=()"})

    @app.get("/api/seven-day-tutorial/state")
    async def progress():
        return {"ok": True, **store}

    @app.put("/api/seven-day-tutorial/state")
    async def advance(request: Request):
        if request.headers.get("x-csrf-token") != csrf:
            return Response(status_code=403)
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("state"), dict):
            return Response(status_code=400)
        if payload.get("expectedRevision") != store["revision"]:
            return JSONResponse({"ok": False, "error_code": "seven_day_tutorial_revision_conflict", **store}, 409)
        store.update(revision=store["revision"] + 1, state=payload["state"])
        return await progress()

    @app.post("/api/click-guide/state")
    async def select_guide(request: Request):
        if request.headers.get("x-csrf-token") != csrf:
            return Response(status_code=403)
        choice = responses["click-guide/state"]
        payload = await request.json()
        if payload.get("expectedRevision") != choice["revision"]:
            return JSONResponse({"ok": False, "state": choice}, 409)
        if payload.get("action") != "choose" or payload.get("choice") != "seven-day":
            return Response(status_code=400)
        choice.update(choice="seven-day", pending=False, revision=choice["revision"] + 1)
        return {"ok": True, "state": choice}

    # Acknowledge desktop wake-ups but never forward them to a real application.
    @app.post("/api/steam/workshop/sync-characters")
    async def workshop_offline():
        return {"success": False, "status": "offline", "message": "offline"}

    @app.post("/api/card-drop/active-character")
    @app.post("/api/steam/update-playtime")
    @app.post("/api/chat-sync/wake")
    @app.post("/api/autostart-prompt/heartbeat")
    async def heartbeat():
        return {"ok": True, "should_prompt": False}

    @app.post("/api/config/preferences")
    async def remember_layout(request: Request):
        layout = await request.json()
        if (not isinstance(layout, dict) or layout.get("model_path") != MODEL
                or not all(isinstance(layout.get(field), dict) for field in ("position", "scale"))):
            return JSONResponse({"success": False}, 400)
        responses["config/preferences"] = [layout]
        return {"success": True}

    @app.post("/api/config/conversation-settings")
    async def initial_settings():
        return responses["config/conversation-settings"]

    # The finale's original hand-off UI uses this one-shot, in-memory peer.
    # No live conversation, profile, provider or memory store is involved.
    ticket = None

    @app.post("/api/icebreaker/tutorial-theater/{action}")
    async def theater(action: str, request: Request):
        nonlocal ticket
        if request.headers.get("x-csrf-token") != csrf:
            return Response(status_code=403)
        body = await request.json()
        if body.get("lanlan_name") != NAME or body.get("character_uid") not in (None, uid):
            return Response(status_code=400)
        base = {"ok": True, "lanlan_name": NAME, "character_uid": uid}
        if action == "begin":
            ticket = uuid4().hex
            return {**base, "ticket": ticket}
        if (action == "finish" and ticket and body.get("ticket") == ticket
                and body.get("completed") is True and body.get("choice") in ("a", "b")):
            ticket = None
            return {**base, "status": "pending"}
        return Response(status_code=400)

    # Only the native day-9 scenario needs this service. Use a process-local
    # production coordinator without importing the application's user config.
    if os.environ.get("YUI15_NATURAL_DAY") == "9":
        from runpy import run_path

        module = run_path(str(ROOT / "main_logic" / "widget_mode_runtime.py"))
        widget = module["WidgetModeCoordinator"]()

        @app.get("/api/widget-mode/state")
        async def widget_state():
            return {"success": True, "state": widget.snapshot()}

        @app.post("/api/widget-mode/enabled")
        async def widget_toggle(request: Request):
            if request.headers.get("origin") != origin:
                return Response(status_code=403)
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
                return Response(status_code=400)
            return {"success": True, "state": await widget.set_enabled(body["enabled"])}

    @app.get("/api/{resource:path}")
    async def read(resource: str):
        if resource not in responses and resource in ("characters/master/avatar", "music/groove/stream"):
            return Response(status_code=204)
        return responses.get(resource, {})

    @app.websocket("/ws/{name}")
    async def local_socket(ws: WebSocket, name: str):
        if ws.headers.get("origin") != origin or name != NAME:
            await ws.close()
            return
        await ws.accept()
        try:
            while True:
                frame = await ws.receive_json()
                if frame.get("action") == "ping":
                    await ws.send_json({"type": "pong"})
                elif frame.get("action") == "start_session" and frame.get("input_type") == "text":
                    await ws.send_json({
                        "type": "session_started", "input_mode": "text", "request_id": frame.get("request_id"),
                    })
        except WebSocketDisconnect:
            pass

    return app


async def run(args):
    for relative in (MODEL[1:], "static/dist/app-shell/neko-pet-shell.iife.js",
                     "static/react/neko-chat/neko-chat-window.iife.js"):
        if not (ROOT / relative).is_file():
            raise FileNotFoundError(relative)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = fixture(origin, args.locale, args.manual)
        server = uvicorn.Server(uvicorn.Config(
            app, access_log=False, log_level="error", proxy_headers=False, timeout_graceful_shutdown=3,
        ))

        def wait_for_parent():
            sys.stdin.buffer.read(1)
            server.should_exit = True

        threading.Thread(target=wait_for_parent, daemon=True).start()
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(.02)
        if server.started:
            print("READY " + origin, flush=True)
        await task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=LANGUAGES, default="zh-CN")
    asyncio.run(run(parser.parse_args()))
