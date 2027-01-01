"""Extend the Electron story fixture with one deterministic, offline topic change."""

import argparse
import asyncio
import sys
from pathlib import Path

from fastapi import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "yui15_electron"))
import after_host  # noqa: E402
from story_host import Story, reject  # noqa: E402

browser = after_host.browser
# Synthetic inputs only. The renderer still has to send the sentence through
# the real composer and match the open question before it receives the reply.
TEXT = {
    "zh-CN": ("我去倒杯水，回来再聊。", "好呀，慢慢喝，一会儿见。"),
    "zh-TW": ("我去倒杯水，回來再聊。", "好呀，慢慢喝，等一下見。"),
    "en": ("I'm going to get some water. Talk later.", "Sure, take your time. See you in a bit."),
    "ja": ("水を飲んでくるね。またあとで。", "うん、ゆっくり飲んできてね。またあとで。"),
    "ko": ("물 좀 마시고 올게. 이따 얘기하자.", "응, 천천히 마시고 와. 이따 봐."),
    "ru": ("Пойду за водой. Поговорим позже.", "Хорошо, не спеши. До встречи!"),
    "es": ("Voy por agua. Hablamos al rato.", "Va, sin prisa. Nos vemos en un ratito."),
    "pt": ("Vou pegar água. A gente se fala depois.", "Tá bom, sem pressa. Até daqui a pouco."),
}


class BrowserStory(Story):
    written = False

    def install(self, app, **kwargs):
        super().install(app, **kwargs)
        app.add_api_route("/api/icebreaker/free-text/interpret", self.interpret, methods=["POST"])

        @app.get("/qa/written")
        async def copy():
            return TEXT[self.locale]

    def report(self):
        return {**super().report(), "written": self.written}

    async def interpret(self, request: Request):
        if request.headers.get("origin") != self.origin or request.headers.get("x-csrf-token") != self.csrf:
            return reject("wrong_host")
        data = await request.json()
        if not isinstance(data, dict) or self.written or self.reason or len(self.path) != 1:
            return reject("not_second_round")
        if (data.get("path") != self.path
                or (data.get("session_id"), data.get("tid"), data.get("pid")) != self.session
                or not self.current(data.get("day"), data.get("branch"), data.get("tid"), data.get("pid"))
                or any(data.get(k) != v for k, v in self.identity.items())):
            return reject("wrong_story")
        text, reply = TEXT[self.locale]
        if data.get("user_text") != text:
            return reject("wrong_line")
        self.written = True
        return {"ok": True, "action": "release", "topic_state": "off_topic", "reply": reply}

    def _line(self, day, branch):
        if self.written:
            return TEXT[self.locale][1]
        return super()._line(day, branch)


def fixture(origin, locale, manual):
    return after_host.fixture(origin, locale, manual, story=BrowserStory(locale))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    parser.add_argument("--locale", choices=browser.LANGUAGES, default="zh-CN")
    browser.fixture = fixture
    browser.fixture = after_host.desktop_fixture(browser)
    asyncio.run(browser.run(parser.parse_args()))
