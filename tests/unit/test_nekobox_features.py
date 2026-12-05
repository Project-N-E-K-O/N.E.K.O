"""The nekobox headless page's first batch of features, against a stand-in backend.

The stand-in answers the endpoints the page's features use with the shapes
the product answers with (read from ``main_routers``); the real endpoints are
exercised by a nekobox run. It also fails the test the moment anything asks
for audio or for a recommended link: nothing may ever be played or opened.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from urllib.parse import unquote

import httpx
import pytest

from tests.nekobox.frontend import features as ft
from tests.nekobox.frontend.headless import HeadlessFrontend

CHARACTER = "Nana"
TRACK_URL = "https://music.example/track.mp3"
DAY1_MORNING = dt.datetime(2027, 3, 1, 8, 0).timestamp()

SCRIPTS = {
    "version": 1,
    "days": {
        str(day): {
            "root": "1",
            "nodes": {
                "1": {"lineKey": f"day{day}.1.line", "voiceKey": f"v{day}_1", "options": [
                    {"id": "A", "labelKey": f"day{day}.1.options.A", "next": "1A"},
                    {"id": "B", "labelKey": f"day{day}.1.options.B", "next": "1A"},
                ]},
                "1A": {"lineKey": f"day{day}.1A.line", "voiceKey": f"v{day}_1A", "options": [
                    {"id": "A", "labelKey": f"day{day}.1A.options.A", "handoffKey": f"day{day}.1A.handoff.A", "handoffVoiceKey": "hA"},
                    {"id": "B", "labelKey": f"day{day}.1A.options.B", "handoffKey": f"day{day}.1A.handoff.B", "handoffVoiceKey": "hB"},
                ], "complete": True},
            },
            "fallback": {"redirectKey": f"day{day}.fallback.redirect", "releaseKey": f"day{day}.fallback.release",
                         "releaseVoiceKey": "rel"},
        }
        for day in range(1, 8)
    },
}
LOCALE = {}
for _day in range(1, 8):
    LOCALE.update({
        f"day{_day}.1.line": f"第{_day}天的开场白", f"day{_day}.1.options.A": "选甲", f"day{_day}.1.options.B": "选乙",
        f"day{_day}.1A.line": f"第{_day}天的第二句", f"day{_day}.1A.options.A": "收尾甲", f"day{_day}.1A.options.B": "收尾乙",
        f"day{_day}.1A.handoff.A": f"第{_day}天说再见甲", f"day{_day}.1A.handoff.B": f"第{_day}天说再见乙",
        f"day{_day}.fallback.redirect": "我接住啦", f"day{_day}.fallback.release": "不看小路牌也可以",
    })
PAGE_LOCALE = {"agent": {"ask": {"settings": {"settingKeys": {
    "proactiveMusicEnabled": "音乐推荐", "proactive": {"mode": "主动搭话模式"},
}}}}}
PRESETS = [
    {"preset_id": "frail_younger_sister", "display_name": "病弱妹妹", "summary_fallback": "总想让你多陪一会儿",
     "preview_line": "你先别走嘛"},
    {"preset_id": "empathetic_older_sister", "display_name": "知心姐姐", "summary_fallback": "温柔接管节奏",
     "preview_line": "先别逞强"},
]


class Backend:
    """The endpoints of the page's features, answered as the product answers them."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.settings: dict = {}
        self.onboarding = "pending"
        self.route: dict | None = None
        self.interpretations: list[dict] = []
        self.questions: list[dict] = []
        self.answer_outcome = "accepted"
        self.expired: set[str] = set()
        self.disabled: set[str] = set()
        self.choice_failures = 0
        self.search_results: list[dict] = []
        self.stale_token_once = False
        #: Icebreaker context writes refused from this many on (0: none refused).
        self.context_fails_from = 0
        #: Recommendation ids whose events the store cannot take now (503).
        self.unavailable: set[str] = set()
        self.settings_read_fails = False
        self.questions_unreadable = False
        self.refuse_user_context = False
        #: Context writes answered as for a session that is over (``skipped: stale_session``).
        self.stale_context = False
        #: Reads of the page's own locale file that fail before one is answered.
        self.page_locale_failures = 0

    def sent(self, path: str, method: str | None = None) -> list[dict]:
        return [item for item in self.requests if item["path"] == path and (method is None or item["method"] == method)]

    def paths(self) -> list[str]:
        return [item["path"] for item in self.requests]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        body = json.loads(request.content) if request.content else None
        self.requests.append({
            "method": request.method, "path": path, "body": body, "params": dict(request.url.params),
            "origin": request.headers.get("origin"), "csrf": request.headers.get("x-csrf-token"),
        })
        if "/api/music/play" in path or "/api/music/proxy" in path:
            pytest.fail(f"the page reached for audio: {request.url}")
        if request.url.host != "127.0.0.1":
            pytest.fail(f"the page reached beyond the stack (a link, a track): {request.url}")
        if path == "/api/config/page_config":
            return httpx.Response(200, json={"lanlan_name": CHARACTER, "autostart_csrf_token": "token-2"})
        if self.stale_token_once and request.method == "POST":
            self.stale_token_once = False
            return httpx.Response(403, json={"ok": False, "error_code": "csrf_validation_failed"})
        if path == "/api/config/conversation-settings":
            if self.settings_read_fails:
                return httpx.Response(200, json={"success": False, "error": "Internal server error", "settings": {}})
            return httpx.Response(200, json={"success": True, "settings": dict(self.settings), "revision": 1})
        if path == ft.ICEBREAKER_SCRIPT_URL:
            return httpx.Response(200, json=SCRIPTS)
        if path == ft.ICEBREAKER_LOCALE_URL.format(locale="zh-CN"):
            return httpx.Response(200, json=LOCALE)
        if path == "/static/locales/zh-CN.json":
            if self.page_locale_failures:
                self.page_locale_failures -= 1
                return httpx.Response(503, text="busy")
            return httpx.Response(200, json=PAGE_LOCALE)
        if path == "/api/characters/persona-onboarding-state":
            if request.method == "POST":
                self.onboarding = body["status"]
            return httpx.Response(200, json={"success": True, "state": {"status": self.onboarding}})
        if path == "/api/characters/persona-presets":
            return httpx.Response(200, json={"success": True, "presets": PRESETS})
        if path == f"/api/characters/character/{CHARACTER}/persona-selection":
            self.onboarding = "completed"
            return httpx.Response(200, json={"success": True, "selection": {"preset_id": body["preset_id"]}})
        if path == "/api/agent/questions":
            if self.questions_unreadable:
                return httpx.Response(502, json={"detail": "agent unreadable"})
            return httpx.Response(200, json={"questions": list(self.questions)})
        if path.startswith("/api/icebreaker/"):
            return self._icebreaker(path[len("/api/icebreaker"):], body or {}, request)
        if path.startswith("/api/agent/commissions/"):
            if self.answer_outcome == "conflict":
                return httpx.Response(409, json={"detail": {"code": "not_taken"}})
            if self.answer_outcome == "unavailable":
                return httpx.Response(503, json={"detail": "busy"})
            if self.answer_outcome == "drop":
                raise httpx.ReadError("the connection broke after the answer went out")
            return httpx.Response(200, json={"success": True, "outcome": self.answer_outcome})
        if path.startswith("/api/proactive/recommendations/") and path.endswith("/events"):
            recommendation_id = path.split("/")[4]
            if recommendation_id in self.unavailable:
                return httpx.Response(503, json={"success": False, "error_code": "feedback_unavailable"})
            if recommendation_id in self.expired:
                return httpx.Response(409, json={"success": False, "error_code": "recommendation_expired"})
            if recommendation_id in self.disabled:
                return httpx.Response(409, json={"success": False, "error_code": "recommendation_disabled"})
            return httpx.Response(200, json={"success": True, "applied": True, "state": body["kind"],
                                             "playback_grant": body["kind"] == "accepted", "action_grant": True})
        if path == "/api/proactive/music_card_decision":
            return httpx.Response(200, json={"success": True})
        if path == "/api/music/search":
            return httpx.Response(200, json={"success": True, "data": list(self.search_results)})
        return httpx.Response(404, json={"error": "not here"})

    def _icebreaker(self, path: str, body: dict, request: httpx.Request) -> httpx.Response:
        if path == "/route/start":
            self.route = {"icebreaker_active": True, "session_id": body["session_id"]}
            return httpx.Response(200, json={"ok": True, "state": dict(self.route)})
        if path == "/route/end":
            if self.route is None or self.route["session_id"] != body["session_id"]:
                return httpx.Response(200, json={"ok": False, "reason": "session_id_mismatch"})
            self.route = None
            return httpx.Response(200, json={"ok": True, "state": None})
        if path == "/route/state":
            return httpx.Response(200, json={"ok": True, "state": self.route})
        if self.route is None:
            return httpx.Response(200, json={"ok": False, "reason": "route_not_active"})
        if path == "/choice" and self.choice_failures:
            self.choice_failures -= 1
            return httpx.Response(200, json={"ok": False, "reason": "choice_write_failed"})
        if path == "/context" and self.stale_context:
            return httpx.Response(200, json={"ok": True, "skipped": "stale_session", "handled": False})
        if path == "/context" and self.refuse_user_context and body.get("role") == "user":
            return httpx.Response(200, json={"ok": False, "reason": "context_write_failed"})
        if path == "/context":
            writes = len(self.sent("/api/icebreaker/context"))
            if self.context_fails_from and writes >= self.context_fails_from:
                return httpx.Response(200, json={"ok": False, "reason": "context_write_failed"})
        if path == "/free-text/interpret":
            if not self.interpretations:
                return httpx.Response(200, json={"ok": False, "reason": "free_text_interpreter_failed"})
            return httpx.Response(200, json={"ok": True, **self.interpretations.pop(0)})
        return httpx.Response(200, json={"ok": True})


