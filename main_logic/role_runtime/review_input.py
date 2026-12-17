"""Read-only expression bridge. A later turn may consult a still-current judgment."""

from __future__ import annotations

import json
import os
from contextlib import suppress
from decimal import Decimal, InvalidOperation

from . import settings
from .deliberation import DELIBERATION_INPUT_MAX_TOKENS, MessageReasoner, message_token_bound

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


def _same_fact(original: str, projected: object) -> bool:
    if type(projected) not in (float, int):
        return projected == original
    try:
        return Decimal(str(projected)) == Decimal(original)
    except InvalidOperation:
        return False


def render(issue, advice, project=None, *, allow_drift=None, available=1536):
    facts = {key: value for key, _, value in issue.facts}
    if advice:
        advice = {k: advice[k] for k in ("suggestion", "conditions", "uncertainty", "ask_user")}
    if project:
        facts = project(issue, facts)
        if not facts:
            return None
        # A projection may refresh the input dict in place. Keep live facts, but
        # don't pair them with a suggestion made against different evidence.
        if advice and any(
            key in facts and not _same_fact(value, facts[key])
            and not (allow_drift and allow_drift(key, value, facts[key], advice))
            for key, _, value in issue.facts
        ):
            advice = None
    payload = {"role_observation": facts, "authority": "advice only; no actions, no promises"}
    limit = min(1536, available)
    if advice:
        payload["advice"] = advice
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= 480 and len(text.encode()) <= limit:
            return text
        # Keep the exact facts from this read. A countdown can change on re-read.
        del payload["advice"]
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= 480 and len(text.encode()) <= limit else None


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


def _record_receipt(pool, role_id, response):
    """Use the first complete snapshot. The client already owns the daily ledger."""
    from utils.token_tracker.receipts import reported_token_counts

    for field in ("response_metadata", "usage_metadata"):
        usage = getattr(response, field, None)
        if field == "response_metadata" and isinstance(usage, dict):
            usage = usage.get("token_usage")
        if not isinstance(usage, dict):
            continue
        counts = reported_token_counts(usage)
        if counts is not None:
            inputs, outputs, cached, written = counts
            pool.record_usage(role_id, "deliberation", input_tokens=inputs, output_tokens=outputs,
                              cached_tokens=cached, cache_write_tokens=written)
            return


def _session_reasoner(owner):
    """Default role factory, available only with a separately selected text model."""
    model = os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip()
    if not model or os.environ.get("NEKO_DELIBERATION_MODEL") or os.environ.get("NEKO_OFFLINE_REVIEW") == "1":
        return None

    from .resources import inference_budget

    role_id = owner.kernel.role_id

    async def review(instruction, data):
        # No chat history, tools or shared response stream. The caller owns
        # this invocation's lifetime. A model change never reroutes a request.
        session = getattr(owner.manager, "session", None)
        if (not settings.deliberation_enabled() or os.environ.get("NEKO_OFFLINE_REVIEW") == "1"
                or os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip() != model
                or os.environ.get("NEKO_DELIBERATION_MODEL") or getattr(session, "model", None) != model):
            raise RuntimeError("No selected judgment instance")
        # The adapter can also be invoked directly, outside the queued service.
        if message_token_bound(instruction, data) > DELIBERATION_INPUT_MAX_TOKENS:
            raise ValueError("Judgment input exceeds token budget")
        from utils.llm_client import HumanMessage, SystemMessage

        llm = session.llm
        response = await llm.ainvoke([SystemMessage(content=instruction), HumanMessage(content=data)])
        # Still inside the original admission. Accounting cannot veto a valid answer.
        with suppress(Exception):
            _record_receipt(inference_budget, role_id, response)
        if (session is not getattr(owner.manager, "session", None) or llm is not getattr(session, "llm", None)
                or getattr(session, "model", None) != model or getattr(response, "tool_calls", None)):
            raise RuntimeError("Unavailable judgment")
        return response.content

    return MessageReasoner(review)
