"""Single, temporary decision for an accepted role input. No speech or model history."""

from __future__ import annotations

import asyncio
import logging
from contextlib import ExitStack
from dataclasses import dataclass
from importlib import import_module
from uuid import uuid4
from weakref import ref

from . import resources, settings
from .expression import Turn
from .intent import Offer, source_allowed
from .partitions import Partition
from .runtime import SessionScope

_DOMAINS = ("work", "bookmark", "life", "review", "stage", "game", "viewing")
_INTENT = Partition("intent", priority=10, ttl=10, max_bytes=512)
_log = logging.getLogger(__name__)


# Only a validated question category can cross a turn. Never reuse the
# proposed operation, identity, values, text or answer as model input.
_SUBJECTS = {
    "stage_budget": "milestone allowance",
    "stage_adopt": "milestone", "stage_cancel": "milestone",
    "work_length": "reply length",
    "bookmark_clear": "bookmark", "bookmark_reminder": "bookmark reminder",
    "game_hints": "game hints", "game_book": "game handbook",
    "life_prefer": "creative preference", "life_feedback": "cover preference",
}


@dataclass(frozen=True, slots=True, repr=False)
class _Receipt:
    """A local reference for one adjacent input. No user text or permission."""

    scope: SessionScope
    revision: int
    generation: int
    deadline: float
    domain: str
    controller: object
    target: tuple | None
    hint: str
    trigger: bool

    @classmethod
    def from_turn(cls, turn, offer, action, *, question=None, deadline=None):
        if question is not None:
            if offer.target is None or action not in _SUBJECTS:
                return None
            subject = _SUBJECTS[action]
            hint = (f"Question declined: {subject}. Nothing pending." if question == "declined"
                    else f"Question sent: {subject}. Unconfirmed.")
        else:
            hint = f"Notice sent about {action}."
        return cls(
            SessionScope(turn.owner), turn.revision, turn.owner.reload_generation,
            deadline if deadline is not None else asyncio.get_running_loop().time() + 60,
            action.partition("_")[0], SessionScope._hold(getattr(turn.owner.manager, "websocket", None)),
            offer.target, hint, question != "sent",
        )

    def current(self, turn, offers):
        controller = getattr(turn.owner.manager, "websocket", None)
        if isinstance(self.controller, ref):
            if controller is None or self.controller() is not controller:
                return False
        elif self.controller is not controller:
            return False
        offer = offers.get(self.domain)
        return (offer is not None and self.target == offer.target and self.revision + 1 == turn.revision
                and asyncio.get_running_loop().time() < self.deadline and (not offer.bound or offer.bound())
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


def dispatch(turn: Turn, *, domain: str | None = None, emotion_task: asyncio.Future | None = None) -> None:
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
    controller = getattr(turn.owner.manager, "websocket", None)
    deadline = asyncio.get_running_loop().time() + _INTENT.ttl
    expression.intent_task = asyncio.create_task(
        _route(turn, expression, domain, language, controller, deadline, emotion_task), name="role-intent",
    )


async def _route(turn, expression, domain, language, controller, deadline, emotion_task):
    task = asyncio.current_task()
    owner = turn.owner
    loop = asyncio.get_running_loop()

    def active():
        # Never call turn.current() here: that check invokes this guard.
        return (expression.intent_task is task and not task.cancelling() and loop.time() < deadline
                and getattr(owner.manager, "websocket", None) is controller
                and settings.intent_enabled() and getattr(owner.manager, "user_language", None) == language)

    def current():
        return active() and turn.current()

    try:
        if not current():
            return
        async with asyncio.timeout_at(deadline):
            selected = await _resolve(turn, expression, domain, current, language, emotion_task)
        if selected is None or not current():
            return

        # The role partition and all inference slots have been released. Keep
        # the original bound offer, never recapture a different target on yes.
        from .intent_policy import confirmation

        offer, action, args, source = selected
        with turn.guard_action(active):
            question = confirmation(turn, action, args)
            if question is not None:
                if (source != "request" or not isinstance(question, str) or not question.strip()
                        or (offer.bound and not offer.bound())):
                    return
                from .intent_confirm import ask

                def observe(state, expires):
                    expression.last_receipt = _Receipt.from_turn(
                        turn, offer, action, question=state, deadline=expires,
                    ) if state else None

                deadline = loop.time() + 62  # 60s to answer plus card cleanup
                async with asyncio.timeout_at(deadline):
                    if await ask(turn, question, observe=observe) is not True or not turn.current():
                        return
                    if (offer.bound and not offer.bound()) or confirmation(turn, action, args) != question:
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


async def _external_signal(task):
    """Observe only a completed reading of this input. Never cancel the original analysis."""
    if not isinstance(task, asyncio.Future):
        return False
    if not task.done():
        await asyncio.wait((task,), timeout=2)
    if not task.done() or task.cancelled() or task.exception() is not None:
        return False
    score = getattr(task.result(), "external_intent", None)
    return type(score) in (float, int) and 0.8 <= score <= 1


def _opportunities(turn, expression, domain):
    offers, events = {}, []
    for name in (domain,) if domain else _DOMAINS:
        offer = _capture(turn, name)
        if offer:
            offers[name] = offer
        event = offer.event if offer else None
        if event is None:
            expression.intent_events.pop(name, None)
        elif event != expression.intent_events.get(name):
            expression.intent_events[name] = event
            events.append(name)

    previous, expression.last_receipt = expression.last_receipt, None
    anchor = None
    if previous and previous.current(turn, offers):
        anchor = previous
        if previous.trigger:
            events.insert(0, previous.domain)

    # Preserve the current interaction and general controls. A long-running
    # task can hold one place, never all remaining places indefinitely.
    recent = {name: i for i, name in enumerate(expression.intent_recent)}
    fair = sorted(offers, key=lambda name: recent.get(name, -1))
    controls = ["work"] if "work" in offers else []
    focus = [name for name in fair if offers[name].focus and name not in controls and name not in events]
    # An unanswered card may focus an existing opportunity but never create one.
    adjacent = [anchor.domain] if anchor else []
    order = list(dict.fromkeys(controls + events + adjacent + focus[:1] + fair))
    return {name: offers[name] for name in order[:3]}, anchor, bool(events)


async def _resolve(turn, expression, domain, current, language, emotion_task=None):
    from main_logic.intent_decision import valid_inputs

    offers, anchor, event = _opportunities(turn, expression, domain)
    pool, role = resources.inference_budget, turn.owner.kernel.role_id
    if not offers or not current() or not pool.intent_available(role):
        return None
    # Neither the absence of an emotion tracker nor a low signal rules out
    # an ordinary request. An event can proceed without waiting for a result.
    explore = not event and not await _external_signal(emotion_task)
    if not current() or not pool.intent_available(role, explore=explore):
        return None

    actions, options, slots, context = {}, {}, {}, []
    for name, offer in offers.items():
        options.update(offer.options)
        actions.update(dict.fromkeys(offer.options, offer))
        if offer.slots:
            slots.update(offer.slots)
        if offer.context:
            context.append(f"{name}: {offer.context}")
    state = "\n".join(context)
    if anchor:
        extra = f"{state}\n{anchor.hint}"
        if anchor.current(turn, offers) and valid_inputs(turn.text, options, extra, slots):
            state = extra
        else:
            anchor = None
    if not valid_inputs(turn.text, options, state, slots):
        return None  # Never cut a competing option or a displayed target in half.

    owner = turn.owner
    with _INTENT.work(owner, preemptible=True) as branch:
        def live():
            info = owner.kernel.query(branch)
            return (current() and info is not None and info.status == "active"
                    and (anchor is None or anchor.current(turn, offers)))

        expression.intent_recent = tuple(
            name for name in expression.intent_recent if name not in offers
        ) + tuple(offers)
        result = await _choose(turn, options, state, slots, live, language, explore=explore)
        if not live() or not isinstance(result, dict):
            return None
        action, args = result.get("action"), result.get("args")
        source, confidence = result.get("source"), result.get("confidence")
        if (type(action) is not str or action not in actions or type(args) is not dict
                or type(confidence) not in (int, float) or not 0.8 <= confidence <= 1
                or not source_allowed(action, source)):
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
        controller = getattr(owner.manager, "websocket", None)
        sent = await owner.manager.render_chat_blocks(
            [{"type": "text", "plain_text": True, "text": receipt}],
            request_id="role-intent:" + uuid4().hex, source="system", source_name="N.E.K.O.",
        )
        if sent is True and turn.current() and getattr(owner.manager, "websocket", None) is controller:
            expression.last_receipt = _Receipt.from_turn(turn, offer, action)


async def _choose(turn, options, state, slots, current, language, *, explore=False):
    from main_logic.intent_decision import decide

    # Each actual request pays for its own slot. A sequential argument read
    # never occupies two slots or borrows from the deep-thinking quota.
    pool, role = resources.inference_budget, turn.owner.kernel.role_id
    continuation = False
    with ExitStack() as slot:
        def available():
            slot.close()
            return current() and pool.intent_available(role, explore=explore, continuation=continuation)

        def reserve():
            nonlocal continuation
            slot.close()
            if not current() or not slot.enter_context(
                pool.intent_attempt(role, explore=explore, continuation=continuation)
            ):
                return False
            continuation = True
            return True

        return await decide(
            turn.text, options=options, context=state, slots=slots,
            current=current, ui_language=language, reserve=reserve, available=available,
        )
