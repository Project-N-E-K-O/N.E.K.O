"""One synthetic controller, no model, provider or user files. See AFTER.md."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from uuid import UUID

from fastapi import Request
from starlette.datastructures import QueryParams

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory_host
from host import desktop_fixture

browser = memory_host.browser
standard = browser.fixture
UID = UUID("00000000-0000-4000-8000-000000000021")
CSRF = UUID("00000000-0000-4000-8000-000000000022")
TICKET = "00000000000040008000000000000023"
BRANCHES = {7: {"photo", "declined"}, 13: {"both", "one"}}
IDENTITY = {"lanlan_name": browser.NAME, "character_uid": UID.hex}


class Controller:
    """Observe the fixture's accepted WS without replacing its message handler."""

    def __init__(self, app, *, owner, counts):
        self.app = app
        self.owner = owner
        self.counts = counts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            # Includes 404s, even if the renderer's Resource Timing buffer filled up.
            if (scope["type"] == "http" and "prerecorded" in self.counts
                    and scope["path"].startswith("/static/assets/tutorial/yui15/after/")
                    and scope["path"].endswith(".mp3")):
                self.counts["prerecorded"] += 1
            return await self.app(scope, receive, send)
        query = QueryParams(scope["query_string"])
        pair = (query.get("tid"), query.get("pid"))
        key = object()

        async def accepted(event):
            if event["type"] == "websocket.accept" and all(pair):
                self.owner[key] = pair
            await send(event)

        async def measured():
            event = await receive()
            if event["type"] == "websocket.receive" and event.get("text"):
                action = json.loads(event["text"]).get("action")
                if action in ("start_session", "stream_data"):
                    self.counts[action] += 1
            return event

        try:
            await self.app(scope, measured, accepted)
        finally:
            self.owner.pop(key, None)


def fixture(origin, locale, manual, *, story=None):
    day = int(os.environ["YUI15_NATURAL_DAY"])
    if not 2 <= day <= 14:
        raise ValueError("Choose day 2 through 14")
    # The disposable fixture generates its page UID and CSRF token here.
    # The terminal and page IDs still come from the actual Pet connection.
    build = memory_host.fixture if day == 11 else standard
    with patch.object(browser, "uuid4", side_effect=(UID, CSRF)):
        app = build(origin, locale, manual)
    owner = {}
    counts = {"start_session": 0, "stream_data": 0}
    app.add_middleware(Controller, owner=owner, counts=counts)
    calls = []
    active = None
    expires = 0
    status = "idle"

    if story is not None:
        counts["prerecorded"] = 0

        def current(episode, branch, tid, pid):
            return (status == "pending" and monotonic() < expires and not counts["stream_data"]
                    and len(owner) == 1 and (tid, pid) in owner.values()
                    and active == (next(iter(owner)), episode, branch))

        # Register the specific step endpoint before the generic {action} route.
        story.install(app, origin=origin, csrf=CSRF.hex, identity=IDENTITY, current=current)

    @app.get("/qa/after")
    async def audit():
        result = {"calls": calls, "status": status, "controllers": len(owner), **counts}
        if story is not None:
            result["story"] = story.report()
        return result

    @app.post("/api/icebreaker/tutorial-chat/{action}")
    async def chat(action: str, request: Request):
        nonlocal active, status, expires
        # No ticket, terminal identity, message text or draft in the report.
        entry = {"action": action if action in ("begin", "finish") else "other", "ok": False}
        calls.append(entry)

        def reject(reason):
            entry["reason"] = reason
            return {"ok": False, "reason": reason}

        if (request.headers.get("origin") != origin
                or request.headers.get("x-csrf-token") != CSRF.hex
                or request.headers.get("content-type", "").split(";")[0] != "application/json"):
            return reject("csrf_validation_failed")
        try:
            body = await request.json()
        except ValueError:
            return reject("invalid_request")
        required = {"lanlan_name", "character_uid", "tid", "pid", "day", "branch"}
        if action == "finish":
            required.update(("ticket", "completed"))
        if (action not in ("begin", "finish") or not isinstance(body, dict)
                or set(body) - {"_csrf_token"} != required or body.get("_csrf_token", CSRF.hex) != CSRF.hex
                or type(body["day"]) is not int or body["day"] != day
                or not isinstance(body["branch"], str)
                or body["branch"] not in BRANCHES.get(day, {"default"})
                or action == "finish" and type(body["completed"]) is not bool):
            return reject("invalid_request")
        pair = (body["tid"], body["pid"])
        if (any(body[k] != v for k, v in IDENTITY.items())
                or len(owner) != 1 or pair not in owner.values()):
            return reject("host_unavailable")
        entry.update(day=day, branch=body["branch"])
        reservation = (next(iter(owner)), day, body["branch"])
        if action == "begin":
            if active or status != "idle":
                return reject("route_busy")
            active, status, expires = reservation, "reserved", monotonic() + 300
            entry["ok"] = True
            return {"ok": True, **IDENTITY, "ticket": TICKET}
        if (body["ticket"] != TICKET or active != reservation or monotonic() >= expires
                or counts["stream_data"] or (body["completed"] and status != "reserved")):
            return reject("stale_ticket")
        if body["completed"]:
            status, expires = "pending", monotonic() + 300
        else:
            active, status = None, "cancelled"
        entry.update(ok=True, completed=body["completed"])
        return {"ok": True, **IDENTITY, "status": status}

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = fixture
    browser.fixture = desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