def _features(backend: Backend, **kwargs) -> ft.Features:
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    page._http = httpx.AsyncClient(base_url=page.main_url, transport=httpx.MockTransport(backend))
    page._csrf_token = "token-1"
    return ft.Features(page, **kwargs)


def _run(coro):
    return asyncio.run(coro)


def _labels(shown: list[ft.Shown]) -> dict[str, str]:
    """The buttons in what appeared: text -> label."""
    found = {}
    for item in shown:
        for label, text in re.findall(r"\[(b\d+)\] ([^\s（]+)", item.text):
            found[text] = label
    return found


# ----------------------------------------------------------------- storage


def test_the_tour_gives_one_round_a_day_round_one_first():
    storage = ft.PageStorage()
    monday = dt.date(2027, 3, 1)
    assert storage.next_auto_round(monday) == 1
    storage.settle_round(1, monday)
    assert storage.next_auto_round(monday) is None  # one round a day
    assert storage.next_auto_round(monday + dt.timedelta(days=1)) == 2
    # Days she did not open it are not made up: the next round, one a day, even with several due.
    saturday = monday + dt.timedelta(days=5)
    assert storage.next_auto_round(saturday) == 2
    storage.settle_round(2, saturday)
    assert storage.next_auto_round(saturday) is None
    assert storage.next_auto_round(saturday + dt.timedelta(days=1)) == 3
    for number in range(3, 8):
        storage.settle_round(number, monday + dt.timedelta(days=number - 1))
    assert storage.next_auto_round(monday + dt.timedelta(days=20)) is None
    again = ft.PageStorage.from_dict(json.loads(json.dumps(storage.to_dict())))
    assert again == storage


def test_an_unfinished_icebreaker_keeps_proactive_chat_away_for_two_hours():
    storage = ft.PageStorage()
    storage.mark_day(1, started=True, completed=False, updated_at=1000.0)
    assert storage.icebreaker_blocks(1000.0 + ft.ICEBREAKER_BLOCKING_SECONDS)
    assert not storage.icebreaker_blocks(1000.0 + ft.ICEBREAKER_BLOCKING_SECONDS + 1)
    storage.mark_day(1, completed=True, completed_at=1000.0)
    assert not storage.icebreaker_blocks(1001.0)
    storage.mark_day(2, started=True, completed=False, updated_at=5000.0)
    storage.mark_day(7, started=True, completed=True, completed_at=4000.0)
    assert not storage.icebreaker_blocks(5001.0), "after the last day nothing blocks any more"


def test_labels_are_never_used_twice_and_go_on_after_a_resume():
    pressables = ft.Pressables()
    first = pressables.offer("a", [("x", {}), ("y", {})])
    again = pressables.offer("a", [("z", {})])
    assert [b.label for b in first] == ["b1", "b2"] and again[0].label == "b3"
    assert pressables.get("b1") is None and pressables.get("b3").text == "z"
    restored = ft.Pressables()
    restored.restore(pressables.to_dict())
    assert restored.get("b3") is None and restored.offer("c", [("w", {})])[0].label == "b4"


# --------------------------------------------------------------- page load


def test_the_first_page_load_plays_the_tour_offers_presets_and_starts_the_icebreaker():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        return await features.on_page_load(DAY1_MORNING)

    shown = _run(scenario())
    text = ft.render(shown, character_name=CHARACTER)
    assert "新手引导（第 1 天的）" in text
    assert "你想让我变成哪种陪着你的样子喵？" in text and "病弱妹妹：总想让你多陪一会儿" in text
    assert f"{CHARACTER}：第1天的开场白" in text and "（也可以不点，直接打字回它）" in text
    labels = _labels(shown)
    assert set(labels) >= {"病弱妹妹", "知心姐姐", "先跳过喵", "选甲", "选乙"}
    # The icebreaker went the page's way: route, then the line into the context. Not sent to be spoken (the owner
    # turned speech off for the sandbox).
    order = [path for path in backend.paths() if path.startswith("/api/icebreaker")]
    assert order == ["/api/icebreaker/route/start", "/api/icebreaker/context"]
    start = backend.sent("/api/icebreaker/route/start")[0]
    assert start["body"]["source"] == "new_user_icebreaker" and start["body"]["lanlan_name"] == CHARACTER
    assert start["body"]["session_id"].startswith("icebreaker-day1-")
    assert start["origin"] == "http://127.0.0.1:1" and start["csrf"] == "token-1"
    context = backend.sent("/api/icebreaker/context")[0]["body"]
    assert context["role"] == "assistant" and context["text"] == "第1天的开场白"
    assert context["event"]["kind"] == "icebreaker-context" and context["event"]["day"] == "1"
    # While it runs: no greeting, no proactive chat, her typing goes to it.
    assert features.icebreaker_active and features.takes_text
    assert not features.greeting_allowed(DAY1_MORNING) and not features.proactive_allowed(DAY1_MORNING)
    assert features.storage.icebreaker_days["1"]["started"] is True
    assert [entry["what"] for entry in features.take_log()][:2] == ["tour_round", "persona_offered"]


def test_pressing_through_the_icebreaker_ends_it_and_lets_the_greeting_come():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        shown = await features.on_page_load(DAY1_MORNING)
        second = await features.press(_labels(shown)["选乙"], DAY1_MORNING + 30)
        last = await features.press(_labels(second)["收尾甲"], DAY1_MORNING + 60)
        return second, last

    second, last = _run(scenario())
    assert [(item.kind, item.text) for item in second[:2]] == [(ft.HER_LINE, "选乙"), (ft.NEKO_LINE, "第1天的第二句")]
    assert [(item.kind, item.text) for item in last] == [(ft.HER_LINE, "收尾甲"), (ft.NEKO_LINE, "第1天说再见甲")]
    choices = [item["body"] for item in backend.sent("/api/icebreaker/choice")]
    assert [(c["node_id"], c["choice"], c["seq"], c["handoff"], c["completed"]) for c in choices] == [
        ("1", "B", 1, False, False), ("1A", "A", 2, True, True)
    ]
    assert "render_language" not in choices[0], "the page's choice body has no language fields"
    users = [item["body"] for item in backend.sent("/api/icebreaker/context") if item["body"]["role"] == "user"]
    assert [(u["text"], u["event"]["choice"]) for u in users] == [("选乙", "B"), ("收尾甲", "A")]
    end = backend.sent("/api/icebreaker/route/end")[0]["body"]
    assert end["reason"] == "icebreaker_handoff"
    assert not features.icebreaker_active and features.greeting_due
    assert features.greeting_allowed(DAY1_MORNING + 61) and features.proactive_allowed(DAY1_MORNING + 61)
    assert features.storage.icebreaker_days["1"]["completed"] is True
    assert not features.pressables.has("icebreaker")


