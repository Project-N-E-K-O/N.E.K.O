"""Local script peers for seat.cjs. Keep speech playback and desktop IPC real."""
import argparse
import asyncio
import importlib.util
import json
from pathlib import Path
import sys

from fastapi import Request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from host import BROWSER, desktop_fixture

spec = importlib.util.spec_from_file_location("browser_host", BROWSER / "host.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)
base = browser.fixture


def fixture(origin, locale, manual):
    app = base(origin, locale, manual)
    tutorial = browser.ROOT / "static" / "tutorial"
    labels = json.loads((tutorial / "icebreaker" / "locales" / f"{locale}.json").read_text("utf-8"))
    lines = json.loads((tutorial / "yui15" / "dialogue" / f"{locale}.json").read_text("utf-8"))
    action = "（我把棒棒糖悄悄别在你左耳朵后面）"
    invitation = {"A": labels["seat.yes"], "B": labels["seat.no"]}
    calls = []
    active = None
    ending = asyncio.Event()
    release = asyncio.Event()

    @app.get("/qa/seat")
    async def report():
        # Only clip IDs, route names and validation results leave the fixture.
        return {"active": bool(active), "ending": ending.is_set(), "calls": calls}

    @app.post("/qa/seat/ack")
    async def acknowledge():
        if not ending.is_set():
            return {"ok": False}
        release.set()
        return {"ok": True}

    @app.post("/api/galgame/options")
    async def suggestions():
        return {"ok": True, "options": []}

    @app.post("/api/icebreaker/{path:path}")
    async def icebreaker(request: Request, path: str):
        nonlocal active
        data = await request.json()
        session = data.get("session_id")
        entry = {"path": path, "ok": False}
        calls.append(entry)
        # Check nested metadata too. Only the local interpreter may see the
        # hiding action, and even it must never receive the next draft.
        payload = json.dumps(data, ensure_ascii=False)
        if "这回换我找" in payload or (path != "free-text/interpret" and action in payload):
            return {"ok": False, "reason": "unexpected_text"}
        if path == "route/start":
            if active or not str(session).startswith("icebreaker-day1-candy-"):
                return {"ok": False, "reason": "unexpected_session"}
            active = session
        elif not active or active != session:
            return {"ok": False, "reason": "stale_session"}
        elif path == "route/end":
            if data.get("reason") != "icebreaker_handoff":
                return {"ok": False}
            # The driver tests a real Enter while the desktop is still waiting
            # for the final acknowledgement, independent of speech duration.
            ending.set()
            try:
                await asyncio.wait_for(release.wait(), timeout=12)
            finally:
                ending.clear()
            active = None
        elif path == "context":
            event = data["event"]
            key = event.get("voice_key")
            branch = event.get("choice")
            if data["role"] == "assistant" and key in lines:
                expected = lines[key]["text"]
                node = "seat-" + key.removeprefix("0-")
                entry["clip"] = key
            elif data["role"] == "user" and not key and branch in invitation:
                expected = invitation[branch]
                node = "seat-1601"
                entry["branch"] = branch
            else:
                return {"ok": False}
            if (event.get("node_id") != node or data.get("text") != expected
                    or event.get("handoff") != (key in ("0-1605", "0-1606"))):
                return {"ok": False}
        elif path == "choice":
            branch = data.get("choice")
            if (data.get("node_id") != "seat-1601" or branch not in invitation
                    or data.get("label") != invitation[branch]):
                return {"ok": False}
            entry["branch"] = branch
        elif path == "free-text/interpret":
            if (data.get("node_id") != "seat-1604" or data.get("user_text") != action
                    or data.get("assistant_line") != lines["0-1604"]["text"]):
                return {"ok": False, "reason": "unexpected_input"}
            entry.update(ok=True, branch="B")
            return {"ok": True, "action": "choose", "choice": "B", "reply": "", "topic_state": "on_topic"}
        else:
            return {"ok": False}
        entry["ok"] = True
        return {"ok": True}

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = fixture
    browser.fixture = desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
