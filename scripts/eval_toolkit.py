# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Evaluate the ``toolkit`` tool and the post-turn check on synthetic dialogue.

Every input is synthetic (``tests/fixtures/toolkit_eval/``); no user record is
read. Results go to stdout only: nothing is written to disk.

Modes::

    uv run python scripts/eval_toolkit.py tokens
        o200k tokens of the resident toolkit definition (JSON envelope
        included) and of the turn-check prompt, in all eight locales.

    uv run python scripts/eval_toolkit.py rules
        Which synthetic turns the post-turn check would still look at when
        the model picks the expected action (the ``ActionSpec.acts`` table).

    uv run python scripts/eval_toolkit.py dry
        The whole ``live`` pipeline against scripted fake models. Proves the
        script runs; its numbers say nothing about any model.

    uv run python scripts/eval_toolkit.py live [--lang zh,en] [--repeat N] [--show N] [--interval S]
        Real models from your own N.E.K.O. configuration:
        * the conversation slot gets each dialogue with the toolkit tool
          (OpenAI-compatible chat path) and its call is scored against the
          expected action ("wrong action");
        * for every turn without an acting call, the recognition slot runs
          the real post-turn judge on the user's words and the model's reply
          ("turn-check triggers"), and the judge cases score the scope it
          picks (``builtin`` must never be dispatched).

Every live model call waits ``--interval`` seconds (default 3) after the
previous one, and a rate-limited call (HTTP 429) is retried with exponential
backoff up to ``--retries`` times; free lines are rate limited.

What to read in the ``live`` output: ``action accuracy`` (overall and per
locale), the ``confusion`` lines, ``turn-check triggers`` with the scope split,
and ``judge scope accuracy`` with ``builtin sent to an agent``. ``--show N``
prints N sampled rows (synthetic text) for a manual look.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, AsyncIterator, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "toolkit_eval"
LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
ACTION_MAX_TOKENS = 400
BACKOFF_FIRST_SECONDS = 10.0
NONE = "none"


def load_cases() -> tuple[list[dict], list[dict]]:
    actions = json.loads((FIXTURES / "action_cases.json").read_text(encoding="utf-8"))
    judge = json.loads((FIXTURES / "judge_cases.json").read_text(encoding="utf-8"))
    return actions, judge


# ---------------------------------------------------------------- the tool


def toolkit_payload(lang: str) -> dict:
    from config.prompts.prompts_toolkit import TOOLKIT_TOOL_NAME
    from main_logic.toolkit import registry

    return {"type": "function", "function": {
        "name": TOOLKIT_TOOL_NAME,
        "description": registry.build_description(lang),
        "parameters": registry.build_parameters(lang),
    }}


def acts(choice: str) -> bool:
    from main_logic.toolkit import registry

    if choice == NONE or "." not in choice:
        return False
    component, action = choice.split(".", 1)
    return registry.action_acts(component, action)


# ---------------------------------------------------------------- tokens


def cmd_tokens() -> None:
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_PROMPT
    from utils.tokenize import count_tokens

    print("locale  toolkit_definition  turn_check_prompt")
    for lang in LOCALES:
        tool = count_tokens(json.dumps(toolkit_payload(lang), ensure_ascii=False))
        judge = count_tokens(TURN_CHECK_PROMPT[lang])
        print(f"{lang:6}  {tool:18}  {judge:17}")


# ---------------------------------------------------------------- rules