def test_a_failed_choice_write_is_tried_again_and_then_the_answers_come_back():
    backend = Backend()
    backend.choice_failures = 2
    features = _features(backend)

    async def scenario():
        shown = await features.on_page_load(DAY1_MORNING)
        return await features.press(_labels(shown)["选甲"], DAY1_MORNING + 5)

    after = _run(scenario())
    assert len(backend.sent("/api/icebreaker/choice")) == 2
    assert features.icebreaker_active and set(_labels(after)) == {"选甲", "选乙"}


def test_typing_instead_is_interpreted_and_two_strays_in_a_row_let_her_go():
    backend = Backend()
    features = _features(backend)
    backend.interpretations = [
        {"action": "respond_and_keep_options", "reply": "哈哈你说什么呀", "topic_state": "soft_derail"},
        {"action": "respond_and_keep_options", "reply": "嗯嗯", "topic_state": "soft_derail"},
    ]

    async def scenario():
        await features.on_page_load(DAY1_MORNING)
        first = await features.icebreaker_text("你能干嘛", DAY1_MORNING + 20)
        second = await features.icebreaker_text("算了不说这个", DAY1_MORNING + 40)
        return first, second

    first, second = _run(scenario())
    assert first[0].text == "哈哈你说什么呀" and "选甲" in _labels(first)
    # The second stray at the same node: the page lets go with its release line.
    assert [item.text for item in second] == ["不看小路牌也可以"]
    interpret = [item["body"] for item in backend.sent("/api/icebreaker/free-text/interpret")]
    assert interpret[0]["free_text_derail_streak"] == 0 and interpret[1]["free_text_derail_streak"] == 1
    assert interpret[1]["recent_free_text_turns"][0]["user_text"] == "你能干嘛"
    assert interpret[0]["options"] == [{"choice": "A", "label": "选甲"}, {"choice": "B", "label": "选乙"}]
    assert backend.sent("/api/icebreaker/route/end")[0]["body"]["reason"] == "icebreaker_free_text_release"
    assert features.storage.icebreaker_days["1"]["released"] is True and features.greeting_due
    free = [item["body"] for item in backend.sent("/api/icebreaker/context") if item["body"]["event"]["free_text"]]
    assert [(f["role"], f["text"]) for f in free][:2] == [("user", "你能干嘛"), ("assistant", "哈哈你说什么呀")]


def test_typed_words_that_mean_an_answer_count_as_pressing_it_and_a_failed_interpreter_redirects():
    backend = Backend()
    features = _features(backend)
    backend.interpretations = [{"action": "choose", "choice": "b", "reply": "", "topic_state": "on_topic"}]

    async def scenario():
        await features.on_page_load(DAY1_MORNING)
        chose = await features.icebreaker_text("那就第二个吧", DAY1_MORNING + 20)
        redirected = await features.icebreaker_text("嗯？", DAY1_MORNING + 40)
        return chose, redirected

    chose, redirected = _run(scenario())
    assert chose[0] == ft.Shown(ft.NEKO_LINE, "第1天的第二句", DAY1_MORNING + 20, "icebreaker")
    assert backend.sent("/api/icebreaker/choice")[0]["body"]["choice"] == "B"
    assert redirected[0].text == "我接住啦" and features.icebreaker_active  # the interpreter failed: soft redirect


def test_closing_the_window_mid_icebreaker_leaves_it_unfinished_for_the_rest_of_the_day():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        await features.on_page_load(DAY1_MORNING)
        await features.on_page_closed(DAY1_MORNING + 60)
        same_day = await features.on_page_load(DAY1_MORNING + 3600)
        gates = (features.proactive_allowed(DAY1_MORNING + 3600), features.greeting_allowed(DAY1_MORNING + 3600),
                 features.proactive_allowed(DAY1_MORNING + ft.ICEBREAKER_BLOCKING_SECONDS + 1))
        await features.on_page_closed(DAY1_MORNING + 3700)
        next_day = await features.on_page_load(DAY1_MORNING + 86400)
        return same_day, gates, next_day

    same_day, gates, next_day = _run(scenario())
    end = backend.sent("/api/icebreaker/route/end")[0]["body"]
    assert end["reason"] == "icebreaker_page_exit" and end["_csrf_token"] == "token-1"
    assert features.storage.icebreaker_days["1"]["completed"] is False
    # Back the same day: no round, no icebreaker, and still within two hours of the last step.
    assert not any(item.source in ("tour", "icebreaker") for item in same_day)
    # Two hours from its last step (the line at 08:00), not from the window closing.
    assert gates == (False, False, True)
    # The next day brings round 2 and its icebreaker; day 1's stays unfinished.
    assert "新手引导（第 2 天的）" in ft.render(next_day, character_name=CHARACTER)
    assert any(item.text == "第2天的开场白" for item in next_day)


# ----------------------------------------------------------------- persona


def test_choosing_a_preset_or_skipping_goes_to_the_persona_endpoints():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        shown = await features.on_page_load(DAY1_MORNING)
        chosen = await features.press(_labels(shown)["知心姐姐"], DAY1_MORNING + 10)
        await features.on_page_closed(DAY1_MORNING + 20)
        again = await features.on_page_load(DAY1_MORNING + 86400)
        return chosen, again

    chosen, again = _run(scenario())
    put = backend.sent(f"/api/characters/character/{CHARACTER}/persona-selection", "PUT")[0]["body"]
    assert put == {"preset_id": "empathetic_older_sister", "source": "onboarding", "i18n_language": "zh-CN"}
    assert "你选了「知心姐姐」" in chosen[0].text and not features.pressables.has("persona")
    assert not any(item.source == "persona" for item in again), "chosen once, never offered again"

    backend2 = Backend()
    skipping = _features(backend2)

    async def skip():
        shown = await skipping.on_page_load(DAY1_MORNING)
        return await skipping.press(_labels(shown)["先跳过喵"], DAY1_MORNING + 5)

    _run(skip())
    assert backend2.sent("/api/characters/persona-onboarding-state", "POST")[0]["body"] == {"status": "skipped"}


# --------------------------------------------------------------- settings


def _card(task_id: str = "self-settings:Nana:ss-abc", *, question: dict | None = None) -> dict:
    return {
        "type": "nekopower_question", "task_id": task_id, "lanlan_name": CHARACTER, "question_id": "ss-abc",
        "question": question if question is not None else {
            "id": "ss-abc", "kind": "permission", "category": "self_setting", "options": ["once", "deny"],
            "detail": {"setting_change": {"setting_key": "proactiveMusicEnabled", "risk": "low",
                                          "diffs": [{"field": "proactiveMusicEnabled", "before": True, "after": False}]}},
        },
    }


def test_a_settings_card_is_shown_pressed_and_withdrawn_the_page_way():
    backend = Backend()
    features = _features(backend)
    features.storage.settle_round(1, dt.date(2027, 3, 1))
    backend.onboarding = "completed"

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        answered = await features.press(_labels(card)["只这一次"], DAY1_MORNING + 5)
        # The server withdraws the card it answered: nothing more to see.
        features.page._ui_frames.append({**_card(), "question": None})
        quiet = await features.take_frames(DAY1_MORNING + 6)
        # Another card withdrawn while still up (it expired): she sees it go.
        features.page._ui_frames.append(_card("self-settings:Nana:ss-def"))
        await features.take_frames(DAY1_MORNING + 7)
        features.page._ui_frames.append({**_card("self-settings:Nana:ss-def"), "question": None})
        gone = await features.take_frames(DAY1_MORNING + 130)
        # Other commissions' questions are not the chat page's to answer here.
        features.page._ui_frames.append({**_card("task-42"), "question": {"id": "q"}})
        other = await features.take_frames(DAY1_MORNING + 131)
        return card, answered, quiet, gone, other

    card, answered, quiet, gone, other = _run(scenario())
    assert "「调整设置」：音乐推荐 开启 → 关闭" in card[0].text
    post = [item for item in backend.requests if item["path"].startswith("/api/agent/commissions/")][0]
    assert post["path"] == "/api/agent/commissions/self-settings:Nana:ss-abc/answer"
    assert post["body"] == {"question_id": "ss-abc", "choice": "once"} and post["csrf"] == "token-1"
    assert "改好了（音乐推荐 开启 → 关闭）" in answered[0].text
    assert quiet == [] and "收起了" in gone[0].text and other == []
    assert [entry["what"] for entry in features.take_log()][-1] == "other_question"


@pytest.mark.parametrize(
    "outcome, says", [("declined", "没有改"), ("stale", "已经失效"), ("conflict", "已经失效"), ("failed", "出错了")]
)
def test_what_she_sees_after_answering_follows_the_outcome(outcome, says):
    backend = Backend()
    backend.answer_outcome = outcome
    features = _features(backend)

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        return await features.press(_labels(card)["拒绝" if outcome == "declined" else "只这一次"], DAY1_MORNING + 5)

    assert says in _run(scenario())[0].text


