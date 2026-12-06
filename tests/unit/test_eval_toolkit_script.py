# -*- coding: utf-8 -*-
"""The toolkit evaluation script runs end to end against scripted fake models."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def _script():
    spec = importlib.util.spec_from_file_location("eval_toolkit", REPO_ROOT / "scripts" / "eval_toolkit.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fixtures_cover_every_locale_and_action():
    script = _script()
    actions, judge = script.load_cases()
    assert {case["lang"] for case in actions} == set(script.LOCALES)
    assert {case["lang"] for case in judge} == set(script.LOCALES)
    assert {case["expect"] for case in actions} == {"music.play", "music.stop", "music.status", "none"}
    assert {case["expect_scope"] for case in judge} == {"builtin", "external", "none"}
    for lang in script.LOCALES:
        expects = {case["expect"] for case in actions if case["lang"] == lang}
        assert expects == {"music.play", "music.stop", "music.status", "none"}, lang
        assert any(case["expect_scope"] == "builtin" for case in judge if case["lang"] == lang), lang
    assert len({case["id"] for case in actions}) == len(actions)
    for case in actions:
        if case["expect"] == "music.play":
            assert case.get("song"), case["id"]


def test_the_dry_run_scores_a_perfect_fake_as_perfect(capsys):
    script = _script()
    action_llm, judge_llm = script.dry_models()
    report = asyncio.run(script.run(action_llm, judge_llm, langs=script.LOCALES, repeat=1, show=2))
    assert report["action_correct"] == report["actions"] > 0
    assert report["judge_scope_correct"] == report["judge_cases"] > 0
    assert report["builtin_dispatched"] == 0
    # The turn check runs exactly for the turns without an acting call.
    assert report["turn_check_triggers"] == sum(1 for c in script.load_cases()[0] if not script.acts(c["expect"]))
    out = capsys.readouterr().out
    assert "action accuracy:" in out and "builtin sent to an agent" in out


def test_a_wrong_model_is_scored_as_wrong():
    script = _script()

    def always_stop(_user_text):
        return "music.stop", {}

    def always_external(user_text):
        return {"verdict": "promised", "task": user_text, "scope": "external"}

    report = asyncio.run(script.run(
        script.ScriptedActionModel(always_stop), script.ScriptedJudgeModel(always_external),
        langs=("zh", "en"), repeat=1, show=0,
    ))
    assert report["action_correct"] < report["actions"]
    assert report["turn_check_triggers"] == 0  # stop acts, so nothing is checked afterwards
    assert report["builtin_dispatched"] == report["builtin_cases"] > 0
    assert ("music.play", "music.stop") in report["confusion"]


def test_unparseable_arguments_count_as_invalid():
    script = _script()

    class Broken:
        async def astream(self, messages, **kwargs):
            yield type("C", (), {"content": "", "tool_call_deltas": [{"index": 0, "function": {"name": "toolkit", "arguments": "{oops"}}]})()

    case = {"user": "放一首晴天", "lang": "zh", "expect": "music.play", "song": "晴天"}
    choice, arguments, _reply = asyncio.run(script.pick_action(Broken(), case, script.toolkit_payload("zh")))
    assert choice == "invalid" and arguments == {}
    assert json.dumps(script.toolkit_payload("zh"), ensure_ascii=False)


@pytest.mark.parametrize("raw", ["null", "[]", "3", "\"play\""])
def test_arguments_that_are_not_an_object_count_as_invalid(raw):
    script = _script()

    class Odd:
        async def astream(self, messages, **kwargs):
            yield type("C", (), {"content": "", "tool_call_deltas": [{"index": 0, "function": {"name": "toolkit", "arguments": raw}}]})()

    case = {"user": "放一首晴天", "lang": "zh", "expect": "music.play", "song": "晴天"}
    choice, arguments, _reply = asyncio.run(script.pick_action(Odd(), case, script.toolkit_payload("zh")))
    assert choice == "invalid" and arguments == {}


@pytest.mark.parametrize("named, ok", [("晴天", True), ("晴天 (Live)", True), ("", False), ("晴", False), ("晴天娃娃", False)])
def test_a_song_counts_only_when_the_title_is_named_whole(named, ok):
    script = _script()
    case = {"expect": "music.play", "song": "晴天"}
    assert script.song_ok(case, {"song": named}) is ok


def test_models_share_one_interval():
    script = _script()
    slept: list[float] = []
    now = [0.0]

    async def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    class Model:
        async def complete(self, tier, messages):
            return "{}"

    pacer = script.Pacer(3.0, sleep=sleep, clock=lambda: now[0])
    first = script.Paced(Model(), interval=3.0, retries=0, pacer=pacer)
    second = script.Paced(Model(), interval=3.0, retries=0, pacer=pacer)
    asyncio.run(first.complete("t", []))
    asyncio.run(second.complete("t", []))
    assert slept == [3.0]
    assert (first.calls, second.calls) == (1, 1)


def test_paced_calls_are_spaced_and_429s_retried_with_backoff():
    script = _script()
    slept: list[float] = []
    now = [0.0]

    async def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    class RateLimited(Exception):
        status_code = 429

    class Judge:
        def __init__(self):
            self.attempts = 0

        async def complete(self, tier, messages):
            self.attempts += 1
            if self.attempts == 1:
                raise RateLimited("Too Many Requests")
            return "{}"

    judge = Judge()
    paced = script.Paced(judge, interval=3.0, retries=2, sleep=sleep, clock=lambda: now[0])
    assert asyncio.run(paced.complete("t", [])) == "{}"
    assert judge.attempts == 2 and paced.rate_limited == 1
    # The backoff, then the interval before the retry is already covered by it.
    assert slept == [script.BACKOFF_FIRST_SECONDS]
    asyncio.run(paced.complete("t", []))
    assert slept[-1] == 3.0  # no time passed since the last call: wait the full interval

    class Broken:
        async def complete(self, tier, messages):
            raise ValueError("bad request")

    import pytest as _pytest

    with _pytest.raises(ValueError):
        asyncio.run(script.Paced(Broken(), interval=0, retries=3, sleep=sleep).complete("t", []))


def test_paced_streams_are_replayed_whole():
    script = _script()
    action_llm, _judge = script.dry_models()
    paced = script.Paced(action_llm, interval=0, retries=0)
    case = {"user": "放一首周杰伦的晴天", "lang": "zh", "expect": "music.play", "song": "晴天"}
    choice, arguments, _reply = asyncio.run(script.pick_action(paced, case, script.toolkit_payload("zh")))
    assert choice == "music.play" and arguments["song"] == "晴天" and paced.calls == 1