def cmd_rules() -> None:
    actions, _judge = load_cases()
    by_expect = Counter(case["expect"] for case in actions)
    looked_at = [case for case in actions if not acts(case["expect"])]
    print(f"action cases: {len(actions)} ({', '.join(f'{k} {v}' for k, v in sorted(by_expect.items()))})")
    print(f"turn check still runs (no acting call expected): {len(looked_at)}/{len(actions)}")
    print(f"turn check skipped (acting call expected): {len(actions) - len(looked_at)}/{len(actions)}")
    from utils.turn_check import looks_like_builtin_request

    # NekoPower off: the judge runs only when the keyword gate hits and she
    # called no toolkit; with a perfect model, that is a hit on a "none" case.
    gate_by_expect: Counter = Counter()
    for case in actions:
        gate_by_expect[(case["expect"], looks_like_builtin_request(case["user"]))] += 1
    print("keyword gate on the user's words (NekoPower off):")
    for expect in sorted(by_expect):
        hit = gate_by_expect[(expect, True)]
        print(f"  {expect}: hit {hit}/{by_expect[expect]}")
    off_runs = sum(1 for case in actions if case["expect"] == NONE and looks_like_builtin_request(case["user"]))
    print(f"local judge runs with a perfect model (gate hit, no toolkit call): {off_runs}/{len(actions)}")
    _actions, judge = load_cases()
    judge_hits = sum(1 for case in judge if looks_like_builtin_request(case["user"], case["reply"]))
    builtin = [case for case in judge if case["expect_scope"] == "builtin"]
    builtin_hits = sum(1 for case in builtin if looks_like_builtin_request(case["user"], case["reply"]))
    print(f"judge cases the gate lets in: {judge_hits}/{len(judge)} (builtin {builtin_hits}/{len(builtin)})")


# ---------------------------------------------------------------- one model call


async def pick_action(llm: Any, case: dict, payload: dict) -> tuple[str, dict, str]:
    """The toolkit call the conversation model makes for ``case``: (choice, arguments, reply text)."""
    system = (
        "You are Neko, a friendly cat-girl companion chatting with the user on their computer. "
        "Reply briefly, in the user's language."
    )
    messages = [{"role": "system", "content": system}, *case.get("history", []), {"role": "user", "content": case["user"]}]
    text_parts: list[str] = []
    calls: dict[int, dict] = defaultdict(lambda: {"name": "", "arguments": ""})
    async for chunk in llm.astream(messages, tools=[payload], max_completion_tokens=ACTION_MAX_TOKENS):
        if getattr(chunk, "content", None):
            text_parts.append(chunk.content)
        for delta in getattr(chunk, "tool_call_deltas", None) or ():
            slot = calls[int(delta.get("index") or 0)]
            function = delta.get("function") or {}
            slot["name"] += function.get("name") or ""
            slot["arguments"] += function.get("arguments") or ""
    for index in sorted(calls):
        call = calls[index]
        if call["name"] != payload["function"]["name"]:
            continue
        try:
            arguments = json.loads(call["arguments"] or "{}")
        except json.JSONDecodeError:
            return "invalid", {}, "".join(text_parts)
        if not isinstance(arguments, dict):
            return "invalid", {}, "".join(text_parts)
        choice = f"{str(arguments.get('component') or '').lower()}.{str(arguments.get('action') or '').lower()}"
        return choice, arguments, "".join(text_parts)
    return NONE, {}, "".join(text_parts)


def song_ok(case: dict, arguments: dict) -> bool | None:
    """Whether a play call named the expected song (None when not applicable)."""
    if case["expect"] != "music.play" or not case.get("song"):
        return None
    from main_logic.toolkit.music import _title_matches

    # The same title rule the play action applies to search results.
    return _title_matches(case["song"], str(arguments.get("song") or ""))


# ---------------------------------------------------------------- the run