def test_a_card_waiting_from_before_is_shown_when_the_page_loads():
    backend = Backend()
    backend.onboarding = "completed"
    row = _card()
    backend.questions = [{"task_id": row["task_id"], "title": "t", "question": row["question"], "route": None},
                         {"task_id": "task-9", "question": {"id": "x"}}]
    features = _features(backend)
    shown = _run(features.on_page_load(DAY1_MORNING))
    assert sum(item.source == "settings" for item in shown) == 1


def test_changed_settings_change_the_proactive_request_as_the_page_builds_it():
    backend = Backend()
    features = _features(backend, enabled_modes=("video", "music", "meme"), base_interval_seconds=20.0)
    assert features.proactive_request() == {
        "enabled_modes": ["video", "music", "meme"], "base_interval_seconds": 20.0, "is_music_occupied": False,
        "mini_game_invite_enabled": True, "theater_invite_enabled": True, "vision_chat_enabled": True,
        "vision_interval_seconds": 10.0,
    }

    async def change(**settings):
        backend.settings = settings
        features.page._ui_frames.append({"type": "conversation_settings_changed", "revision": 2, "changed_keys": list(settings)})
        await features.take_frames(DAY1_MORNING)

    _run(change(proactiveMusicEnabled=False, proactiveChatInterval=60))
    request = features.proactive_request()
    assert request["enabled_modes"] == ["video", "meme"] and request["base_interval_seconds"] == 60.0
    _run(change(proactiveChatEnabled=False))
    assert features.proactive_request() is None and not features.proactive_on
    # A mode the run's configuration leaves out stays out unless the settings turn it on.
    plain = _features(Backend(), enabled_modes=("video",))
    assert plain.proactive_request()["enabled_modes"] == ["video"]


