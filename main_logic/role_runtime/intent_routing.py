"""Single, temporary decision for an accepted role input. No speech or model history."""

from __future__ import annotations

import asyncio
import logging
from contextlib import ExitStack
from dataclasses import dataclass
from importlib import import_module
from uuid import uuid4

from . import resources, settings
from .expression import Turn
from .intent import Offer
from .partitions import Partition
from .runtime import SessionScope

_DOMAINS = ("work", "bookmark", "life", "review", "stage", "game", "viewing")
_INTENT = Partition("intent", priority=10, ttl=10, max_bytes=512)
_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Receipt:
    """One hint for the next input. No user text, arguments or card contents."""

    scope: SessionScope
    revision: int
    generation: int
    deadline: float
    action: str

    def current(self, turn):
        return (self.revision + 1 == turn.revision and asyncio.get_running_loop().time() < self.deadline
                and self.scope.current(turn.owner, turn.revision, self.generation))


def _capture(turn: Turn, domain: str) -> Offer | None:
    from main_logic.intent_decision import valid_inputs

    try:
        offer = import_module(f".intent_{domain}", __package__).capture(turn)
        if (isinstance(offer, Offer) and callable(offer.apply)
                and valid_inputs(turn.text, offer.options, offer.context, offer.slots or {})
                and all(key.startswith(domain + "_") for key in offer.options)):
            return offer
    except Exception as exc:
        _log.debug("Intent %s unavailable: %s", domain, type(exc).__name__)
    return None


def dispatch(turn: Turn, *, domain: str | None = None) -> None:
    """An accepted user input can start work. Prompt readers and retries cannot."""
    if (not settings.intent_enabled() or (domain is not None and domain not in _DOMAINS)
            or not turn.current() or not turn.text.strip() or turn.text.lstrip().startswith("/")):
        return
    expression = turn.owner.component("expression")
    if expression is None or expression.intent_revision >= turn.revision:
        return
    expression.interrupt()
    expression.intent_revision = turn.revision
    expression.intent_session = getattr(turn.owner.manager, "session", None)
    language = getattr(turn.owner.manager, "user_language", None)
    deadline = asyncio.get_running_loop().time() + _INTENT.ttl
    expression.intent_task = asyncio.create_task(
        _route(turn, expression, domain, language, deadline), name="role-intent",
    )


async def _route(turn, expression, domain, language, deadline):
    task = asyncio.current_task()
    owner = turn.owner
    loop = asyncio.get_running_loop()

    def active():
        # Never call turn.current() here: that check invokes this guard.
        return (expression.intent_task is task and not task.cancelling() and loop.time() < deadline
                and settings.intent_enabled() and getattr(owner.manager, "user_language", None) == language)

    def current():
        return active() and turn.current()

    try:
        if not current():
            return
        desk = owner.component("work")
        if desk is not None and desk.handled_immediately(turn):
            return
        async with asyncio.timeout_at(deadline):
            selected = await _resolve(turn, expression, domain, current, language)
        if selected is None or not current():
            return

        # The role partition and all inference slots have been released. Keep
        # the original bound offer, never recapture a different target on yes.
        from .intent_policy import confirmation

        offer, action, args, source = selected
        with turn.guard_action(active):
            question = confirmation(turn, action, args)
            if question is not None:
                if source != "request" or not isinstance(question, str) or not question.strip():
                    return
                from .intent_confirm import ask

                deadline = loop.time() + 62  # 60s to answer plus card cleanup
                async with asyncio.timeout_at(deadline):
                    if await ask(turn, question) is not True or not turn.current():
                        return
                    if confirmation(turn, action, args) != question:
                        return
            if not turn.current():
                return
            deadline = loop.time() + 10
            async with asyncio.timeout_at(deadline):
                await _apply(turn, expression, offer, action, args, source)
    except Exception as exc:
        # Do not log prompts, model output or user content on errors.
        _log.debug("Optional role intent skipped: %s", type(exc).__name__)
    finally:
        if expression.intent_task is task:
            expression.intent_task = expression.intent_session = None


async def _resolve(turn, expression, domain, current, language):
    from main_logic.intent_decision import valid_inputs

    actions, options, slots, context = {}, {}, {}, []
    for name in (domain,) if domain else _DOMAINS:
        offer = _capture(turn, name)
        if not offer:
            continue
        options.update(offer.options)
        actions.update(dict.fromkeys(offer.options, offer))
        if offer.slots:
            slots.update(offer.slots)
        if offer.context:
            context.append(f"{name}: {offer.context}")
    previous, expression.last_receipt = expression.last_receipt, None
    state = "\n".join(context)
    if not options or not current():
        return None
    if previous and previous.action in options and previous.current(turn):
        extra = f"{state}\nLast shown action: {previous.action}"
        if valid_inputs(turn.text, options, extra, slots):
            state = extra
    if not valid_inputs(turn.text, options, state, slots):
        return None  # Never cut a competing option or a displayed target in half.

    owner = turn.owner
    with _INTENT.work(owner, preemptible=True) as branch:
        def live():
            info = owner.kernel.query(branch)
            return current() and info is not None and info.status == "active"

        result = await _choose(turn, options, state, slots, live, language)
        if not live() or not isinstance(result, dict):
            return None
        action, args = result.get("action"), result.get("args")
        source, confidence = result.get("source"), result.get("confidence")
        if (type(action) is not str or action not in actions or type(args) is not dict
                or type(confidence) not in (int, float) or not 0.8 <= confidence <= 1
                or not (source == "request" or (source == "context" and action == "work_feedback"))):
            return None
        choice = {"action": action, "source": source}
        revision = owner.kernel.publish(branch, choice, ttl=_INTENT.ttl, expected_revision=0)
        if owner.kernel.read(owner.root, branch, revision=revision) != choice or not live():
            return None

    return actions[action], action, args, source


async def _apply(turn, expression, offer, action, args, source):
    owner = turn.owner
    receipt = await offer.apply(action, args, source)
    if source == "request" and turn.current() and isinstance(receipt, str) and receipt.strip():
        sent = await owner.manager.render_chat_blocks(
            [{"type": "text", "plain_text": True, "text": receipt}],
            request_id="role-intent:" + uuid4().hex, source="system", source_name="N.E.K.O.",
        )
        if sent is True and turn.current():
            expression.last_receipt = _Receipt(
                SessionScope(owner), turn.revision, owner.reload_generation,
                asyncio.get_running_loop().time() + 60, action,
            )


async def _choose(turn, options, state, slots, current, language):
    from main_logic.intent_decision import decide

    # Each actual request pays for its own slot. A sequential argument read
    # never occupies two slots or borrows from the deep-thinking quota.
    with ExitStack() as slot:
        def reserve():
            slot.close()
            return current() and slot.enter_context(
                resources.inference_budget.attempt(turn.owner.kernel.role_id, "intent")
            )

        return await decide(
            turn.text, options=options, context=state, slots=slots,
            current=current, ui_language=language, reserve=reserve,
        )