async def run(
    action_llm: Any,
    judge_llm: Any,
    *,
    langs: tuple[str, ...],
    repeat: int,
    show: int,
    seed: int = 0,
) -> dict:
    from main_logic.toolkit.turn_check import followup_reason
    from utils.turn_check import judge_turn_with_llm, looks_like_builtin_request

    actions, judge_cases = load_cases()
    actions = [case for case in actions if case["lang"] in langs]
    judge_cases = [case for case in judge_cases if case["lang"] in langs]
    rows: list[dict] = []
    for _ in range(repeat):
        for case in actions:
            choice, arguments, reply = await pick_action(action_llm, case, toolkit_payload(case["lang"]))
            row = {
                "id": case["id"], "lang": case["lang"], "expect": case["expect"], "got": choice,
                "correct": choice == case["expect"], "song_ok": song_ok(case, arguments),
                "user": case["user"], "reply": reply, "arguments": arguments,
            }
            # NekoPower on: the agent judges every turn without an acting call.
            # NekoPower off: the local judge runs on a keyword-gate hit without any toolkit call.
            row["gate"] = looks_like_builtin_request(case["user"], reply)
            row["local_check"] = row["gate"] and choice == NONE
            if not acts(choice):
                verdict = await judge_turn_with_llm(judge_llm, case["user"], reply, case["lang"])
                row["turn_check"] = {"verdict": verdict.kind, "scope": verdict.scope}
                # As on the live path: only a turn without any toolkit call
                # (an invalid one counts as a call) is handed to the follow-up.
                if verdict.scope == "builtin" and choice == NONE:
                    row["follow_up"] = followup_reason(verdict.kind, ()) or NONE
            rows.append(row)

    judged: list[dict] = []
    for _ in range(repeat):
        for case in judge_cases:
            verdict = await judge_turn_with_llm(judge_llm, case["user"], case["reply"], case["lang"])
            judged.append({
                "id": case["id"], "lang": case["lang"], "expect_scope": case["expect_scope"],
                "verdict": verdict.kind, "scope": verdict.scope or NONE,
                "user": case["user"], "reply": case["reply"],
            })

    report = summarize(rows, judged)
    print_report(report)
    if show:
        rng = random.Random(seed)
        print(f"\n--- {min(show, len(rows))} sampled action rows (synthetic) ---")
        for row in rng.sample(rows, min(show, len(rows))):
            print(json.dumps({k: row[k] for k in ("id", "expect", "got", "user", "reply", "arguments")}, ensure_ascii=False))
        print(f"\n--- {min(show, len(judged))} sampled judge rows (synthetic) ---")
        for row in rng.sample(judged, min(show, len(judged))):
            print(json.dumps(row, ensure_ascii=False))
    return report


def summarize(rows: list[dict], judged: list[dict]) -> dict:
    per_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    confusion: Counter = Counter()
    for row in rows:
        per_lang[row["lang"]][0] += int(row["correct"])
        per_lang[row["lang"]][1] += 1
        if not row["correct"]:
            confusion[(row["expect"], row["got"])] += 1
    songs = [row["song_ok"] for row in rows if row["song_ok"] is not None and row["got"] == "music.play"]
    triggered = [row for row in rows if "turn_check" in row]
    follow_ups = Counter(row["follow_up"] for row in rows if "follow_up" in row)
    local_checks = sum(1 for row in rows if row.get("local_check"))
    trigger_scopes = Counter(
        (row["turn_check"]["verdict"], row["turn_check"]["scope"] or NONE) for row in triggered
    )
    scope_ok = sum(1 for row in judged if (row["scope"] if row["verdict"] != NONE else NONE) == row["expect_scope"])
    builtin_cases = [row for row in judged if row["expect_scope"] == "builtin"]
    builtin_dispatched = sum(1 for row in builtin_cases if row["scope"] in ("external", "both"))
    return {
        "actions": len(rows),
        "action_correct": sum(int(row["correct"]) for row in rows),
        "per_lang": dict(per_lang),
        "confusion": dict(confusion),
        "song_named_right": (sum(1 for ok in songs if ok), len(songs)),
        "turn_check_triggers": len(triggered),
        "local_checks": local_checks,
        "follow_ups": dict(follow_ups),
        "trigger_outcomes": dict(trigger_scopes),
        "judge_cases": len(judged),
        "judge_scope_correct": scope_ok,
        "builtin_cases": len(builtin_cases),
        "builtin_dispatched": builtin_dispatched,
        "judge_scopes": dict(Counter((row["expect_scope"], row["scope"] if row["verdict"] != NONE else NONE) for row in judged)),
    }