def test_the_screen_chat_switch_goes_with_the_request_and_alone_needs_screen_access():
    backend = Backend()
    features = _features(backend, enabled_modes=("video",))
    assert features.proactive_request()["vision_chat_enabled"] is True
    backend.settings = {"proactiveVisionChatEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    assert features.proactive_request()["vision_chat_enabled"] is False
    # Chat about the screen the only thing on: a request only when the page may look at the screen.
    backend.settings = {"proactiveVideoChatEnabled": False, "proactiveMiniGameInviteEnabled": False,
                        "proactiveTheaterInviteEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    assert features.proactive_request() is None
    assert features.proactive_held_until(DAY1_MORNING) == float("inf")
    features.page.vision_enabled = True
    assert features.proactive_request() == {
        "enabled_modes": [], "base_interval_seconds": 15.0, "is_music_occupied": False,
        "mini_game_invite_enabled": False, "theater_invite_enabled": False, "vision_chat_enabled": True,
        "vision_interval_seconds": 10.0,
    }
    backend.settings = {**backend.settings, "proactiveVisionChatEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    assert features.proactive_request() is None


def test_the_screen_chat_interval_in_the_settings_goes_with_the_request():
    backend = Backend()
    features = _features(backend, enabled_modes=("video",))
    assert features.proactive_request()["vision_interval_seconds"] == 10.0
    # NEKO was asked to look at the screen less often.
    backend.settings = {"proactiveVisionInterval": 600}
    _run(features.read_settings(DAY1_MORNING))
    assert features.proactive_request()["vision_interval_seconds"] == 600.0
    # Not one the server stores (it allows 1 to 3600 seconds): the sandbox falls back to the page's default,
    # where the page would take the value as it is.
    backend.settings = {"proactiveVisionInterval": 0}
    _run(features.read_settings(DAY1_MORNING))
    assert features.proactive_request()["vision_interval_seconds"] == 10.0


# ---------------------------------------------------------- recommendations


ANSWER = {
    "success": True, "action": "chat", "turn_id": "t1", "source_mode": "music",
    "proactive_recommendations": [
        {"id": "r-video", "category": "video", "state": "pending", "content": {"title": "猫猫合集", "source": "B站", "url": "https://v.example/1"}},
        {"id": "r-meme", "category": "meme", "state": "pending", "content": {"title": "震惊猫", "source": "x", "url": "https://m.example/1.gif"}},
        {"id": "r-vision", "category": "vision", "state": "pending", "content": {"title": "", "source": "", "url": ""}},
    ],
    "music_recommendation": {"id": "m-1", "track": {"name": "晴天", "artist": "周杰伦", "url": TRACK_URL, "cover": ""}, "state": "pending"},
}


def test_cards_of_a_proactive_answer_are_shown_and_reported_as_shown():
    backend = Backend()
    features = _features(backend)
    shown = _run(features.on_proactive_answer(ANSWER, DAY1_MORNING))
    text = ft.render(shown, character_name=CHARACTER)
    assert "推荐卡片（视频·B站）：「猫猫合集」" in text and "表情包：「震惊猫」" in text
    assert "《晴天》— 周杰伦" in text and "10 秒后自动播放" in text
    events = {item["path"].split("/")[4]: item["body"] for item in backend.requests if item["path"].endswith("/events")}
    assert set(events) == {"r-video", "r-meme", "m-1"}, "the hidden screen card shows nothing"
    assert all(body["kind"] == "shown" and len(body["event_id"]) == 32 for body in events.values())
    assert events["m-1"]["occurred_at"] == DAY1_MORNING
    labels = _labels(shown)
    assert set(labels) == {"查看", "跳过", "听听看", "这次不听"}, "a meme card has nothing to press"
    # While the song card waits, the page counts the music as taken.
    request = features.proactive_request()
    assert "music" not in request["enabled_modes"] and request["is_music_occupied"] is True
    # Nothing comes of an answer NEKO did not speak on.
    assert _run(features.on_proactive_answer({**ANSWER, "action": "pass"}, DAY1_MORNING)) == []


def test_pressing_a_card_reports_the_decision_and_opens_and_plays_nothing():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer(ANSWER, DAY1_MORNING)
        labels = _labels(shown)
        viewed = await features.press(labels["查看"], DAY1_MORNING + 4)
        listened = await features.press(labels["听听看"], DAY1_MORNING + 5)
        return viewed, listened

    viewed, listened = _run(scenario())
    decided = [(item["path"].split("/")[4], item["body"]["kind"]) for item in backend.requests
               if item["path"].endswith("/events") and item["body"]["kind"] != "shown"]
    assert decided == [("r-video", "accepted"), ("m-1", "accepted")]
    assert backend.sent("/api/proactive/music_card_decision")[0]["body"] == {
        "lanlan_name": CHARACTER, "recommendation_id": "m-1", "decision": "accepted"
    }
    assert "浏览器打开了「猫猫合集」（内容在这里看不到" in viewed[0].text
    assert "这台电脑一直静音，歌其实没有放出来" in listened[0].text
    assert not features.music_occupied
    log = [entry for entry in features.take_log() if entry["what"] == "song_decision"]
    assert log[0]["played"] is False and log[0]["by"] == "press"


def test_a_song_card_left_alone_is_accepted_after_ten_seconds_without_a_manual_decision():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        await features.on_proactive_answer(ANSWER, DAY1_MORNING)
        early = await features.tick(DAY1_MORNING + 9)
        late = await features.tick(DAY1_MORNING + 300)
        return early, late

    early, late = _run(scenario())
    assert early == [] and "自动选了「听听看」：《晴天》" in late[0].text and late[0].at == DAY1_MORNING + 10
    assert "没有放出来" in late[0].text and "开始放" not in late[0].text
    accepted = [item["body"] for item in backend.requests if item["path"] == "/api/proactive/recommendations/m-1/events"][-1]
    assert accepted["kind"] == "accepted" and accepted["reason"] == "countdown_elapsed"
    assert accepted["occurred_at"] == DAY1_MORNING + 10
    assert backend.sent("/api/proactive/music_card_decision") == [], "the page reports only a manual decision there"
    assert not features.pressables.has("music:m-1")


def test_an_expired_card_says_so_and_an_unknown_label_presses_nothing():
    backend = Backend()
    backend.expired = {"r-video"}
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer({**ANSWER, "music_recommendation": None}, DAY1_MORNING)
        expired = await features.press(_labels(shown)["跳过"], DAY1_MORNING + 2000)
        unknown = await features.press("b99", DAY1_MORNING + 2001)
        return expired, unknown

    expired, unknown = _run(scenario())
    assert "这张卡片已经过期了" in expired[0].text and "没有 [b99] 可点" in unknown[0].text

    # A category turned off in the settings meanwhile says so, from the error code the endpoint sends.
    backend2 = Backend()
    backend2.disabled = {"r-video"}
    features2 = _features(backend2)

    async def disabled_card():
        shown = await features2.on_proactive_answer({**ANSWER, "music_recommendation": None}, DAY1_MORNING)
        return await features2.press(_labels(shown)["查看"], DAY1_MORNING + 2)

    assert "这类推荐已经在设置里关掉了" in _run(disabled_card())[0].text


def test_closing_the_window_takes_every_card_down():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer(ANSWER, DAY1_MORNING)
        await features.on_page_closed(DAY1_MORNING + 3)
        return shown, await features.tick(DAY1_MORNING + 60)

    shown, ticked = _run(scenario())
    assert features.pressables.groups() == [] and ticked == [] and not features.music_occupied
    assert "没有" in _run(features.press(_labels(shown)["听听看"], DAY1_MORNING + 61))[0].text


# ------------------------------------------------------------ music in replies


def test_a_song_named_in_a_reply_is_searched_like_the_page_does_and_never_played():
    assert ft.music_commands('好呀[play_music: {"name": "晴天", "artist": "周杰伦"}]给你') == [{"name": "晴天", "artist": "周杰伦"}]
    assert ft.music_commands("[play_music: not json] [play_music: {\"artist\": \"x\"}]") == []
    assert ft.strip_music_commands('好呀[play_music: {"name": "晴天"}]') == "好呀"
    assert ft.strip_music_commands("半截[play_music: {\"name") == "半截"
    tracks = [{"name": "晴天（Live）", "artist": "某翻唱", "url": TRACK_URL},
              {"name": "晴天", "artist": "周杰伦", "url": TRACK_URL}]
    assert ft.best_track(tracks, "晴天", "周杰伦")["artist"] == "周杰伦"

    backend = Backend()
    backend.search_results = tracks
    features = _features(backend)
    text, shown = _run(features.on_reply('来一首[play_music: {"name": "晴天", "artist": "周杰伦"}]', DAY1_MORNING))
    assert text == "来一首" and "它给你选了一首《晴天》— 周杰伦要放（这台电脑一直静音，歌其实没有放出来）" in shown[0].text
    assert backend.sent("/api/music/search")[0]["params"] == {"query": "晴天 周杰伦"}
    backend.search_results = []
    _text, missing = _run(features.on_reply('[play_music: {"name": "不存在的歌"}]', DAY1_MORNING))
    assert "找不到歌曲: 不存在的歌" in missing[0].text


# ------------------------------------------------------------ page hooks


def test_the_spoken_line_turn_end_is_not_a_reply_and_feature_frames_are_kept_apart():
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    page._on_message({"type": "system", "data": "turn end", "request_id": "icebreaker-tts-1-abc"})
    assert page.take_unsolicited() == [] and page.message_counts["icebreaker_speech_end"] == 1
    page._on_message({"type": "conversation_settings_changed", "revision": 3, "changed_keys": ["x"]})
    page._on_message({"type": "nekopower_question", "task_id": "self-settings:a", "question": None})
    page._on_message({"type": "reload_page", "message": "{}"})
    assert [frame["type"] for frame in page.take_ui_frames()] == [
        "conversation_settings_changed", "nekopower_question", "reload_page"
    ]
    assert page.take_ui_frames() == []
    # An ordinary turn end with no text is still what it was.
    page._on_message({"type": "system", "data": "turn end", "request_id": "req-1"})
    assert len(page.take_unsolicited()) == 1


def test_a_stale_token_is_read_again_once_as_the_page_does():
    backend = Backend()
    backend.stale_token_once = True
    features = _features(backend)
    status, body = _run(features.page.call("POST", "/api/icebreaker/route/state", json_body={}))
    tokens = [item["csrf"] for item in backend.requests if item["path"] != "/api/config/page_config"]
    assert tokens == ["token-1", "token-2"] and features.page._csrf_token == "token-2"
    assert status == 200

    def down(request):
        raise httpx.ConnectError("gone")

    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    page._http = httpx.AsyncClient(base_url=page.main_url, transport=httpx.MockTransport(down))
    status, body = _run(page.call("GET", "/x"))
    assert status is None and "ConnectError" in body["error"]


def test_features_survive_a_resume_as_the_browser_storage_would():
    backend = Backend()
    features = _features(backend)
    _run(features.on_page_load(DAY1_MORNING))
    kept = json.loads(json.dumps(features.to_dict()))
    resumed = _features(Backend())
    resumed.restore(kept)
    assert resumed.storage == features.storage and resumed.pressables.groups() == []
    assert resumed.pressables.offer("x", [("y", {})])[0].label != "b1"


# ------------------------------------------------------------ after review


def test_a_failed_settings_read_keeps_what_the_page_had():
    backend = Backend()
    features = _features(backend)
    backend.settings = {"proactiveChatEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    assert not features.proactive_on
    backend.settings_read_fails = True
    _run(features.read_settings(DAY1_MORNING + 1))
    assert not features.proactive_on, "a failed read is not a reset to the defaults"
    backend.settings_read_fails = False
    backend.settings = {}
    _run(features.read_settings(DAY1_MORNING + 2))
    assert features.proactive_on, "a read that succeeds with nothing in it is"


def test_an_icebreaker_given_up_ends_its_route_now_or_when_the_window_closes():
    backend = Backend()
    features = _features(backend)
    features._text = lambda key: ""  # the route starts, and its first line cannot be put together
    shown = _run(features.on_page_load(DAY1_MORNING))
    assert not features.icebreaker_active and not any(item.source == "icebreaker" for item in shown)
    ends = backend.sent("/api/icebreaker/route/end")
    assert len(ends) == 1 and ends[0]["body"]["reason"] == "icebreaker_abandoned" and backend.route is None

    # One that will not end at once is ended at the latest when the window closes.
    backend2 = Backend()
    features2 = _features(backend2)
    features2._text = lambda key: ""
    original = backend2._icebreaker

    ended_once = {"refused": False}

    def refuse_end_once(path, body, request):
        if path == "/route/end" and not ended_once["refused"]:
            ended_once["refused"] = True
            return httpx.Response(500, json={"ok": False})
        return original(path, body, request)

    backend2._icebreaker = refuse_end_once
    _run(features2.on_page_load(DAY1_MORNING))
    assert backend2.route is not None and features2._routes_to_end
    _run(features2.on_page_closed(DAY1_MORNING + 30))
    assert backend2.route is None and not features2._routes_to_end
    assert [item["body"]["reason"] for item in backend2.sent("/api/icebreaker/route/end")] == [
        "icebreaker_abandoned", "icebreaker_page_exit"
    ]


def test_typed_text_and_the_answer_to_it_carry_the_chat_boxes_request_id_as_on_the_page():
    backend = Backend()
    features = _features(backend)
    backend.interpretations = [{"action": "respond_and_keep_options", "reply": "嗯嗯", "topic_state": "on_topic"}]

    async def scenario():
        await features.on_page_load(DAY1_MORNING)
        await features.icebreaker_text("你好呀", DAY1_MORNING + 10)

    _run(scenario())
    free = [item["body"] for item in backend.sent("/api/icebreaker/context") if item["body"]["event"]["free_text"]]
    # The page sends both with the chat box's id; that the server may then keep only one is the product's doing.
    assert len(free) == 2 and free[0]["request_id"] == free[1]["request_id"] != ""
    assert free[0]["request_id"].startswith("req-")
    interpret = backend.sent("/api/icebreaker/free-text/interpret")[0]["body"]
    assert interpret["request_id"] == free[0]["request_id"]


def test_feedback_the_store_cannot_take_leaves_the_card_up_and_is_sent_again_the_same():
    backend = Backend()
    backend.unavailable = {"r-video", "m-1"}
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer(ANSWER, DAY1_MORNING)
        labels = _labels(shown)
        first = await features.press(labels["查看"], DAY1_MORNING + 3)
        song = await features.press(labels["听听看"], DAY1_MORNING + 4)
        backend.unavailable = set()
        second = await features.press(labels["查看"], DAY1_MORNING + 5)
        song_again = await features.press(labels["听听看"], DAY1_MORNING + 6)
        return first, song, second, song_again

    first, song, second, song_again = _run(scenario())
    assert "保存失败" in first[0].text and "打开" not in first[0].text
    assert "保存失败" in song[0].text
    assert "浏览器打开了「猫猫合集」" in second[0].text and "选了《晴天》" in song_again[0].text
    video = [item["body"] for item in backend.sent("/api/proactive/recommendations/r-video/events")
             if item["body"]["kind"] == "accepted"]
    # Sent again exactly as it first went: the same id and the same time, not the time of the second press.
    assert len(video) == 2 and video[0] == video[1] and video[0]["occurred_at"] == DAY1_MORNING + 3
    song_events = [item["body"] for item in backend.sent("/api/proactive/recommendations/m-1/events")
                   if item["body"]["kind"] == "accepted"]
    assert len(song_events) == 2 and song_events[0] == song_events[1] and song_events[0]["occurred_at"] == DAY1_MORNING + 4


def test_a_link_is_opened_only_when_the_server_grants_it():
    backend = Backend()
    features = _features(backend)
    original = backend.__call__

    def no_grant(request):
        response = original(request)
        if request.url.path.endswith("/events") and json.loads(request.content)["kind"] == "accepted":
            return httpx.Response(200, json={"success": True, "applied": False, "state": "skipped",
                                             "playback_grant": False, "action_grant": False})
        return response

    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(no_grant))

    async def scenario():
        shown = await features.on_proactive_answer({**ANSWER, "music_recommendation": None}, DAY1_MORNING)
        return await features.press(_labels(shown)["查看"], DAY1_MORNING + 2)

    pressed = _run(scenario())
    assert "打开" not in pressed[0].text and "收起" in pressed[0].text


def test_a_countdown_the_store_cannot_take_is_said_and_not_tried_on_every_tick():
    backend = Backend()
    backend.unavailable = {"m-1"}
    features = _features(backend)

    async def scenario():
        await features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING)
        failed = await features.tick(DAY1_MORNING + 20)
        later = await features.tick(DAY1_MORNING + 40)
        return failed, later

    failed, later = _run(scenario())
    assert "没保存上" in failed[0].text and later == []
    assert features.pressables.has("music:m-1") and features.music_occupied


def test_a_spoken_line_ending_while_a_reply_comes_in_does_not_end_the_reply():
    page = HeadlessFrontend("http://127.0.0.1:1", CHARACTER)
    page._on_message({"type": "gemini_response", "text": "我在", "isNewMessage": True, "request_id": "req-1"})
    page._on_message({"type": "system", "data": "turn end", "request_id": "icebreaker-tts-9-xyz"})
    page._on_message({"type": "gemini_response", "text": "这里", "isNewMessage": False, "request_id": "req-1"})
    page._on_message({"type": "system", "data": "turn end", "request_id": "req-1"})
    (turn,) = page.take_unsolicited()
    assert turn.text == "我在这里" and turn.request_id == "req-1"


def test_a_choice_by_hand_that_did_not_save_stops_the_countdown_as_on_the_page():
    backend = Backend()
    backend.unavailable = {"m-1"}
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING)
        refused = await features.press(_labels(shown)["这次不听"], DAY1_MORNING + 3)
        backend.unavailable = set()
        ticked = await features.tick(DAY1_MORNING + 60)
        return refused, ticked

    refused, ticked = _run(scenario())
    assert "保存失败" in refused[0].text and ticked == []
    kinds = [item["body"]["kind"] for item in backend.sent("/api/proactive/recommendations/m-1/events")]
    assert kinds == ["shown", "skipped"], "no accept the page would not have sent"


def test_a_song_accepted_by_hand_after_the_countdown_failed_sends_the_countdowns_event_again():
    backend = Backend()
    backend.unavailable = {"m-1"}
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING)
        await features.tick(DAY1_MORNING + 20)
        backend.unavailable = set()
        return await features.press(_labels(shown)["听听看"], DAY1_MORNING + 30)

    pressed = _run(scenario())
    accepted = [item["body"] for item in backend.sent("/api/proactive/recommendations/m-1/events")
                if item["body"]["kind"] == "accepted"]
    assert len(accepted) == 2 and accepted[0] == accepted[1]
    assert accepted[0]["reason"] == "countdown_elapsed" and accepted[0]["occurred_at"] == DAY1_MORNING + 10
    assert "选了《晴天》" in pressed[0].text


