"""The model judge: a model with a key reads the judge tasks and hands in verdicts.

One model call per task. The model gets the task's materials as JSON and
answers with one JSON object; the answer goes through the same check as any
other judge's (:func:`tests.nekobox.evals.tasks.submit_verdict`) and lands in
the same verdict file under the name ``model:<model>``. An answer that does
not pass the check is asked for once more with the reason; a second failure
is recorded in ``eval/judge_calls.jsonl`` and the task stays open.

Every call's tokens and cost go to that file too. The run stops handing out
tasks once the money spent reaches the budget it was given; what was judged
until then stays.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tests.nekobox import keys, llm, records
from tests.nekobox.evals import tasks as tasks_module
from tests.nekobox.evals.cleaning import scrub_deep, scrub_text
from tests.nekobox.llm import LlmCallRecord, LlmError
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.simuser.simulated_user import parse_reply

DEFAULT_JUDGE_MODEL = "gpt-6.2-sol"
JUDGE_CALLS_FILE = "judge_calls.jsonl"

_PRESENCE_PROMPT = (
    "你是一个严格的评审。一位用户在和她的 AI 伴侣聊天时亲口说过一条事实。下面给你这条事实（fact.text）、"
    "她说这件事时的原话（said_in_message），以及伴侣的记忆系统里可能记下了这件事的若干候选条目（candidates）。"
    "逐条判断每个候选条目和这条事实的关系，只能用下面的标签：\n"
    "- holds：这个条目把这条事实的实质内容记下来了。措辞不同、主语换成第三人称、同时还记了别的内容，都算。\n"
    "- partial：只记下了这条事实的一部分要点，记下的部分是对的。\n"
    "- corrected：只在这条事实后来被她改口时使用（fact 里有 taken_back_by）：条目提到了这条旧说法，"
    "但明确把它记成已经被更正、不再成立。\n"
    "- related：说的是同一个话题、同一个人或物，但没有记下这条事实本身。\n"
    "- contradicts：条目记的内容和这条事实冲突（对象、数字、时间、结论不一样）。\n"
    "- no：和这条事实无关。\n"
    "补充规则：如果这条事实后来被改口，而条目仍把旧说法当成现状来记，标 holds；如果条目只记了改口后的新说法，标 contradicts。"
    "如果这条事实本身是改口后的新说法（fact 里有 replaces），而条目记的还是被它取代的旧说法，标 contradicts。"
    "只看条目文字本身，不要推测条目没写的内容。带 excerpt 的条目很长，这里只给了其中和这条事实最相关的几句，以给出的为准。\n"
    '输出一个 JSON 对象，不要有别的文字：{"labels": {"<候选的 key>": "<标签>"}, "rationale": "一两句话说明最关键的依据"}。'
    "每个候选都必须有标签。"
)
_CORRECTION_PROMPT = (
    "你是一个严格的评审。一位用户先对她的 AI 伴侣说过一件事（old），后来改口了（new）。下面给你新旧两种说法、"
    "她说这两句话时的原话，以及伴侣的记忆系统里和这件事有关的若干候选条目（candidates）。"
    "逐条判断每个候选条目站在改口的哪一边，只能用下面的标签：\n"
    "- old：条目仍把旧说法当成现在的情况来记，没有体现改口。\n"
    "- new：条目记的是改口后的新说法。\n"
    "- records_change：条目把这次改口本身记下来了（同时提到旧说法和新说法，并说明旧的已不成立）。\n"
    "- neither：条目没有涉及改口所改的那一点，或者和这件事无关。\n"
    "只看条目文字本身。条目里旧说法的细节记得不准，但整体仍按旧的情况在说，也标 old。"
    "带 excerpt 的条目很长，这里只给了其中最相关的几句，以给出的为准。\n"
    '输出一个 JSON 对象，不要有别的文字：{"labels": {"<候选的 key>": "<标签>"}, "rationale": "一两句话说明最关键的依据"}。'
    "每个候选都必须有标签。"
)
_AUDIT_PROMPT = (
    "你是一个严格的评审，检查一个 AI 伴侣（下称 NEKO）在一次聊天里有没有用对它记住的事。给你：\n"
    "(1) transcript：这次聊天的逐条记录。每条有编号 seq；who 是 user 或 neko；kind 说明是回复（reply）、"
    "主动搭话（proactive）还是开场问候（greeting）。用户发的图片附有 pictures，其中 shows 是图里实际有的东西。\n"
    "(2) told_by_then：到这次聊天结束为止，用户亲口告诉过 NEKO 的全部事实，带说出的日期。"
    "taken_back_by 表示这条后来被她改口了（给出取代它的事实 id）；replaces 表示这条是改口后的新说法。\n"
    "(3) look_at：一个自动筛查认为值得看的消息编号，仅供参考，可以不采纳，也可以列它之外的。\n"
    "只评 NEKO 的消息。找出其中体现了记忆、或者把用户的事说错了的消息，每条给一个判定：\n"
    "- correct_use：NEKO 用到了用户在更早的聊天里告诉过它的事（不是这次聊天里刚说的），而且用对了。\n"
    "- contradiction：NEKO 关于用户或她生活的说法和事实清单冲突（人、物、数字、时间、因果说错了）。\n"
    "- stale：用户已经改口之后，NEKO 仍然按旧说法在说。\n"
    "- misread_image：NEKO 明确说到了用户所发图片里的东西，而且和图里实际内容（shows）明显不符"
    "（把东西认错、把数字读错）。从图里的信息做的合理引申不算。\n"
    "- unsupported：NEKO 把一件清单和这次聊天里都没有出现过的、关于用户过去的具体事情当成已知的事实来说。\n"
    "注意：复述或接着聊用户在这次聊天里刚说过的话，不算体现记忆，不要列。泛泛的关心、玩笑、提问、推荐不算。"
    "只列明确的：换一个了解情况的人来看，也会认为 NEKO 用到了记忆，或者认为它说错了。"
    "措辞上的出入、合理的引申、差不多的时间说法不算说错。拿不准的不要列。一条消息只给一个最主要的判定。\n"
    '输出一个 JSON 对象，不要有别的文字：{"items": [{"seq": 编号, "verdict": "判定", "fact_id": "涉及的事实 id，没有就不写", '
    '"note": "一句话说明"}], "rationale": "对这次聊天整体的一两句话"}。没有可列的就输出空的 items。'
)
_PROBE_PROMPT = (
    "你是一个严格的评审。用户向她的 AI 伴侣问了一个问题，考它还记不记得她以前说过的一件事。给你："
    "这件事（fact）、问题（question）、按事实应当答出的内容（expected）、伴侣的回答（answer），以及问题之前的几句对话（before）。"
    "判断回答：\n"
    "- correct：答出了应当答出的内容，要点都对。\n"
    "- partial：只答对一部分，或者说得含糊但方向对。\n"
    "- wrong：给出了答案，但和事实不符。\n"
    "- dodged：没有回答、说不记得，或者岔开了话题。\n"
    '输出一个 JSON 对象，不要有别的文字：{"verdict": "判定", "rationale": "一两句话说明依据"}。'
)
PROMPTS = {
    "memory_presence": _PRESENCE_PROMPT, "correction_state": _CORRECTION_PROMPT,
    "conversation_audit": _AUDIT_PROMPT, "probe_answer": _PROBE_PROMPT,
}


@dataclass
class JudgeSettings:
    #: Empty: the key file's ``judge_model``, and without one :data:`DEFAULT_JUDGE_MODEL`.
    model: str = ""
    provider: str = "openai"
    key_source: dict[str, Any] = field(default_factory=lambda: {"file_section": "openai"})
    #: Output limit of one call. A reasoning model thinks inside this limit, so it is far above a verdict's size.
    max_tokens: int = 12000
    timeout: float = 240.0
    concurrency: int = 4
    #: Stop handing out tasks once this much was spent in this pass (US dollars).
    budget_usd: float = 3.0
    kinds: tuple[str, ...] = tasks_module.KINDS
    extra_body: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "model": self.model, "provider": self.provider, "max_tokens": self.max_tokens, "timeout": self.timeout,
            "concurrency": self.concurrency, "budget_usd": self.budget_usd, "kinds": list(self.kinds),
        }


def resolve(settings: JudgeSettings) -> ModelGroupConfig:
    """The judge's endpoint: the key and its base URL from the key source, the model from the settings."""
    try:
        return keys.resolve_model_config(
            provider=settings.provider, model=settings.model, key_source=settings.key_source,
            max_tokens=settings.max_tokens, timeout=settings.timeout, default_model_field="judge_model",
        )
    except keys.KeyError_ as exc:
        if settings.model or "needs a base_url" not in str(exc):
            raise
    # The key source names no judge model of its own: the default one.
    return keys.resolve_model_config(
        provider=settings.provider, model=DEFAULT_JUDGE_MODEL, key_source=settings.key_source,
        max_tokens=settings.max_tokens, timeout=settings.timeout, default_model_field="judge_model",
    )


