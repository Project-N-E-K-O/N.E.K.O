"""Translate one role decision into an existing studio operation. No sentence matching."""

from __future__ import annotations

import asyncio
import json

from main_logic import desk_intent
from utils.locale_text import get_locale_text

from . import settings
from .expression import Turn
from .intent import Offer

_PAIRS = {
    "cover_titles": ("cover", "title"),
    "journal_titles": ("journal", "title"),
    "cover_palettes": ("cover", "palette"),
}
_READS = {
    "progress": "read", "preferences": "hobby_preferences", "skills": "hobby_book",
    **{name: name for name in sorted(desk_intent.SHOW_INTENTS)},
}
_COLORS = ("blue", "orange", "mint")
_FIELDS = {value: command for command, value in desk_intent.PREFERENCE_INTENTS.items()}
_KINDS = ("cover", "journal")


def _preference(args):
    if args.keys() != {"scope", "field", "value"}:
        return None
    field, value = args["field"], args["value"]
    if args["scope"] == "once" and field == "palette" and value in (*_COLORS, "clear"):
        return "next_" + value
    if args["scope"] == "future":
        return _FIELDS.get((field, None if value == "clear" else value))
    return None


def _message(lang, action, args, result):
    """Only committed state and local template titles reach the UI."""
    def label(key):
        if key == "journal":
            key = "story"
        group = "album" if key in {"cover", "story", "draft", "finished", "needPair", "pair"} else "studio"
        return get_locale_text(lang, "companionSession." + group + "." + key, "")

    if "completed_works" in result:
        pair = result["completed_works"]
        if pair["status"] == "insufficient_completed_works":
            return label("needPair")
        if pair["status"] != "ready":
            return None
        return "\n".join([label("pair")] + [
            edition["title"] + (" · " + label(edition["palette"]) if "palette" in edition else "")
            for edition in (pair["previous"], pair["latest"])
        ])
    if result.get("studio") == "not_applied" and action in ("life_prefer", "life_feedback"):
        return label("notApplied")
    if result.get("studio") != "ready":
        return None
    if action == "life_prefer":
        key = "next_palette" if args["scope"] == "once" else args["field"]
        return label(key) + " · " + label(args["value"])
    if action == "life_feedback":
        if "next_palette" not in result:
            return None
        parts = [label("next_palette") + " · " + label(result["next_palette"])]
        if "cover_title" in result:
            parts.append(label("cover_title") + " · " + label(result["cover_title"]))
        if args.get("separate_text"):
            parts.append(label("layout"))
        return "\n".join(parts)
    if args.get("target") == "preferences":
        return "\n".join(label(k) + " · " + label(v) for k, v in result.get("preferences", {}).items()) or label("empty")
    if args.get("target") == "skills":
        return "\n".join(
            f"{label(kind)} · {label('finished')} {skill['completed']} · Lv.{skill['level']}"
            for kind, skill in result.get("book", {}).items()
        ) or label("empty")
    if "title" in result:
        status = label("finished" if result["complete"] else "draft")
        return f"{label(result['kind'])} · {result['title']} · {status} {result['stage']}/4"
    return label("empty") if action == "life_read" else None


def capture(turn: Turn) -> Offer | None:
    if not settings.intent_enabled() or not turn.can_read_advice or not turn.current():
        return None
    studio = turn.owner.component("life")
    if studio is None or studio._closed:
        return None
    mode = studio.desk.mode
    sample = studio.shown_cover(turn)
    original = studio.preference_view()
    # Voice readers only have access to verified pairs. No native voice side effects.
    typed = turn.source == "text"
    targets = {**_PAIRS, **_READS} if typed else _PAIRS
    options = {"life_read": "Ask about the companion's artwork, hobby book or completed works"}
    slots = {"life_read": {"target": "one of " + "|".join(targets)}}
    context = ""
    if typed and mode != "game":
        options.update(
            life_choose="Explicitly choose the companion's creative activity for this occasion",
            life_prefer="Explicitly set or clear a creative preference with specified scope",
        )
        slots.update(
            life_choose={"kind": "cover|journal"},
            life_prefer={
                "scope": "once for one cover color; future only for explicit ongoing requests",
                "field": "palette|cover_style|cover_title|journal_style|favorite",
                "value": "blue|orange|mint, gentle|playful, cover|journal, or clear on explicit removal",
            },
        )
        if sample is not None:
            context = "Just displayed one finished cover."
            options["life_feedback"] = "Use the displayed cover as reference for the next cover color"
            slots["life_feedback"] = {
                "palette": "blue|orange|mint or same to reuse the displayed palette",
                "future_title": "optional gentle|playful only on explicit ongoing title instructions, never praise",
                "separate_text": "optional true if requested to keep lettering off the artwork",
            }

    async def apply(action, args, source):
        # The action starts after capture. Its deadline applies to both a reused
        # studio writer and the transaction it hands to a worker thread.
        live = turn.bind_current()

        def current():
            return (settings.intent_enabled() and live() and not studio._closed
                    and studio.desk.mode == mode and turn.owner.component("life") is studio)

        if (source != "request" or action not in options or not current() or type(args) is not dict
                or not args.keys() <= slots[action].keys()
                or any(type(v) is not str for k, v in args.items() if k != "separate_text")):
            return None
        scope = target = None
        if action == "life_read":
            subject = args.get("target")
            if subject not in targets:
                return None
            scope = _PAIRS.get(subject)
            command = "read" if scope else _READS[subject]
        elif action == "life_choose":
            if args.get("kind") not in _KINDS:
                return None
            command = "choose_" + args["kind"]
        elif action == "life_prefer":
            command = _preference(args)
            if not command:
                return None
        else:
            color = args.get("palette")
            title = args.get("future_title")
            if (not sample or sample is not studio.shown_cover(turn)
                    or title not in (None, "gentle", "playful")
                    or type(args.get("separate_text", False)) is not bool):
                return None
            if color == "same" and title is None:
                target = sample
            elif color in (*_COLORS, "same"):
                target = sample.next_color(sample.palette if color == "same" else color, title)
            if target is None:
                return None
            command = "reuse_cover"
        display = command in desk_intent.SHOW_INTENTS
        reader = studio.request(
            turn, command, local_card=display, scope=scope, sample=target, authorized=current,
            expected=original if action == "life_prefer" else None,
        )
        if reader is None:
            return None
        await studio.settle()
        if display or not current():
            return None
        facts = reader()
        if facts:
            lang = getattr(turn.owner.manager, "user_language", None)
            receipt = await asyncio.to_thread(_message, lang, action, args, json.loads(facts))
            if current():
                return receipt
        return None

    # shown_cover requires a delivered card in the immediately preceding turn.
    event = (turn.revision - 1,) if "life_feedback" in options else None
    version = studio.preference_version
    target = (mode, version, event) if not studio.writing else None

    def bound():
        return (turn.owner.component("life") is studio and studio.desk.mode == mode
                and studio.preference_version is version and not studio.writing
                and (sample is None or studio.shown_cover(turn) is sample))

    return Offer(options, context, apply, slots=slots, focus=event is not None, event=event,
                 target=target, bound=bound if target is not None else None)