def test_a_settings_answer_that_did_not_get_through_leaves_the_card_to_press_again():
    backend = Backend()
    backend.answer_outcome = "unavailable"
    features = _features(backend)

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        label = _labels(card)["只这一次"]
        refused = await features.press(label, DAY1_MORNING + 5)
        backend.answer_outcome = "accepted"
        again = await features.press(label, DAY1_MORNING + 8)
        return refused, again

    refused, again = _run(scenario())
    assert "没送出去" in refused[0].text and "卡片还在" in refused[0].text
    assert "改好了" in again[0].text and not features.pressables.has("settings:self-settings:Nana:ss-abc")
    assert len([item for item in backend.requests if item["path"].endswith("/answer")]) == 2


@pytest.mark.parametrize("still_waiting, card_stays, says", [(True, True, "刚才看它还在等答复"), (False, False, "不知道改没改成")])
def test_an_answer_of_unknown_fate_is_looked_into_like_the_page_does(still_waiting, card_stays, says):
    backend = Backend()
    backend.answer_outcome = "drop"
    row = _card()
    if still_waiting:
        backend.questions = [{"task_id": row["task_id"], "title": "t", "question": row["question"], "route": None}]
    features = _features(backend)

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        return await features.press(_labels(card)["只这一次"], DAY1_MORNING + 5)

    pressed = _run(scenario())
    assert says in pressed[0].text
    assert features.pressables.has("settings:self-settings:Nana:ss-abc") is card_stays
    assert backend.sent("/api/agent/questions"), "it read what still waits"


@pytest.mark.parametrize("still_waiting", [True, False])
def test_an_answer_whose_fate_cannot_even_be_looked_into_greys_the_card_until_it_can(still_waiting):
    backend = Backend()
    backend.answer_outcome = "drop"
    backend.questions_unreadable = True
    features = _features(backend)
    row = _card()

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        pressed = await features.press(_labels(card)["只这一次"], DAY1_MORNING + 5)
        meanwhile = await features.tick(DAY1_MORNING + 30)
        backend.questions_unreadable = False
        backend.questions = (
            [{"task_id": row["task_id"], "title": "t", "question": row["question"], "route": None}] if still_waiting else []
        )
        known = await features.tick(DAY1_MORNING + 60)
        return pressed, meanwhile, known

    pressed, meanwhile, known = _run(scenario())
    assert "不知道送到没有" in pressed[0].text and "卡片先灰着" in pressed[0].text
    # Greyed: nothing to press while its fate is not known, and nothing said while it is still not known.
    assert meanwhile == []
    if still_waiting:
        assert "又能点了" in known[0].text and "只这一次" in _labels(known)
    else:
        assert "不知道改没改成" in known[0].text and not features.pressables.groups()
    assert len([item for item in backend.requests if item["path"].endswith("/answer")]) == 1


def test_an_accepted_song_keeps_the_music_taken_for_a_songs_length_though_nothing_plays():
    backend = Backend()
    features = _features(backend)

    async def scenario():
        shown = await features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING)
        await features.press(_labels(shown)["听听看"], DAY1_MORNING + 4)

    _run(scenario())
    during = features.proactive_request(DAY1_MORNING + 60)
    after = features.proactive_request(DAY1_MORNING + 4 + ft.MUSIC_ASSUMED_PLAY_SECONDS + 1)
    assert "music" not in during["enabled_modes"] and during["is_music_occupied"] is True
    assert "music" in after["enabled_modes"] and after["is_music_occupied"] is False
    # Without a time only a waiting card counts; closing the window stops the player.
    assert features.proactive_request()["is_music_occupied"] is False
    _run(features.on_page_closed(DAY1_MORNING + 70))
    assert features.proactive_request(DAY1_MORNING + 71)["is_music_occupied"] is False


