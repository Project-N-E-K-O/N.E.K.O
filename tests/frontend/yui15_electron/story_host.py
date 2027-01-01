"""Silent local peer for the three-turn tutorial stories. No TTS or chat service."""
import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from fastapi import Request

HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parents[2] / "static" / "tutorial"
BRANCHES = {1: ("ear", "cushion", "other"), 7: ("photo", "declined"),
            13: ("both", "one"), 15: ("A", "B")}
FIELDS = {"lanlan_name", "character_uid", "tid", "pid", "session_id", "day", "branch"}


def reject(reason):
    return {"ok": False, "reason": reason}


class Story:
    """One synthetic scene. A host supplies its own live ticket/controller check."""

    def __init__(self, locale):
        self.locale = locale
        self.session = None
        self.path = ""
        self.reason = ""
        self.steps = []
        self.speeches = []

    def report(self):
        return {"opened": int(self.session is not None), "ended": int(bool(self.reason)),
                "path": self.path, "reason": self.reason, "steps": self.steps,
                "speeches": self.speeches, "active": self.session is not None and not self.reason}

    def install(self, app, *, origin, csrf, identity, current):
        """Register before a host's generic POST routes. current(day, branch, tid, pid) checks ownership."""
        self.origin = origin
        self.csrf = csrf
        self.identity = identity
        self.current = current

        for action in ("route/start", "route/end", "speak", "tutorial-chat/step"):
            app.add_api_route("/api/icebreaker/" + action, self.dispatch, methods=["POST"])

    def _line(self, day, branch):
        # The installed, localized scene is the only possible source of a line.
        # Never retain or echo a request's text, even after a mismatch.
        try:
            directory = "icebreaker/episodes" if self.path else "yui15/after"
            file = TUTORIAL / directory / f"{day:02}.json"
            rows = json.loads(file.read_text("utf-8"))[self.locale]
            if self.path:
                return rows[branch][self.path]["line"]
            return (rows if branch == "default" else rows[branch])["line"]
        except (OSError, KeyError, ValueError, TypeError):
            return None

    async def dispatch(self, request: Request):
        headers = request.headers
        if (headers.getlist("origin") != [self.origin]
                or headers.get("x-csrf-token") != self.csrf
                or headers.get("content-type", "").split(";")[0] != "application/json"):
            return reject("csrf_validation_failed")
        try:
            data = await request.json()
        except ValueError:
            return reject("invalid_request")
        if (not isinstance(data, dict) or not FIELDS <= data.keys()
                or data.get("_csrf_token", self.csrf) != self.csrf):
            return reject("invalid_request")
        day, branch, sid = data["day"], data["branch"], data["session_id"]
        if (type(day) is not int or not 1 <= day <= 15 or branch not in BRANCHES.get(day, ("default",))
                or not isinstance(sid, str)
                or not re.fullmatch(rf"icebreaker-yui15-{day}-{branch}-[0-9a-f]{{32}}", sid)):
            return reject("invalid_request")
        if (any(data[k] != self.identity[k] for k in ("lanlan_name", "character_uid"))
                or not self.current(day, branch, data["tid"], data["pid"])):
            return reject("stale_ticket")

        action = request.url.path.removeprefix("/api/icebreaker/")
        session = sid, data["tid"], data["pid"]
        if action == "route/start":
            if self.session is not None:
                return reject("route_busy")
            self.session = session
            return {"ok": True, "state": {"icebreaker_active": True, "session_id": sid, **self.identity}}
        if session != self.session or self.reason:
            return reject("session_id_mismatch")

        path = data.get("path", "")
        if action == "tutorial-chat/step":
            if (data.keys() - FIELDS - {"path", "_csrf_token"} or not isinstance(path, str)
                    or not re.fullmatch("[AB]{1,3}", path)):
                return reject("invalid_request")
            if path[:-1] != self.path:
                return reject("invalid_path")
            self.path = path
            self.steps.append(path)
            return {"ok": True, "path": path, **self.identity}

        if action == "speak":
            if ("" if path == "root" else path) != self.path:
                return reject("invalid_path")
            line = self._line(day, branch)
            if not line or data.get("line") != line:
                return reject("unexpected_line")
            self.speeches.append(self.path or "root")
            return {"ok": True, "audio_sent": False}

        if action == "route/end":
            reason = data.get("reason")
            if reason == "icebreaker_handoff" and len(self.path) != 3:
                return reject("invalid_path")
            known = ("icebreaker_handoff", "icebreaker_free_text_release", "icebreaker_story_dismissed")
            self.reason = reason if reason in known else "interrupted"
            return {"ok": True, "state": {"icebreaker_active": False, "session_id": sid, **self.identity}}
        return reject("invalid_request")


def fixture(origin, locale, manual):
    import after_host
    return after_host.fixture(origin, locale, manual, story=Story(locale))


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    import after_host
    from host import desktop_fixture

    browser = after_host.browser
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = fixture
    browser.fixture = desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