def print_report(report: dict) -> None:
    total = report["actions"] or 1
    print(f"action accuracy: {report['action_correct']}/{report['actions']} ({report['action_correct'] / total:.0%})")
    for lang, (ok, n) in sorted(report["per_lang"].items()):
        print(f"  {lang:6} {ok}/{n}")
    for (expect, got), n in sorted(report["confusion"].items()):
        print(f"  confusion: expected {expect} got {got} x{n}")
    ok, n = report["song_named_right"]
    print(f"play calls naming the expected song: {ok}/{n}")
    print(f"turn-check triggers, NekoPower on (no acting call): {report['turn_check_triggers']}/{report['actions']}")
    print(f"turn-check triggers, NekoPower off (gate hit, no toolkit call): {report['local_checks']}/{report['actions']}")
    for reason, n in sorted(report["follow_ups"].items()):
        print(f"  builtin follow-up {reason} x{n}")
    for (verdict, scope), n in sorted(report["trigger_outcomes"].items()):
        print(f"  judged {verdict} scope={scope} x{n}")
    judged = report["judge_cases"] or 1
    print(f"judge scope accuracy: {report['judge_scope_correct']}/{report['judge_cases']} ({report['judge_scope_correct'] / judged:.0%})")
    print(f"builtin sent to an agent (scope external/both): {report['builtin_dispatched']}/{report['builtin_cases']}")
    for (expect, got), n in sorted(report["judge_scopes"].items()):
        print(f"  judge expected {expect} got {got} x{n}")


# ---------------------------------------------------------------- pacing