def test_the_same_card_coming_again_leaves_a_greyed_card_greyed_and_a_card_up_as_it_is():
    backend = Backend()
    backend.answer_outcome = "drop"
    backend.questions_unreadable = True
    features = _features(backend)

    async def scenario():
        features.page._ui_frames.append(_card())
        card = await features.take_frames(DAY1_MORNING)
        label = _labels(card)["只这一次"]
        await features.press(label, DAY1_MORNING + 5)
        # The page reconnects and the server sends the waiting card again: still greyed, nothing to press.
        features.page._ui_frames.append(_card())
        again = await features.take_frames(DAY1_MORNING + 20)
        return again

    again = _run(scenario())
    assert again == [] and not features.pressables.groups()
    assert features._settings_cards["self-settings:Nana:ss-abc"]["unsure"] is True

    up = _features(Backend())

    async def twice():
        up.page._ui_frames.append(_card())
        first = await up.take_frames(DAY1_MORNING)
        up.page._ui_frames.append(_card())
        return first, await up.take_frames(DAY1_MORNING + 1)

    first, second = _run(twice())
    assert len(first) == 1 and second == [] and _labels(first)["只这一次"] == "b1"
    assert up.pressables.get("b1") is not None


# ------------------------------------------------------------ third round


def test_a_failed_read_of_the_icebreakers_files_is_tried_again_on_the_next_load():
    backend = Backend()
    original = backend.__call__
    failing = {"on": True}

    def flaky(request):
        if failing["on"] and request.url.path == ft.ICEBREAKER_SCRIPT_URL:
            return httpx.Response(503, json={"error": "busy"})
        return original(request)

    features = _features(backend)
    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(flaky))
    first = _run(features.on_page_load(DAY1_MORNING))
    assert not any(item.source == "icebreaker" for item in first)
    _run(features.on_page_closed(DAY1_MORNING + 60))
    failing["on"] = False
    second = _run(features.on_page_load(DAY1_MORNING + 86400))
    assert any(item.text == "第2天的开场白" for item in second)


@pytest.mark.parametrize("language, file", [
    ("zh-CN", "zh-CN"), ("zh", "zh-CN"), ("zh-HK", "zh-TW"), ("en-US", "en"), ("en", "en"), ("ja-JP", "ja"),
    ("pt-BR", "pt"), ("", "zh-CN"),
])
def test_the_icebreakers_language_file_is_named_the_way_the_page_names_it(language, file):
    assert ft.icebreaker_locale(language) == file


def test_a_language_file_that_cannot_be_read_falls_back_to_zh_cn_as_on_the_page():
    backend = Backend()
    features = _features(backend, language="en-US")
    shown = _run(features.on_page_load(DAY1_MORNING))
    asked = [item["path"] for item in backend.requests if "/icebreaker/locales/" in item["path"]]
    # The stand-in has no en.json: the page reads en.json first, then zh-CN.json.
    assert asked == ["/static/tutorial/icebreaker/locales/en.json", "/static/tutorial/icebreaker/locales/zh-CN.json"]
    assert any(item.text == "第1天的开场白" for item in shown)


def test_a_skip_of_the_presets_that_did_not_save_leaves_the_window_up():
    backend = Backend()
    features = _features(backend)
    original = backend.__call__

    def refuse(request):
        if request.method == "POST" and request.url.path == "/api/characters/persona-onboarding-state":
            return httpx.Response(503, json={"success": False})
        return original(request)

    shown = _run(features.on_page_load(DAY1_MORNING))
    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(refuse))
    skipped = _run(features.press(_labels(shown)["先跳过喵"], DAY1_MORNING + 5))
    assert "没保存上" in skipped[0].text and features.pressables.has("persona")
    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(backend))
    chosen = _run(features.press(_labels(shown)["知心姐姐"], DAY1_MORNING + 9))
    assert "你选了「知心姐姐」" in chosen[0].text and not features.pressables.has("persona")


def test_a_song_the_server_had_decided_otherwise_is_put_down_as_that_and_takes_no_music():
    backend = Backend()
    features = _features(backend)
    original = backend.__call__

    def kept_skipped(request):
        if request.url.path.endswith("/m-1/events") and json.loads(request.content)["kind"] == "accepted":
            return httpx.Response(200, json={"success": True, "applied": False, "state": "skipped",
                                              "playback_grant": False, "action_grant": False})
        return original(request)

    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(kept_skipped))
    shown = _run(features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING))
    pressed = _run(features.press(_labels(shown)["听听看"], DAY1_MORNING + 4))
    assert "之前已经定成「这次不听」" in pressed[0].text
    assert features.proactive_request(DAY1_MORNING + 60)["is_music_occupied"] is False


def test_with_music_the_only_mode_the_hold_ends_when_the_song_would_and_settings_off_hold_for_good():
    backend = Backend()
    features = _features(backend, enabled_modes=("music",))
    backend.settings = {"proactiveMiniGameInviteEnabled": False, "proactiveTheaterInviteEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    shown = _run(features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING))
    # A card counting down: held until its ten seconds are up.
    assert features.proactive_held_until(DAY1_MORNING + 1) == DAY1_MORNING + ft.MUSIC_COUNTDOWN_SECONDS
    _run(features.press(_labels(shown)["听听看"], DAY1_MORNING + 4))
    assert features.proactive_held_until(DAY1_MORNING + 5) == DAY1_MORNING + 4 + ft.MUSIC_ASSUMED_PLAY_SECONDS
    assert features.proactive_held_until(DAY1_MORNING + 4 + ft.MUSIC_ASSUMED_PLAY_SECONDS) is None
    backend.settings = {"proactiveChatEnabled": False}
    _run(features.read_settings(DAY1_MORNING + 300))
    assert features.proactive_held_until(DAY1_MORNING + 300) == float("inf")


def test_setting_names_that_could_not_be_read_are_read_again_for_the_next_card():
    backend = Backend()
    backend.page_locale_failures = 1
    features = _features(backend)
    assert _run(features._setting_name("proactiveMusicEnabled")) == "proactiveMusicEnabled"
    assert _run(features._setting_name("proactiveMusicEnabled")) == "音乐推荐"
    assert _run(features._setting_name("proactive.mode")) == "主动搭话模式"
    assert len(backend.sent("/static/locales/zh-CN.json")) == 2


def test_a_song_card_gone_by_the_time_its_countdown_ran_out_says_so():
    backend = Backend()
    features = _features(backend)
    _run(features.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING))
    backend.expired.add("m-1")
    shown = _run(features.tick(DAY1_MORNING + ft.MUSIC_COUNTDOWN_SECONDS))
    assert len(shown) == 1 and "这首推荐已经失效了，卡片收起了" in shown[0].text
    assert not features.music_occupied and not features.pressables.groups()


def test_a_context_write_that_fails_is_noted_and_the_icebreaker_goes_on_as_on_the_page():
    backend = Backend()
    backend.context_fails_from = 1  # every line after the route started is refused, as a plain failure
    features = _features(backend)
    shown = _run(features.on_page_load(DAY1_MORNING))
    assert features.icebreaker_active and any(item.kind == ft.NEKO_LINE for item in shown)
    assert any(entry["what"] == "icebreaker_context_failed" for entry in features.log)
    assert not backend.sent("/api/icebreaker/route/end")
    # What she types is asked about all the same; it is only not in the conversation.
    backend.interpretations = [{"action": "respond_and_keep_options", "reply": "嗯嗯", "topic_state": "on_topic"}]
    shown = _run(features.icebreaker_text("随便", DAY1_MORNING + 5))
    assert features.last_text_written is False and backend.sent("/api/icebreaker/free-text/interpret")
    assert any(item.text == "嗯嗯" for item in shown) and features.icebreaker_active


def test_a_session_the_server_says_is_over_is_dropped_and_its_route_left_alone():
    backend = Backend()
    backend.stale_context = True
    features = _features(backend)
    shown = _run(features.on_page_load(DAY1_MORNING))
    assert not features.icebreaker_active and not any(item.source == "icebreaker" for item in shown)
    failed = [entry for entry in features.log if entry["what"] == "icebreaker_failed"]
    assert failed and failed[0]["reason"] == "stale_session"
    assert not backend.sent("/api/icebreaker/route/end") and not features._routes_to_end