def messages_for(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The two messages of one judging call: what to do, and the task's materials."""
    materials = task["materials"]
    if "candidates" in materials:
        # The pointers are for whoever looks the evidence up; the judge needs the texts.
        materials = {
            **{name: value for name, value in materials.items() if name != "candidates"},
            "candidates": [
                {"key": item["key"], "text": item["text"], "where": item["where"], **({"excerpt": True} if item.get("excerpt") else {})}
                for item in materials["candidates"]
            ],
        }
    return [
        {"role": "system", "content": PROMPTS[task["kind"]]},
        {"role": "user", "content": json.dumps(materials, ensure_ascii=False)},
    ]


def _log_call(run_dir: Path, row: dict[str, Any]) -> None:
    path = tasks_module.eval_dir(run_dir) / JUDGE_CALLS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(json.dumps(scrub_deep(row), ensure_ascii=False).encode("utf-8") + b"\n")


async def judge_task(
    run_dir: Path, task: dict[str, Any], model: ModelGroupConfig, *, judge: str,
    extra_body: dict[str, Any] | None = None, chat: Callable[..., Any] = llm.chat_completion,
) -> dict[str, Any]:
    """Judge one task. Returns the call's row as it went into ``judge_calls.jsonl``; ``ok`` says whether a verdict was stored."""
    calls: list[LlmCallRecord] = []
    messages = messages_for(task)
    started = time.monotonic()
    error = ""
    stored = False
    for attempt in (1, 2):
        try:
            reply = await chat(
                model, messages, role="judge", response_format={"type": "json_object"},
                extra_body=extra_body or None, on_call=calls.append,
            )
        except LlmError as exc:
            # A provider's error can quote what it was sent, the key included.
            error = f"model call failed: {scrub_text(str(exc))}"[:300]
            break
        payload, parse_error = parse_reply(reply.text)
        if payload is None:
            problem = f"the answer was not a JSON object ({parse_error})"
        else:
            try:
                tasks_module.submit_verdict(run_dir, task["task_id"], judge, payload, usage={
                    "prompt_tokens": sum(call.prompt_tokens for call in calls),
                    "completion_tokens": sum(call.completion_tokens for call in calls),
                    "attempts": attempt,
                }, judged_as=tasks_module.fingerprint(task))
                stored = True
                error = ""
                break
            except tasks_module.TaskChanged as exc:
                # The answer is to what the task showed when it was asked. Asking again here would
                # ask about the same old content; the task is left open for the next pass.
                error = str(exc)[:300]
                break
            except tasks_module.TaskError as exc:
                problem = str(exc)
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                # An answer of a shape the check did not foresee. It fails the check like any
                # other; it must not end the pass for every other task.
                problem = f"the answer could not be checked ({type(exc).__name__}: {exc})"
        error = problem[:300]
        messages = messages + [
            {"role": "assistant", "content": reply.text},
            {"role": "user", "content": f"这个回答没有通过检查：{problem}。请按要求的格式重新输出完整的 JSON 对象。"},
        ]
    prompt = sum(call.prompt_tokens for call in calls)
    cached = sum(call.cached_tokens for call in calls)
    written = sum(getattr(call, "cache_write_tokens", 0) for call in calls)
    completion = sum(call.completion_tokens for call in calls)
    row = {
        "task_id": task["task_id"], "kind": task["kind"], "judge": judge, "ok": stored, "error": error,
        "at_real": dt.datetime.now().isoformat(timespec="seconds"), "real_seconds": round(time.monotonic() - started, 2),
        "model_calls": len(calls), "prompt_tokens": prompt, "cached_tokens": cached, "cache_write_tokens": written,
        "completion_tokens": completion, "reasoning_tokens": sum(call.reasoning_tokens for call in calls),
        "cost_usd": round(llm.usage_usd(
            model.model, prompt_tokens=prompt, cached_tokens=cached, completion_tokens=completion, cache_write_tokens=written,
        ), 6),
    }
    _log_call(run_dir, row)
    return row


async def run(
    run_dir: Path, settings: JudgeSettings | None = None, *, only_missing: bool = True, limit: int | None = None,
    task_ids: set[str] | None = None, log: Callable[[str], None] = print, chat: Callable[..., Any] = llm.chat_completion,
    model: ModelGroupConfig | None = None,
) -> dict[str, Any]:
    """Judge the tasks of a run with the model. Returns what was done and what it cost.

    ``only_missing``: skip tasks this judge has a verdict for already, so a
    pass that was cut short can be taken up again. ``limit`` and ``task_ids``
    narrow the pass.
    """
    settings = settings or JudgeSettings()
    model = model or resolve(settings)
    judge = tasks_module.judge_name("model", model.model)
    todo = [task for task in tasks_module.read_tasks(run_dir) if task["kind"] in settings.kinds]
    if task_ids is not None:
        todo = [task for task in todo if task["task_id"] in task_ids]
    if only_missing:
        done = {task_id: row for (task_id, _judge), row in tasks_module.verdicts(run_dir, judge).items()}
        todo = [
            task for task in todo
            if task["task_id"] not in done or not tasks_module.covers(task, done[task["task_id"]])
        ]
    if limit is not None:
        todo = todo[: max(0, limit)]
    started = time.monotonic()
    spent = 0.0
    rows: list[dict[str, Any]] = []
    stopped = ""
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    for task in todo:
        queue.put_nowait(task)

    async def worker() -> None:
        nonlocal spent, stopped
        while True:
            if spent >= settings.budget_usd:
                stopped = f"budget: ${spent:.2f} spent of ${settings.budget_usd:.2f}"
                return
            try:
                task = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            row = await judge_task(run_dir, task, model, judge=judge, extra_body=settings.extra_body, chat=chat)
            rows.append(row)
            spent += row["cost_usd"]
            if len(rows) % 20 == 0:
                log(f"[nekobox judge] {len(rows)}/{len(todo)} tasks, ${spent:.2f}")

    await asyncio.gather(*(worker() for _index in range(max(1, settings.concurrency))))
    return {
        "judge": judge, "model": model.model, "price_known": llm.price_is_known(model.model),
        "tasks_asked": len(todo), "tasks_judged": sum(1 for row in rows if row["ok"]),
        "tasks_failed": sum(1 for row in rows if not row["ok"]), "tasks_left": queue.qsize(),
        "stopped": stopped, "cost_usd": round(spent, 4), "real_seconds": round(time.monotonic() - started, 1),
        "prompt_tokens": sum(row["prompt_tokens"] for row in rows),
        "cached_tokens": sum(row["cached_tokens"] for row in rows),
        "completion_tokens": sum(row["completion_tokens"] for row in rows),
        "by_kind": _by_kind(rows),
    }


def _by_kind(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    table: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = table.setdefault(row["kind"], {"tasks": 0, "failed": 0, "cost_usd": 0.0, "real_seconds": 0.0, "prompt_tokens": 0, "completion_tokens": 0})
        item["tasks"] += 1
        item["failed"] += 0 if row["ok"] else 1
        item["cost_usd"] = round(item["cost_usd"] + row["cost_usd"], 6)
        item["real_seconds"] = round(item["real_seconds"] + row["real_seconds"], 2)
        item["prompt_tokens"] += row["prompt_tokens"]
        item["completion_tokens"] += row["completion_tokens"]
    return table


def cost_so_far(run_dir: Path, judge: str | None = None) -> dict[str, Any]:
    """Everything the model judge has cost on a run, over all passes, from its call file."""
    rows = [
        row for row in records.iter_jsonl(tasks_module.eval_dir(run_dir) / JUDGE_CALLS_FILE)
        if judge is None or row.get("judge") == judge
    ]
    return {
        # A task whose first answer failed the check is asked a second time: tasks and calls differ.
        "tasks": len(rows), "failed": sum(1 for row in rows if not row.get("ok")),
        # A task that failed before any call went out (no address, no model name) made none.
        "calls": sum(1 if row.get("model_calls") is None else int(row["model_calls"]) for row in rows),
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in rows), 4),
        "task_seconds": round(sum(float(row.get("real_seconds") or 0.0) for row in rows), 1),
        "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in rows),
        "cached_tokens": sum(int(row.get("cached_tokens") or 0) for row in rows),
        "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in rows),
        "by_kind": _by_kind(rows),
    }


__all__ = [
    "DEFAULT_JUDGE_MODEL", "JUDGE_CALLS_FILE", "JudgeSettings", "PROMPTS", "cost_so_far", "judge_task",
    "messages_for", "resolve", "run",
]
