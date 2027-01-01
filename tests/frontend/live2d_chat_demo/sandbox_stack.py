"""One disposable local text-chat server for synthetic input. Default is offline preparation only.

Run with uv run --offline --no-project --python <project interpreter> python -I -B <this file>.
Pass --serve only to exercise live free inference. Stop with Ctrl+C or create the printed STOP file.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import signal
import sys
import tempfile
import uuid

REPO = Path(__file__).resolve().parents[3]
BASE = Path(os.environ.get("NEKO_DEMO_DIR") or tempfile.gettempdir()).resolve() / "isolated-stack"
LANGUAGE = "zh-CN"


def isolate(run: Path, live: bool) -> None:
    # Do not inherit provider variables, proxies, personal profile directories or Python startup paths.
    system = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS")
              if k in os.environ}
    os.environ.clear()
    os.environ.update(system)
    win = Path(os.environ["SystemRoot"])
    os.environ["PATH"] = os.pathsep.join(map(str, (Path(sys.executable).parent, win / "System32", win)))
    # The built-in model catalogue resolves static/ from the project root.
    os.chdir(REPO)
    for key, subdir in {
        "HOME": "home", "USERPROFILE": "home", "LOCALAPPDATA": "appdata", "APPDATA": "roaming",
        "TEMP": "tmp", "TMP": "tmp", "TMPDIR": "tmp", "TIKTOKEN_CACHE_DIR": "cache/tiktoken",
        "NEKOBOX_DATA_DIR": "box", "NEKO_STORAGE_SELECTED_ROOT": "root", "NEKO_STORAGE_ANCHOR_ROOT": "root",
        "XDG_CACHE_HOME": "cache", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
    }.items():
        folder = run / subdir
        folder.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(folder)
    tempfile.tempdir = str(run / "tmp")
    os.environ.update(
        NEKO_INSTANCE_ID=uuid.uuid4().hex, NEKO_LANGUAGE=LANGUAGE, NEKO_IS_CHINA_REGION="1",
        NEKO_DO_NOT_TRACK="1", NEKO_CLOUDSAVE_DISABLED="1", NEKO_WAKE_WORD_ENABLED="0",
        NEKO_SOCIAL_BASE_URL="http://127.0.0.1:9", NEKO_PROACTIVE_FEEDBACK_UPLOAD_PAUSED="1",
        NEKO_DISABLE_AGENT_AUTO_RESTORE="1", NEKO_DISABLE_BUILTIN_TOOLS="1",
        NEKO_LOOP_STALL_THRESHOLD_MS="0", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
        PYTHON_DOTENV_DISABLED="1", NO_PROXY="*", HF_HUB_OFFLINE="1", USERNAME="demo",
    )
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(REPO))
    # The app and its shipped files are read-only. Block other profile reads and external writes.
    read_roots = (run, REPO, win, Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve())
    mutations = {"os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.chmod", "os.truncate", "os.utime"}

    def guard(event, args):
        if not live and event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            raise PermissionError("The preparation check has no network access")
        if event == "socket.bind" and isinstance(args[1], tuple) and args[1][0] not in {"127.0.0.1", "::1"}:
            raise PermissionError("Only loopback listeners are allowed")
        if event not in mutations and event != "open":
            return
        write = event in mutations or bool(args[2] & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR))
        for value in args[:2 if event == "os.rename" else 1]:
            if not isinstance(value, (str, bytes)) or os.fsdecode(value).lower() in ("nul", "nul:"):
                continue
            p = Path(os.fsdecode(value)).resolve()
            if p.is_relative_to(run):
                continue
            if write or p.name == ".env" or not any(p.is_relative_to(root) for root in read_roots):
                raise PermissionError("Outside the isolated chat environment")

    sys.addaudithook(guard)


def prepare(run: Path, *, text_only=False):
    from tests.nekobox.stack.provision import build_storage_policy, load_character_template, run_paths

    layout = run_paths(run)
    for folder in (layout.logs, layout.record, layout.root / "config", layout.root / "state"):
        folder.mkdir(parents=True, exist_ok=True)
    # The standard nekobox.provision renames YUI and hard-disables speech. Use only its paths and template.
    characters = load_character_template(LANGUAGE)
    characters["主人"] = {"档案名": "小林", "性别": "未指定", "昵称": "小林"}
    card = characters["猫娘"]["YUI"]
    if characters["当前猫娘"] != "YUI" or card["live2d"] != "yui-lolita" or card["昵称"] != "YUI":
        raise RuntimeError("Unexpected release character")
    settings = dict.fromkeys((
        "activityContextPromptEnabled", "proactiveChatEnabled", "proactiveVisionEnabled",
        "proactiveVisionChatEnabled", "proactiveNewsChatEnabled", "proactiveCommunityChatEnabled",
        "proactiveVideoChatEnabled", "proactivePersonalChatEnabled", "proactiveMusicEnabled",
        "proactiveMemeEnabled", "proactiveTheaterInviteEnabled", "visitEnabled", "visitMemoryEnabled",
        "visitVoiceEnabled", "autoMemoryRecallEnabled", "independentAsrEnabled",
    ), False)
    documents = {
        "config/characters.json": characters,
        "config/core_config.json": {"coreApi": "free", "assistApi": "free", "disableTts": text_only},
        "config/user_preferences.json": [
            {"model_path": "__global_conversation__", **settings, "mergeMessagesEnabled": True},
            {"model_path": "/static/yui-lolita/yui-lolita.model3.json",
             "position": {"x": 1255, "y": 1390}, "scale": {"x": .262, "y": .262}},
        ],
        "state/storage_policy.json": build_storage_policy(layout.root),
    }
    for name, data in documents.items():
        file = layout.root / name
        with file.open("x", encoding="utf8") as f:
            json.dump(data, f, ensure_ascii=False)
        if json.loads(file.read_bytes()) != data:
            raise RuntimeError(f"Configuration check failed for {name}")
    for name in ("httpx2", "fastapi", "uvicorn", "websockets", "steamworks"):
        if importlib.util.find_spec(name) is None:
            raise RuntimeError(f"Missing dependency {name}")
    for asset in ("yui-lolita/yui-lolita.model3.json", "yui-lolita/yui-lolita.moc3",
                  "react/neko-chat/neko-chat-window.iife.js"):
        if not (REPO / "static" / asset).is_file():
            raise RuntimeError(f"Missing web resource {asset}")
    return layout


def load_servers(layout):
    # Imported before an event loop starts, following tests.nekobox.stack.child_main.
    from tests.nekobox.stack import desktop, isolation
    from tests.process_isolation import redirect_logs

    redirect_logs()
    isolation.disable_log_retention_sweep()
    isolation.isolate_config_manager(layout.appdata)
    isolation.disable_steam()
    isolation.force_free_route(False)
    from app import memory_server, main_server

    desktop.install(desktop.SimDesktop())
    # Keep the browser's language handshake, without scheduling a second model-initiated greeting.
    from main_routers import websocket_router
    from utils.config_manager import get_config_manager, get_reserved, _is_default_yui_character
    from utils.config_manager.persona_payload import _get_default_yui_free_voice_id
    from utils.preferences import load_global_conversation_settings
    from utils.voice_config import read_legacy_voice_id

    websocket_router._schedule_greeting_task = lambda character_name, kind, coro_factory: False
    settings = load_global_conversation_settings(strict=True)
    if any(settings.get(key) is not False for key in ("proactiveChatEnabled", "proactiveVisionEnabled",
                                                     "activityContextPromptEnabled", "autoMemoryRecallEnabled")):
        raise RuntimeError("Isolated conversation settings were not applied")
    chars = get_config_manager().load_characters()
    card = chars["猫娘"]["YUI"]
    if chars["当前猫娘"] != "YUI" or not _is_default_yui_character("YUI", card):
        raise RuntimeError("The installed default YUI card could not be resolved")
    voice = read_legacy_voice_id(get_reserved(card, "voice_id", default="", legacy_keys=("voice_id",)))
    default = _get_default_yui_free_voice_id()
    if not default or (voice and voice != default):
        raise RuntimeError("The release card does not match the default mainland YUI voice")
    print("VERIFIED template, avatar, default free voice and quiet settings", flush=True)
    return memory_server, main_server


def use_audition_voice(api_key: str, voice: str):
    """Temporary process only. Keep the normal dialogue, segmentation and audio queues."""
    import base64
    import io
    import wave

    import httpx2
    from main_logic import core
    from main_logic.tts_client._infra import _run_sentence_tts_worker

    async def setup(queue):
        client = httpx2.AsyncClient(timeout=30, trust_env=False, follow_redirects=False)
        async def speak(sentence, speech_id):
            # Receive the same spoken, bracket-filtered text as the other speech workers.
            style = "Natural conversational Mandarin, soft and playful, speaking to a close friend. A little smile in the voice."
            body = {
                "modelId": "inworld-tts-2", "voiceId": voice, "language": "zh-CN",
                "text": f"[{style}] {sentence}", "deliveryMode": "BALANCED",
                "audioConfig": {"audioEncoding": "WAV", "speakingRate": 1.0},
            }
            try:
                response = await client.post("https://api.inworld.ai/tts/v1/voice",
                                             headers={"Authorization": "Basic " + api_key}, json=body)
                response.raise_for_status()
                blob = base64.b64decode(response.json()["audioContent"], validate=True)
                with wave.open(io.BytesIO(blob), "rb") as wav:
                    if (wav.getsampwidth(), wav.getnchannels(), wav.getframerate()) != (2, 1, 48000):
                        raise ValueError("Unsupported audio format")
                    audio = wav.readframes(wav.getnframes())
                if not audio:
                    raise ValueError("No audio")
            except Exception as exc:
                print("Audition speech unavailable", type(exc).__name__, flush=True)
                raise RuntimeError("Audition speech unavailable") from None
            queue.put(("__audio__", speech_id, audio))
            print("Audition PCM frames", len(audio) // 2, flush=True)
        return speak, client.aclose

    def worker(request_queue, response_queue, _key, _voice):
        _run_sentence_tts_worker(request_queue, response_queue, setup,
                                 label="Audition", safe_error_provider="demo_inworld")

    core.get_tts_worker = lambda **_: (worker, "", "demo_inworld")


async def serve(layout, ports, memory, main):
    import uvicorn
    from tests.nekobox.stack.child_main import _wait_for_health
    from utils.http.pool_utils import defer_loop_pool_cleanup, release_deferred_loop_pool_cleanup

    stop = asyncio.Event()
    flag = layout.run_dir / "STOP"
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    main.set_start_config({
        "browser_mode_enabled": False, "browser_page": "", "shutdown_memory_server_on_exit": False,
        "request_runtime_shutdown": lambda **_: stop.set(), "server": None,
    })
    loop = asyncio.get_running_loop()
    defer_loop_pool_cleanup(loop)
    servers = {}
    jobs = {}
    try:
        for name, app in (("memory", memory.app), ("main", main.app)):
            config = uvicorn.Config(app, host="127.0.0.1", port=ports[name], log_level="error",
                                    access_log=False, proxy_headers=False, timeout_graceful_shutdown=2)
            server = servers[name] = uvicorn.Server(config)
            server.install_signal_handlers = lambda: None
            server.capture_signals = contextlib.nullcontext
            jobs[name] = asyncio.create_task(server.serve())
        await _wait_for_health(ports, jobs, os.environ["NEKO_INSTANCE_ID"])
        print(f"STOP {flag}", flush=True)
        print(f"READY http://127.0.0.1:{ports['main']}", flush=True)
        while not stop.is_set() and not flag.exists():
            if any(task.done() for task in jobs.values()):
                raise RuntimeError("An application service stopped early")
            await asyncio.sleep(.25)
    finally:
        for name in reversed(jobs):
            servers[name].should_exit = True
            done, _ = await asyncio.wait({jobs[name]}, timeout=35)
            if not done:
                jobs[name].cancel()
            await asyncio.gather(jobs[name], return_exceptions=True)
        release_deferred_loop_pool_cleanup(loop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="Allow live free chat and TTS on a temporary local web server")
    mode.add_argument("--check", action="store_true", help="Only validate fresh configuration and resources (default)")
    parser.add_argument("--text-only", action="store_true", help="Keep application text chat while disabling speech in this temporary profile")
    parser.add_argument("--inworld", action="store_true", help="Read the synthetic reply aloud using the approved rehearsal voice")
    options = parser.parse_args()
    if options.inworld and (not options.serve or options.text_only):
        parser.error("Use --inworld only with a live, voiced demo")
    voice = os.environ.pop("NEKO_DEMO_VOICE", "") if options.inworld else ""
    audition = os.environ.pop("IW", "") if options.inworld else ""
    if options.inworld and not (audition and voice):
        parser.error("The rehearsal voice and key are required")
    if os.name != "nt" or not sys.flags.isolated:
        parser.error("Use the specified Windows project Python with -I -B")
    BASE.mkdir(parents=True, exist_ok=True)
    if BASE.resolve() != BASE:
        raise RuntimeError("Unexpected output root")
    with tempfile.TemporaryDirectory(dir=BASE, prefix="chat-", ignore_cleanup_errors=True) as tmp:
        run = Path(tmp).resolve()
        if run.parent != BASE:
            raise RuntimeError("Unexpected temporary directory")
        # Reuse only the immutable, checksum-verified encoding table, not a user's cache directory.
        encoding = os.environ.get("NEKO_DEMO_ENCODING_FILE")
        if encoding:
            import hashlib

            table = Path(encoding).read_bytes()
            if hashlib.sha256(table).hexdigest() != "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d":
                raise ValueError("Unexpected encoding table")
            folder = run / "cache" / "tiktoken"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "fb374d419588a4632f3f557e76b4b70aebbca790").write_bytes(table)
        isolate(run, options.serve)
        try:
            from tests.nekobox.config import Ports
            from tests.nekobox.stack.process import _PORT_ENV, reserve_ports

            layout = prepare(run, text_only=options.text_only)
            plan = Ports()
            ports, reservation = reserve_ports(plan.plan, plan.base, lock_dir=run / "locks")
            try:
                os.environ.update({variable: str(ports[key]) for key, variable in _PORT_ENV.items()})
                apps = load_servers(layout)
                if not options.serve:
                    print("CHECK OK zh-CN YUI yui-lolita free text+TTS / isolated settings / loopback ports / no network")
                    return
                if options.inworld:
                    use_audition_voice(audition, voice)
                asyncio.run(serve(layout, ports, *apps))
            finally:
                reservation.release()
        finally:
            logging.shutdown()
            os.chdir(BASE)


if __name__ == "__main__":
    main()