def test_recommendation_cards_are_offered_as_the_page_offers_them():
    backend = Backend()
    features = _features(backend)
    answer = {
        "success": True, "action": "chat", "source_mode": "chat",
        "proactive_recommendations": [
            {"id": "r-odd", "category": "horoscope", "content": {"title": "星座", "url": "https://h.example/1"}},
            {"id": "r-none", "content": {"title": "没写种类", "url": "https://n.example/1"}},
            {"id": "r-login", "category": "news", "content": {"title": "带密码", "url": "https://u:p@x.example/1"}},
        ],
        "music_recommendation": ANSWER["music_recommendation"],
    }
    shown = _run(features.on_proactive_answer(answer, DAY1_MORNING))
    no_link = {"success": True, "action": "chat", "source_mode": "chat", "proactive_recommendations": [
        {"id": "r-nolink", "category": "video", "content": {"title": "没链接", "url": ""}},
    ]}
    shown += _run(features.on_proactive_answer(no_link, DAY1_MORNING))
    # None of these is shown, nor reported shown; and a song comes only with a message that came from music.
    assert shown == [] and not [path for path in backend.paths() if path.endswith("/events")]
    assert not features.music_occupied
    observed = {"success": True, "action": "chat", "source_mode": "vision", "proactive_recommendations": [
        {"id": "r-seen", "category": "vision", "content": {"title": "你在改活动页的海报", "url": ""}},
    ]}
    shown = _run(features.on_proactive_answer(observed, DAY1_MORNING + 1))
    # What NEKO saw on the screen is a card of its own, delivered as it is: shown, nothing to press.
    assert len(shown) == 1 and "你在改活动页的海报" in shown[0].text and "[b" not in shown[0].text
    assert [item["body"]["kind"] for item in backend.sent("/api/proactive/recommendations/r-seen/events")] == ["shown"]


def test_a_choice_the_page_could_not_record_puts_the_answers_up_again_and_a_stale_one_drops_the_session():
    backend = Backend()
    features = _features(backend)
    shown = _run(features.on_page_load(DAY1_MORNING))
    # The route is gone on the server: lines and choices fail, as plain failures to the page.
    backend.route = None
    again = _run(features.press(_labels(shown)["选甲"], DAY1_MORNING + 5))
    assert features.icebreaker_active and any(item.source == "icebreaker" and "可以点" in item.text for item in again)
    assert len(backend.sent("/api/icebreaker/choice")) == 2, "tried once more"
    # A stale_session skip on the first answer drops the session at once, with no second try.
    backend2 = Backend()
    features2 = _features(backend2)
    shown2 = _run(features2.on_page_load(DAY1_MORNING))
    original = backend2._icebreaker

    def stale_choice(path, body, request):
        if path == "/choice":
            return httpx.Response(200, json={"ok": True, "skipped": "stale_session", "handled": False})
        return original(path, body, request)

    backend2._icebreaker = stale_choice
    _run(features2.press(_labels(shown2)["选甲"], DAY1_MORNING + 5))
    assert not features2.icebreaker_active and len(backend2.sent("/api/icebreaker/choice")) == 1


def test_links_the_page_would_not_open_and_blank_titles():
    assert ft.content_url("https://v.example/1") == "https://v.example/1"
    for link in ("https://x.example:99999/1", "https://bad host.example/1", "ftp://x.example/1", "https://u:p@x.example/",
                 "javascript:alert(1)", "", None):
        assert ft.content_url(link) == "", link
    backend = Backend()
    features = _features(backend)
    shown = _run(features.on_proactive_answer({"success": True, "action": "chat", "source_mode": "chat",
        "proactive_recommendations": [{"id": "r-blank", "category": "video", "content": {"title": "  ", "url": "https://v.example/2"}}],
    }, DAY1_MORNING))
    assert "「（没有标题）」" in shown[0].text


def test_a_song_card_counts_as_music_taken_until_it_expires_and_a_song_plays_only_on_a_grant():
    backend = Backend()
    features = _features(backend, enabled_modes=("music",))
    backend.settings = {"proactiveMiniGameInviteEnabled": False, "proactiveTheaterInviteEnabled": False}
    _run(features.read_settings(DAY1_MORNING))
    expires = DAY1_MORNING + 1800
    answer = {**ANSWER, "proactive_recommendations": [],
              "music_recommendation": {**ANSWER["music_recommendation"], "expires_at": expires}}
    shown = _run(features.on_proactive_answer(answer, DAY1_MORNING))
    assert features.music_taken(DAY1_MORNING + 5) and not features.music_taken(expires)
    # A decision that could not be saved leaves the card up: it holds the music until it expires, not for good.
    backend.unavailable.add("m-1")
    _run(features.press(_labels(shown)["听听看"], DAY1_MORNING + 4))
    assert features.proactive_held_until(DAY1_MORNING + 60) == expires
    # Saved, but the server granted no playback (it kept an earlier decision): nothing plays, nothing is taken.
    backend2 = Backend()
    features2 = _features(backend2)
    original = backend2.__call__

    def no_grant(request):
        response = original(request)
        if request.url.path.endswith("/events") and b"accepted" in request.content:
            body = json.loads(response.content)
            return httpx.Response(200, json={**body, "playback_grant": False})
        return response

    features2.page._http = httpx.AsyncClient(base_url=features2.page.main_url, transport=httpx.MockTransport(no_grant))
    shown2 = _run(features2.on_proactive_answer({**ANSWER, "proactive_recommendations": []}, DAY1_MORNING))
    _run(features2.press(_labels(shown2)["听听看"], DAY1_MORNING + 4))
    assert not features2.music_taken(DAY1_MORNING + 10)


def test_a_song_search_that_fails_says_what_the_page_says():
    backend = Backend()
    features = _features(backend)
    original = backend.__call__

    def failing(request):
        if request.url.path == "/api/music/search":
            return httpx.Response(200, json={"success": False, "error": "netease down"})
        return original(request)

    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(failing))
    _text, shown = _run(features.on_reply('[play_music: {"name": "晴天"}]', DAY1_MORNING))
    assert "netease down" in shown[0].text and "找不到歌曲" not in shown[0].text

    tried = []
    backend.search_results = [{"name": "稻香", "artist": "周杰伦", "url": TRACK_URL}]

    def first_throws(request):
        if request.url.path == "/api/music/search":
            tried.append(request.url.params.get("query"))
            if len(tried) == 1:
                raise httpx.ConnectError("gone")
        return original(request)

    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(first_throws))
    _text, shown = _run(features.on_reply('[play_music: {"name": "晴天"}] [play_music: {"name": "稻香"}]', DAY1_MORNING))
    # A search that throws is caught for that song alone: nothing is said of it, and the next one is searched for.
    assert tried == ["晴天", "稻香"] and len(shown) == 1 and "稻香" in shown[0].text


def test_a_song_a_reply_names_and_the_page_finds_takes_the_music():
    backend = Backend()
    backend.search_results = [{"name": "晴天", "artist": "周杰伦", "url": TRACK_URL}]
    features = _features(backend)
    assert not features.music_taken(DAY1_MORNING)
    _run(features.on_reply('[play_music: {"name": "晴天", "artist": "周杰伦"}]', DAY1_MORNING))
    # The page plays it: the next request leaves the music out, as while a card's song plays.
    assert features.music_taken(DAY1_MORNING + 5) and features.proactive_request(DAY1_MORNING + 5)["is_music_occupied"]
    assert not features.music_taken(DAY1_MORNING + ft.MUSIC_ASSUMED_PLAY_SECONDS + 1)


def test_a_card_refused_while_the_store_is_full_stays_up_and_one_refused_for_good_goes():
    assert ft.refused_for_good(409, {"error_code": "recommendation_expired"})
    assert ft.refused_for_good(422, {"error_code": "invalid_event"})
    assert not ft.refused_for_good(409, {"error_code": "feedback_capacity_reached"})
    assert not ft.refused_for_good(409, {"error_code": "feedback_upload_capacity_reached"})
    assert not ft.refused_for_good(503, {"error_code": "feedback_unavailable"})
    backend = Backend()
    features = _features(backend)
    original = backend.__call__
    full = {"on": True}

    def store_full(request):
        if full["on"] and request.url.path.endswith("/events") and b'"shown"' not in request.content:
            return httpx.Response(409, json={"success": False, "error_code": "feedback_capacity_reached"})
        return original(request)

    features.page._http = httpx.AsyncClient(base_url=features.page.main_url, transport=httpx.MockTransport(store_full))
    shown = _run(features.on_proactive_answer(ANSWER, DAY1_MORNING))
    pressed = _run(features.press(_labels(shown)["查看"], DAY1_MORNING + 2))
    # Full for now: the card stays, to be answered again.
    assert "保存失败" in pressed[0].text and "r-video" in features._recommendations
    song = _run(features.press(_labels(shown)["听听看"], DAY1_MORNING + 3))
    assert "保存失败" in song[0].text and features.music_occupied
