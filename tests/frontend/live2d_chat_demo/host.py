"""Local synthetic peer for the production home page and React chat.

Run from the checkout via uv run --offline ... python -B host.py --script turns.json
--out QA_DIR --model-dir PATH_TO_UNPACKED_YUI. The JSON has locale, name, and
turns [{user, reply, emotion, audio, delay_ms}]. Audio paths are relative to the
JSON. Optional model {x,y,scale} uses the desktop Live2D saved layout. PCM is signed 16-bit little endian, mono, 48 kHz. MP3/WAV use local ffmpeg.
This process does not load the main server, application configuration or models
for inference. The actual chat, socket client, audio, face and motion code run
in the browser. All replies come from the supplied recording script. Pass --core
or set "core": true to exercise server-side Core with that provider stream.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import socket
import subprocess
import time
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

ROOT = Path(__file__).resolve().parents[3]
MODEL = "/static/yui-lolita/yui-lolita.model3.json"
HOST = "127.0.0.1"


def pcm(path: Path) -> bytes:
    fmt = path.suffix.lower().lstrip(".")
    data = path.read_bytes()
    if fmt in ("mp3", "wav"):
        data = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
             "-f", fmt, "-i", "pipe:0", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
            input=data, stdout=subprocess.PIPE, check=True, timeout=30,
        ).stdout
    elif fmt != "pcm":
        raise ValueError("Expected a local .pcm, .mp3 or .wav recording")
    if len(data) < 4 or len(data) % 2:
        raise ValueError("Invalid 16-bit audio")
    return data


def read_script(path: Path):
    script = json.loads(path.read_text(encoding="utf-8-sig"))
    if not script["turns"]:
        raise ValueError("No synthetic turns")
    for index, turn in enumerate(script["turns"], 1):
        if not all(isinstance(turn.get(k), str) and turn[k].strip() for k in ("user", "reply")):
            raise ValueError(f"Missing text for turn {index}")
        turn["pcm"] = pcm(path.parent / turn["audio"]) if turn.get("audio") else b""
    return script


async def replay(ws, turn, record):
    turn_id = record["turn_id"] = uuid4().hex
    request_id = record["request_id"]
    await asyncio.sleep(turn.get("delay_ms", 450) / 1000)
    audio = turn["pcm"]
    await ws.send_json({
        "type": "assistant_response", "isNewMessage": True, "text": turn["reply"],
        "request_id": request_id, "turn_id": turn_id, "ui_enabled": True, "tts_enabled": True,
        "chat_original_source": {"origin": "chat", "recordId": uuid4().hex},
    })
    record["reply_ms"] = round(time.time() * 1000)
    record["sample_count"] = len(audio) // 2
    if audio:
        await ws.send_json({"type": "audio_chunk", "speech_id": turn_id, "turn_id": turn_id})
        await ws.send_bytes(audio)
        await ws.send_json({"type": "audio_done", "speech_id": turn_id})
    await ws.send_json({"type": "system", "data": "turn end", "request_id": request_id})


def make_app(args, origin):
    script = read_script(args.script)
    name, locale = script.get("name", "林悠怡"), script.get("locale", "zh-CN")
    uid, token = uuid4().hex, uuid4().hex
    turns = script["turns"]
    core_chat = None
    if args.core or script.get("core") is True:
        from production import prepare
        core_chat = prepare(args.out)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(ROOT))
    built = args.assets
    for asset in ("dist/app-shell/neko-pet-shell.iife.js", "react/neko-chat/neko-chat-window.iife.js"):
        if not (built / asset).is_file():
            raise FileNotFoundError(f"Build the frontend first: {asset}")
    if not (args.model_dir / Path(MODEL).name).is_file():
        raise FileNotFoundError("Pass the unpacked yui-lolita folder with --model-dir")
    app.mount("/static/yui-lolita", StaticFiles(directory=args.model_dir))
    for path in ("dist/app-shell", "react/neko-chat"):
        app.mount("/static/" + path, StaticFiles(directory=built / path))
    app.mount("/static", StaticFiles(directory=ROOT / "static"))

    report = {"core": core_chat is not None, "sessions": 0, "received": 0, "replies": 0, "turns": [], "errors": []}
    received_ids = set()

    def save():
        (args.out / "host.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    @app.middleware("http")
    async def local_only(request: Request, next_handler):
        if request.headers.get("host") != origin.split("//")[1] or request.headers.get("origin", origin) != origin:
            return Response(status_code=403)
        return await next_handler(request)

    @app.get("/")
    async def index(request: Request):
        # The choices toggle is a browser preference, not a conversation setting.
        # Seed only this disposable profile, then load the unmodified home page.
        if request.cookies.get("demo_profile") != uid:
            setup = HTMLResponse("""<!doctype html><meta charset="utf-8"><script>
                localStorage.setItem('neko.reactChatWindow.galgameMode', 'false');
                location.replace('/');
            </script>""", headers={"Cache-Control": "no-store"})
            setup.set_cookie("demo_profile", uid, httponly=True, samesite="strict")
            return setup
        return templates.TemplateResponse(request, "templates/index.html", {
            "vrm_defaults": {}, "static_asset_version": "local", "react_chat_asset_version": "local",
        }, headers={"Content-Security-Policy": (
            "default-src 'self' blob: data:; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self' blob: data: " + origin.replace("http:", "ws:")
        )})

    @app.get("/__qa/state")
    async def state():
        return report

    @app.post("/__qa/stop")
    async def stop():
        app.state.server.should_exit = True
        return {"ok": True}

    page = {
        "success": True, "lanlan_name": name, "character_uid": uid, "switch_revision": 1,
        "master_name": "访客", "master_display_name": "访客", "autostart_csrf_token": token,
        "model_type": "live2d", "model_path": MODEL,
    }
    character = {"_reserved": {"character_uid": uid, "avatar": {"model_type": "live2d"}}}
    ready = {"ok": True, "status": "ready", "ready": True, "lifecycle_state": "ready"}
    preferences = []
    if layout := script.get("model"):
        preferences.append({
            "model_path": MODEL, "position": {"x": layout["x"], "y": layout["y"]},
            "scale": {"x": layout["scale"], "y": layout["scale"]},
        })
    responses = {
        "config/preferences": preferences,
        f"characters/character/{name}/language-preference": {"success": True, "language": locale},
        "system/status": ready, "storage/location/bootstrap": ready, "storage/location/status": ready,
        "config/page_config": page, "config/steam_language": {"success": True, "uiLanguage": locale},
        "characters": {"当前猫娘": name, "猫娘": {name: character}},
        "characters/current_catgirl": {"current_catgirl": name, "switch_revision": 1},
        "characters/current_live2d_model": {"success": True, "model_info": {"path": MODEL}},
        "seven-day-tutorial/state": {"initialized": True, "revision": 1, "state": {"completedRounds": list(range(1, 8))}},
        "click-guide/state": {"choice": "click", "pending": False, "revision": 1},
        "config/conversation-settings": {
            "success": True, "settings": {"proactiveChatEnabled": False, "mergeMessagesEnabled": True},
        },
        "agent/builtin/activity": {"activity": []}, "avatar-tools": {"tools": []},
        "audio-message/status": {"available": False},
    }

    @app.api_route("/api/{resource:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    async def synthetic_api(resource: str, request: Request):
        if resource == "emotion/analysis" and report["replies"]:
            payload = await request.json()
            for i in reversed(range(report["replies"])):
                if payload.get("text", "").strip() == turns[i]["reply"].strip():
                    report["turns"][i]["emotion_requests"] += 1
                    save()
                    return {"emotion": turns[i].get("emotion", "neutral"), "confidence": 1.0}
            report["errors"].append("unmatched_emotion")
            save()
            return {"emotion": "neutral"}
        if resource.startswith("steam/set-achievement-status/"):
            return {"success": True, "alreadyUnlocked": True}
        if resource in ("characters/master/avatar", "music/groove/stream"):
            return Response(status_code=204)
        # No pass-through to application endpoints or external providers.
        return responses.get(resource, {})

    @app.websocket("/ws/{character_name}")
    async def chat(ws: WebSocket, character_name: str):
        if ws.headers.get("origin") != origin or character_name != name:
            await ws.close()
            return
        await ws.accept()
        started = False
        session = None
        try:
            while True:
                frame = await ws.receive_json()
                action, request_id = frame.get("action"), frame.get("request_id")
                if action == "start_session" and frame.get("input_type") == "text":
                    if core_chat and session is None:
                        session = core_chat(ws, name, locale, uid)
                        await session.start()
                    started = True
                    report["sessions"] += 1
                    await ws.send_json({"type": "session_started", "input_mode": "text", "request_id": request_id})
                elif action == "end_session":
                    started = False
                    if session:
                        await session.close()
                        session = None
                elif action == "ping":
                    await ws.send_json({"type": "pong"})
                elif action in ("voice_play_start", "voice_play_end"):
                    for turn_record in reversed(report["turns"]):
                        if frame.get("turnId") == turn_record.get("turn_id"):
                            turn_record[action + "_ms"] = round(time.time() * 1000)
                            save()
                            break
                elif action == "stream_data":
                    i = report["received"]
                    if not (started and frame.get("input_type") == "text" and frame.get("source") == "react-chat-window"
                            and request_id and request_id not in received_ids
                            and i < len(turns) and frame.get("data") == turns[i]["user"]):
                        report["errors"].append("unexpected_input")
                        save()
                        await ws.close(code=1008)
                        return
                    turn = turns[i]
                    received_ids.add(request_id)
                    report["received"] += 1
                    record = {"request_id": request_id, "source": frame["source"],
                              "received_ms": round(time.time() * 1000), "emotion_requests": 0}
                    report["turns"].append(record)
                    save()
                    if session:
                        await session.handle(frame, turn, record)
                    else:
                        await replay(ws, turn, record)
                    report["replies"] += 1
                    save()
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            report["errors"].append(type(exc).__name__)
            save()
            raise
        finally:
            if session:
                await session.close()

    return app


async def run(args):
    args.out.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind((HOST, args.port))
        origin = f"http://{HOST}:{sock.getsockname()[1]}"
        app = make_app(args, origin)
        server = app.state.server = uvicorn.Server(uvicorn.Config(
            app, access_log=False, log_level="error", proxy_headers=False,
        ))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(.02)
        if server.started:
            print("READY " + json.dumps({"origin": origin}), flush=True)
        await task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, default=ROOT / "static/yui-lolita")
    parser.add_argument("--assets", type=Path, default=ROOT / "static", help="static root with the two built bundles")
    parser.add_argument("--core", action="store_true", help="Use production Core with a scripted provider")
    parser.add_argument("--port", type=int, default=0)
    asyncio.run(run(parser.parse_args()))
