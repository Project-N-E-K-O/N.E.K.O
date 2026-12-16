"""Read-only expression bridge. A later turn may consult a still-current judgment."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone

from . import game_issue, settings, time_question
from .deliberation import MessageReasoner

_TIME = frozenset({
    "/neko time", "这一局来得及吗", "时间够吗", "这局来得及吗", "這一局來得及嗎", "時間夠嗎",
    "do we have time for this round", "is there enough time", "この一局は間に合う",
    "이번 판 시간 충분해", "успеем сыграть", "¿nos da tiempo", "dá tempo de jogar",
})
_FOLLOW_UP = frozenset({
    "刚才的建议呢", "剛才的建議呢", "what was your suggestion", "さっきの提案は", "아까 제안은",
    "что ты предлагала", "cuál era tu sugerencia", "¿cuál era tu sugerencia", "qual era a sua sugestão",
    "/neko advice", "刚才那件事你想好了吗", "剛才那件事你想好了嗎", "你权衡得怎么样了",
    "what did you decide about that", "さっきの件は考えた", "아까 그거 생각해 봤어",
    "что ты решила насчёт этого", "¿qué decidiste sobre eso", "o que decidiu sobre isso",
})


def _phrase(text) -> str:
    return text.strip().casefold().rstrip("？?。.!！") if type(text) is str and len(text) <= 512 else ""


def follow_up(text: str) -> bool:
    return _phrase(text) in _FOLLOW_UP


def question(turn, active_game):
    from . import stage_time

    if _phrase(turn.text).removeprefix("¿") in stage_time._QUESTIONS:
        return stage_time.issue(turn.owner)
    if _phrase(turn.text) in _TIME:
        return active_game.issue if active_game else None
    value = time_question.estimate(turn.text)
    if not value:
        return None
    start = datetime.now(timezone.utc)
    if isinstance(value.limit, timedelta):
        deadline = game_issue.RelativeWindow(value.limit.total_seconds())
    elif (window := value.window(start, start)) is not None:
        deadline = window[0]
    else:
        return None
    return game_issue.compare(
        deadline, value.minutes, confirmed=turn.owner.current, revision=turn.revision,
        now=lambda: datetime.now(timezone.utc), fixed=value.fixed,
    )


def render(issue, advice):
    facts = {key: value for key, _, value in issue.facts}
    if issue.purpose == "appointment":
        left = game_issue.seconds_left(issue.key[0], datetime.now(timezone.utc))
        if left <= 0:
            return None
        facts["appointment_in_s"] = str(math.ceil(left))
        facts = game_issue.estimate_view(issue, facts, left)
    if issue.purpose == "stage_time":
        from .stage_time import stage_settlement
        from .stage_prompts import stage_time_result

        settled = stage_settlement(facts)
        if not settled:
            return None
        facts = {"answer": stage_time_result(issue.key[5], settled)}
    payload = {"role_observation": facts, "authority": "advice only; no actions, no promises"}
    if advice:
        payload["advice"] = {k: advice[k] for k in ("suggestion", "conditions", "uncertainty", "ask_user")}
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 480 or len(text.encode()) > 1536:
        payload.pop("advice", None)
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= 480 else None


def configured_reasoner(owner):
    try:
        callback = settings.configured_reasoner()
    except Exception:
        return None
    if isinstance(callback, MessageReasoner):
        return callback if callable(callback.invoke) else None
    if callback is not None or settings.has_reasoner_factory():
        return callback if callable(callback) else None
    return _session_reasoner(owner)


def _session_reasoner(owner):
    """Default role factory, available only with a separately selected text model."""
    model = os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip()
    if not model or os.environ.get("NEKO_DELIBERATION_MODEL") or os.environ.get("NEKO_OFFLINE_REVIEW") == "1":
        return None

    async def review(instruction, data):
        # No chat history, tools or shared response stream. The caller owns
        # this invocation's lifetime. A model change never reroutes a request.
        session = getattr(owner.manager, "session", None)
        if (not settings.deliberation_enabled() or os.environ.get("NEKO_OFFLINE_REVIEW") == "1"
                or os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip() != model
                or os.environ.get("NEKO_DELIBERATION_MODEL") or getattr(session, "model", None) != model):
            raise RuntimeError("No selected judgment instance")
        llm = session.llm
        response = await llm.ainvoke([("system", instruction), ("human", data)])
        if (session is not getattr(owner.manager, "session", None) or llm is not getattr(session, "llm", None)
                or getattr(session, "model", None) != model or getattr(response, "tool_calls", None)):
            raise RuntimeError("Unavailable judgment")
        return response.content

    return MessageReasoner(review)