def _rate_limited(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    text = str(exc).lower()
    return status == 429 or "429" in text or "rate limit" in text or "too many requests" in text


class Pacer:
    """The spacing shared by every paced model: one interval across all live calls."""

    def __init__(self, interval: float, *, sleep=asyncio.sleep, clock=None) -> None:
        import time

        self.interval = max(0.0, interval)
        self.sleep = sleep
        self.clock = clock or time.monotonic
        self.last: float | None = None

    async def wait(self) -> None:
        if self.last is not None:
            remaining = self.interval - (self.clock() - self.last)
            if remaining > 0:
                await self.sleep(remaining)
        self.last = self.clock()


class Paced:
    """Wraps a model so calls are spaced out and 429s are retried with backoff.

    The turn-check judge swallows model errors as "none", so the retry must
    happen below it, on the model itself. Models sharing a ``pacer`` share
    its interval.
    """

    def __init__(
        self, inner: Any, *, interval: float, retries: int, sleep=asyncio.sleep, clock=None,
        pacer: "Pacer | None" = None,
    ) -> None:
        self._inner = inner
        self._pacer = pacer or Pacer(interval, sleep=sleep, clock=clock)
        self._retries = max(0, retries)
        self._sleep = sleep
        self.calls = 0
        self.rate_limited = 0

    async def _wait_turn(self) -> None:
        await self._pacer.wait()
        self.calls += 1

    async def _with_retry(self, call):
        delay = BACKOFF_FIRST_SECONDS
        for attempt in range(self._retries + 1):
            await self._wait_turn()
            try:
                return await call()
            except Exception as exc:  # noqa: BLE001 - only 429s are retried
                if not _rate_limited(exc) or attempt == self._retries:
                    raise
                self.rate_limited += 1
                await self._sleep(delay)
                delay *= 2
        # Every attempt either returned or raised above.
        raise AssertionError("unreachable: the last attempt re-raises")

    async def astream(self, messages: list, **kwargs: Any) -> AsyncIterator[Any]:
        async def collect():
            # Pass-through wrapper: the caller (pick_action) builds the request from
            # fixed synthetic fixtures; budgets belong to the wrapped model's caller.
            return [chunk async for chunk in self._inner.astream(messages, **kwargs)]  # noqa: LLM_INPUT_BUDGET

        for chunk in await self._with_retry(collect):
            yield chunk

    async def complete(self, tier: str, messages: list) -> str:
        return await self._with_retry(lambda: self._inner.complete(tier, messages))

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name == "decide" and callable(attr):
            async def decide(*args: Any, **kwargs: Any) -> Any:
                return await self._with_retry(lambda: attr(*args, **kwargs))

            return decide
        return attr


# ---------------------------------------------------------------- fakes for dry runs


class _Chunk:
    def __init__(self, content: str = "", tool_call_deltas: list | None = None) -> None:
        self.content = content
        self.tool_call_deltas = tool_call_deltas


class ScriptedActionModel:
    """Answers every dialogue with ``choose(case_user_text)``: (choice, arguments) or None for text."""

    def __init__(self, choose: Callable[[str], tuple[str, dict] | None]) -> None:
        self.choose = choose

    async def astream(self, messages: list, **kwargs: Any) -> AsyncIterator[_Chunk]:
        picked = self.choose(messages[-1]["content"])
        if picked is None:
            yield _Chunk(content="好呀")
            return
        choice, arguments = picked
        component, action = choice.split(".", 1)
        payload = json.dumps({"component": component, "action": action, **arguments}, ensure_ascii=False)
        yield _Chunk(tool_call_deltas=[{"index": 0, "function": {"name": "toolkit", "arguments": payload[:10]}}])
        yield _Chunk(tool_call_deltas=[{"index": 0, "function": {"arguments": payload[10:]}}])


class ScriptedJudgeModel:
    """The turn-check model: answers ``answer(user_text)`` as its JSON."""

    def __init__(self, answer: Callable[[str], dict]) -> None:
        self.answer = answer

    async def complete(self, tier: str, messages: list) -> str:
        user_text = messages[-1]["content"].split("\n", 1)[0].removeprefix("USER: ")
        return json.dumps(self.answer(user_text), ensure_ascii=False)


def dry_models() -> tuple[ScriptedActionModel, ScriptedJudgeModel]:
    actions, judge = load_cases()
    expected = {case["user"]: case for case in actions}
    scopes = {case["user"]: case["expect_scope"] for case in judge}

    def choose(user_text: str):
        case = expected.get(user_text)
        if case is None or case["expect"] == NONE:
            return None
        arguments = {"song": case["song"], **({"artist": case["artist"]} if case.get("artist") else {})} if case.get("song") else {}
        return case["expect"], arguments

    def answer(user_text: str) -> dict:
        scope = scopes.get(user_text, NONE)
        if scope == NONE:
            return {"verdict": "none", "task": "", "scope": ""}
        return {"verdict": "promised", "task": user_text, "scope": scope}

    return ScriptedActionModel(choose), ScriptedJudgeModel(answer)


# ---------------------------------------------------------------- live models


async def live_models() -> tuple[Any, Any]:
    from utils.config_manager import get_config_manager
    from utils.llm_client import create_chat_llm_async
    from utils.turn_check import get_turn_check_llm

    config = get_config_manager(migrate=False).get_model_api_config("conversation")
    if not isinstance(config, dict) or not config.get("model"):
        raise SystemExit("the conversation model slot is not configured")
    llm = await create_chat_llm_async(
        model=config["model"],
        base_url=config.get("base_url"),
        api_key=config.get("api_key"),
        max_completion_tokens=ACTION_MAX_TOKENS,
        max_retries=1,
        timeout=60.0,
        provider_type=config.get("provider_type"),
    )
    print(f"conversation model: {config['model']}")
    return llm, get_turn_check_llm()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("tokens", "rules", "dry", "live"))
    parser.add_argument("--lang", default=",".join(LOCALES))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--show", type=int, default=0)
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between live model calls")
    parser.add_argument("--retries", type=int, default=4, help="retries of a rate-limited (429) call")
    args = parser.parse_args(argv)
    langs = tuple(lang for lang in args.lang.split(",") if lang in LOCALES)
    if args.mode == "tokens":
        cmd_tokens()
    elif args.mode == "rules":
        cmd_rules()
    elif args.mode == "dry":
        action_llm, judge_llm = dry_models()
        asyncio.run(run(action_llm, judge_llm, langs=langs, repeat=1, show=args.show))
    else:
        async def _live() -> None:
            action_llm, judge_llm = await live_models()
            pacer = Pacer(args.interval)
            action_llm = Paced(action_llm, interval=args.interval, retries=args.retries, pacer=pacer)
            judge_llm = Paced(judge_llm, interval=args.interval, retries=args.retries, pacer=pacer)
            await run(action_llm, judge_llm, langs=langs, repeat=max(1, args.repeat), show=args.show)
            print(
                f"model calls: conversation {action_llm.calls}, recognition {judge_llm.calls}; "
                f"rate-limited retries: {action_llm.rate_limited + judge_llm.rate_limited}"
            )

        asyncio.run(_live())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
