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

"""Writing reports for the main dialogue into the outbox.

Everything the task brain has to tell her goes through ``Reporter``: how a
commission ended, a question that waits for the user, a correction of a
receipt. Each is stored in the ledger's outbox first (``outbox.py`` sends it).

A ``task_result`` row carries the fields of the agent server's existing
``task_result`` event, with the same token limits, so the main server can
treat a commission's result the way it treats a task result today. A plugin
result reported here has the same ``status``, ``delivery_mode``,
``result_kind`` and ``expires_in_s`` the user-plugin channel gives it
(``tests/unit/nekopower/test_contract_plugin_results.py``).

Commissions started by another task agent report to that task agent, not to her,
so nothing is written for them here.

How a commission ended is best stored together with the status change that
ends it: build the row with ``task_result_report`` and pass it to
``Reporter.transition``. Both are then written in one transaction, and the row
is not written at all when the change is refused.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any

from nekopower.host.ledger import Commission, Ledger, Transition
from nekopower.host.outbox import OutboxSender

KIND_TASK_RESULT = "task_result"
KIND_QUESTION = "question"
KIND_CORRECTION = "correction"
KIND_RECEIPT = "receipt"
KIND_SELF_SETTINGS_TURN_CHECK = "self_settings_turn_check"
# A "builtin" turn-check verdict handed back to main_server. Carries no words
# of the turn: main_server has the conversation.
KIND_BUILTIN_TURN_CHECK = "builtin_turn_check"


CHANNEL_PLUGIN = "user_plugin"
CHANNEL_TASK_AGENT = "task_agent"

# Receipts that only confirm the "received" she already answered with.
QUIET_RECEIPTS = frozenset({"accepted", "received", "told", "answered", "stopped", "nothing_active"})


def _question_lines(questions: Any, words: dict[str, str]) -> str:
    """Render the questions of an ``ask_user_question`` call as one line each."""
    lines: list[str] = []
    for item in questions if isinstance(questions, list) else []:
        if isinstance(item, dict):
            text = str(item.get("question") or "").strip()
            labels = [
                str(option.get("label") or "").strip() if isinstance(option, dict) else str(option).strip()
                for option in (item.get("options") or [])
            ]
            labels = [label for label in labels if label]
            if text and labels:
                text += words["options"].format(items=" / ".join(labels))
        else:
            text = str(item).strip()
        if text:
            lines.append(text)
    if len(lines) > 1:
        return " ".join(f"{number}. {line}" for number, line in enumerate(lines, 1))
    return lines[0] if lines else ""


def describe_permission(
    question: dict[str, Any], lang: str, *, max_tokens: int | None = None, spoken: bool = False
) -> str:
    """Return what a permission question asks to allow, with the answers on offer, in one line.

    With ``max_tokens`` the line is made to fit: the command or path gives
    way (see ``_permission_subject``), the answers on offer never do.
    """
    from config.nekopower_settings import PERMISSION_SUBJECT_MAX_TOKENS, PERMISSION_SUBJECT_MIN_TOKENS
    from config.prompts._locale import normalize_prompt_locale
    from config.prompts.prompts_nekopower_brain import PERMISSION_OPTION_NAMES
    from config.prompts.prompts_sys import _loc
    from utils.tokenize import count_tokens

    lang = normalize_prompt_locale(lang)
    names = _loc(PERMISSION_OPTION_NAMES, lang)
    offered = [names[option] for option in question.get("options") or [] if option in names]
    answers = f" ({' / '.join(offered)})" if offered else ""
    if spoken and offered:
        # Read out to the user (what waits): the answers words can give, and
        # the buttons for always and this session, as ``render_question`` says.
        from config.prompts.prompts_nekopower_brain import PERMISSION_BUTTONS_ONLY_TEXT

        options = [option for option in question.get("options") or [] if option in names]
        said = [names[option] for option in options if option in ("once", "deny")]
        rest = [names[option] for option in options if option in ("always", "session")]
        answers = f" ({' / '.join(said)})" if said else ""
        if rest:
            answers += _loc(PERMISSION_BUTTONS_ONLY_TEXT, lang).format(options=" / ".join(rest))
    room = PERMISSION_SUBJECT_MAX_TOKENS
    if max_tokens is not None:
        if question.get("category") == "managed_delivery" or (question.get("detail") or {}).get("content_to"):
            full = _permission_subject(question, lang, room) + answers
            if count_tokens(full) > max_tokens:
                from config.prompts.prompts_nekopower_brain import MANAGED_DELIVERY_FULL_QUESTION

                return _loc(MANAGED_DELIVERY_FULL_QUESTION, lang)
            return full
        # The words of the category the whole question is put in, which the
        # command decides for one that adds a dsh plugin.
        unquoted = _permission_subject(
            {**question, "category": _wording(question), "detail": {}, "key": None}, lang, 0
        )
        room = min(room, max(PERMISSION_SUBJECT_MIN_TOKENS, max_tokens - count_tokens(unquoted + answers)))
    return _permission_subject(question, lang, room) + answers


def _permission_subject(question: dict[str, Any], lang: str, max_tokens: int) -> str:
    """Return what is to be allowed: the category's words around the command, path or name.

    The quoted part is what the user decides by, and it can be long (a
    command). Past ``max_tokens`` its beginning and its end are kept, with a
    mark between them that says the middle is not shown, so a cut is never
    silent and never takes what follows the quoted part with it.
    """
    return _permission_subject_cut(question, lang, max_tokens)[0]


def _wording(question: dict[str, Any]) -> str:
    """Return the key of ``PERMISSION_CATEGORY_TEXTS`` a permission question is worded by."""
    detail = question.get("detail") if isinstance(question.get("detail"), dict) else {}
    category = str(question.get("category") or "other")
    if category == "managed_delivery" and detail.get("direction") in ("arguments", "result", "value", "content"):
        return f"{category}_{detail['direction']}"
    if category == "run_command":
        from nekopower.runtime_drivers import plugin_permission_category

        # Told when a plugin is added, never asked about when it is used: the
        # question says what a plugin may do, around the whole command.
        wording = plugin_permission_category(str(detail.get("command") or ""))
        if wording is not None:
            return wording
    if category == "staffing":
        # A change to who works on a project, by what is to be changed (``permissions.STAFFING``).
        return f"staffing_{detail.get('action')}"
    if category == "open_session" and detail.get("members"):
        # A team of several: said as that.
        return "open_session_team"
    if category == "open_session" and detail.get("partner"):
        # An agent of another kind the user registered: said by what it is, not by a role.
        return "open_partner"
    return category


def permission_kind(question: dict[str, Any]) -> str:
    """Return what a request for approval asks to allow in the host's own English words, for a model to read.

    The words of its category, without what a task agent wrote (the
    command, the path, the name): nothing in them can say what to choose.
    (Marked as left out, the words made the small model unsure whether a
    plain "wait" answered at all.) The amounts a question about usage or a
    team states are the host's own count.
    """
    import re

    from config.prompts.prompts_nekopower_brain import PERMISSION_CATEGORY_TEXTS

    categories = PERMISSION_CATEGORY_TEXTS["en"]
    wording = _wording(question)
    if wording not in categories or wording in ("plugin_entry", "other"):
        # Words that are all what it names ("call {detail}").
        return "call a plugin" if wording == "plugin_entry" else "use a tool"
    detail = question.get("detail") if isinstance(question.get("detail"), dict) else {}
    amounts = {name: str(detail.get(name) or "") for name in ("used", "more", "count")}
    # (Whom it names is what a task agent wrote, or goes by a name it chose: left out as well.
    # Which preset is the host's own word.)
    from config.prompts.prompts_nekopower_brain import ROLE_NAMES

    preset = str(detail.get("preset") or "")
    names = {"by": "a task agent", "member": "a member", "into": "another", "partner": "another kind of agent", "role": ROLE_NAMES["en"].get(preset, "task agent")}
    words = categories[wording].format(detail="", **amounts, **names)
    # No gap, empty brackets or bare colon where it stood.
    words = re.sub(r"\s*\(\s*\)", "", words)
    words = re.sub(r"\s+([,;:])", r"\1", words)
    return re.sub(r"\s{2,}", " ", words).strip().rstrip(":").strip()


def _permission_subject_cut(question: dict[str, Any], lang: str, max_tokens: int) -> tuple[str, bool]:
    """Return ``_permission_subject`` and whether a middle was left out of it."""
    from config.prompts.prompts_nekopower_brain import PERMISSION_CATEGORY_TEXTS, PERMISSION_DETAIL_CUT_MARK
    from config.prompts.prompts_sys import _loc
    from utils.tokenize import count_tokens, truncate_head_tail_tokens

    categories = _loc(PERMISSION_CATEGORY_TEXTS, lang)
    detail = question.get("detail") if isinstance(question.get("detail"), dict) else {}
    category = _wording(question)
    specific = str(
        detail.get("command")
        or detail.get("path")
        or question.get("key")
        or detail.get("title")
        or detail.get("tool")
        or ""
    )
    cut = False
    if specific:
        mark = _loc(PERMISSION_DETAIL_CUT_MARK, lang)
        mark_tokens = count_tokens(mark)
        # The helper takes the mark out of the first share alone, which would
        # leave no beginning in a small budget. It is added to that share
        # here, so the beginning and the end get the same.
        kept = max(max_tokens - mark_tokens, 0)
        whole = specific
        specific = truncate_head_tail_tokens(specific, kept - kept // 2 + mark_tokens, kept // 2, separator=mark)
        cut = specific != whole
    # What a question about usage states: how much was used, and how much more is asked for.
    # (And how many a team has that is asked about.)
    amounts = {name: str(detail.get(name) or "") for name in ("used", "more", "count")}
    # Whom a question about task agents names: the one that asks, the ones it is about, and
    # what the user calls the preset one is to have (its key, for a template of the user's).
    from config.prompts.prompts_nekopower_brain import ROLE_NAMES

    preset = str(detail.get("preset") or "")
    names = {name: " ".join(str(detail.get(name) or "").split()) for name in ("by", "member", "into", "partner")}
    names["role"] = _loc(ROLE_NAMES, lang).get(preset, preset)
    action = categories.get(category, categories["other"]).format(detail=specific, **amounts, **names).strip()
    if detail.get("content_to"):
        recipient = str(detail["content_to"])
        if count_tokens(recipient) > max_tokens // 2:
            room = max_tokens // 4
            recipient = truncate_head_tail_tokens(recipient, room, room, separator=_loc(PERMISSION_DETAIL_CUT_MARK, lang))
            cut = True
        destination = categories["managed_delivery_content"].format(detail=recipient)
        return f"{action} · {destination}", cut
    return action, cut


def _cut_permission_piece(raw: str, max_tokens: int, mark: str) -> tuple[str, bool, tuple[str, str] | None]:
    """Truncate one permission subject piece around its middle, returning ``(rendered, cut, parts)``."""
    from utils.tokenize import count_tokens, truncate_tail_tokens, truncate_to_tokens

    if not raw:
        return "", False, None
    mark_tokens = count_tokens(mark)
    kept = max(max_tokens - mark_tokens, 0)
    total = kept + mark_tokens
    if count_tokens(raw) <= total:
        return raw, False, None
    head_alloc = kept - kept // 2
    tail_alloc = kept // 2
    head = truncate_to_tokens(raw, head_alloc) if head_alloc > 0 else ""
    tail = truncate_tail_tokens(raw, tail_alloc) if tail_alloc > 0 else ""
    return f"{head}{mark}{tail}", True, (head, tail)


def page_question(question: dict[str, Any] | None, lang: str = "en") -> dict[str, Any] | None:
    """Return a pending question as a page shows it on a card with the ways to answer; None for none.

    For a request for approval (``kind == "permission"``), adds structured
    fields (``wording``, ``subject``, ``subject_cut``, and ``subject_parts``
    when truncated; plus ``content_to`` / ``content_to_cut`` / ``content_to_parts``
    when present) together with a single-language English fallback (``line`` /
    ``line_cut``) so frontends render the prompt in the active UI language from
    their own locale packs without backend 8-locale pre-translation.
    """
    del lang
    if not isinstance(question, dict):
        return None
    if question.get("kind") != "permission":
        return dict(question)
    from config.nekopower_settings import PERMISSION_SUBJECT_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import (
        PERMISSION_CATEGORY_TEXTS,
        PERMISSION_DETAIL_CUT_MARK,
        ROLE_NAMES,
    )

    categories = PERMISSION_CATEGORY_TEXTS["en"]
    mark_en = PERMISSION_DETAIL_CUT_MARK["en"]
    detail = question.get("detail") if isinstance(question.get("detail"), dict) else {}
    wording = _wording(question)
    specific = str(
        detail.get("command")
        or detail.get("path")
        or question.get("key")
        or detail.get("title")
        or detail.get("tool")
        or ""
    )
    subject_en, subject_cut, subject_parts = _cut_permission_piece(
        specific, PERMISSION_SUBJECT_MAX_TOKENS, mark_en
    )
    amounts = {name: str(detail.get(name) or "") for name in ("used", "more", "count")}
    preset = str(detail.get("preset") or "")
    names = {name: " ".join(str(detail.get(name) or "").split()) for name in ("by", "member", "into", "partner")}
    names["role"] = ROLE_NAMES["en"].get(preset, preset)
    line_en = categories.get(wording, categories["other"]).format(detail=subject_en, **amounts, **names).strip()
    content_to_raw = str(detail.get("content_to") or "")
    content_to_en = ""
    content_to_cut = False
    content_to_parts: tuple[str, str] | None = None
    if content_to_raw:
        content_to_en, content_to_cut, content_to_parts = _cut_permission_piece(
            content_to_raw, PERMISSION_SUBJECT_MAX_TOKENS // 2, mark_en
        )
        destination = categories["managed_delivery_content"].format(detail=content_to_en)
        line_en = f"{line_en} · {destination}"
    line_cut = subject_cut or content_to_cut
    card: dict[str, Any] = {
        **question,
        "wording": wording,
        "line": line_en,
        "line_cut": line_cut,
        "subject": subject_en,
        "subject_cut": subject_cut,
    }
    if subject_parts is not None:
        card["subject_parts"] = list(subject_parts)
    if content_to_raw:
        card["content_to"] = content_to_en
        card["content_to_cut"] = content_to_cut
        if content_to_parts is not None:
            card["content_to_parts"] = list(content_to_parts)
    return card


def tokens_text(tokens: int) -> str:
    """Return a number of tokens in a few characters, the same in every language: ``950``, ``12k``, ``1.3M``."""
    tokens = max(0, int(tokens))
    if tokens >= 999_500:
        text = f"{tokens / 1_000_000:.1f}"
        return (text[:-2] if text.endswith(".0") else text) + "M"
    if tokens >= 1_000:
        return f"{round(tokens / 1_000)}k"
    return str(tokens)


def render_question(title: str, question: dict[str, Any], lang: str) -> str:
    """Return a commission's pending question as the sentence she passes on to the user."""
    from config.nekopower_settings import PERMISSION_SUBJECT_MAX_TOKENS, QUESTION_TEXT_MAX_TOKENS
    from config.prompts.prompts_nekopower_brain import PERMISSION_OPTION_NAMES, QUESTION_TEXTS
    from config.prompts._locale import normalize_prompt_locale
    from config.prompts.prompts_sys import _loc
    from utils.tokenize import truncate_to_tokens

    lang = normalize_prompt_locale(lang)
    words = _loc(QUESTION_TEXTS, lang)
    kind = question.get("kind")
    if question.get("plan_approval"):
        plan_title = str(question.get("plan_title") or title or question.get("plan_path") or "").strip()
        raw_steps = question.get("plan_steps")
        steps = (
            int(raw_steps)
            if isinstance(raw_steps, int) and not isinstance(raw_steps, bool) and raw_steps > 0
            else 0
        )
        if steps > 0:
            text = words["plan_approval_steps"].format(title=plan_title, steps=steps)
        else:
            text = words["plan_approval"].format(title=plan_title)
    elif kind == "permission":
        names = _loc(PERMISSION_OPTION_NAMES, lang)
        # Bounded here, on its own: the cut at the end of this function would
        # otherwise take the answers on offer and the instruction to hand the
        # answer back, which come after it in the sentence.
        from utils.tokenize import count_tokens

        from config.prompts.prompts_nekopower_brain import PERMISSION_BUTTONS_ONLY_TEXT

        options = [option for option in question.get("options") or [] if option in names]
        # Typed or said, an answer allows the one request at most: always and
        # this session are named as the buttons' (``decision`` narrows them).
        offered = " / ".join(names[option] for option in options if option in ("once", "deny"))
        by_buttons = [names[option] for option in options if option in ("always", "session")]
        if by_buttons:
            offered += _loc(PERMISSION_BUTTONS_ONLY_TEXT, lang).format(options=" / ".join(by_buttons))
        room = PERMISSION_SUBJECT_MAX_TOKENS
        shown_title = title
        what, cut = _permission_subject_cut(question, lang, room)
        text = words["permission"].format(title=shown_title, what=what, options=offered)
        if question.get("category") == "managed_delivery" or (question.get("detail") or {}).get("content_to"):
            if count_tokens(text) > QUESTION_TEXT_MAX_TOKENS:
                shown_title = ""
                text = words["permission"].format(title=shown_title, what=what, options=offered)
                if count_tokens(text) > QUESTION_TEXT_MAX_TOKENS:
                    room = PERMISSION_SUBJECT_MAX_TOKENS // 2
                    what, cut = _permission_subject_cut(question, lang, room)
                    text = words["permission"].format(title=shown_title, what=what, options=offered)
        if cut:
            # Where to read what she could not say whole; answering her stays
            # as it was. The quoted part, already cut, gives way to it, so
            # the cap below takes none of the sentence.
            from config.prompts.prompts_nekopower_brain import PERMISSION_DETAIL_CUT_HINT

            hint = " " + _loc(PERMISSION_DETAIL_CUT_HINT, lang)
            over = count_tokens(text + hint) - QUESTION_TEXT_MAX_TOKENS
            while over > 0 and room > 0:
                room = max(room - over, 0)
                what, _ = _permission_subject_cut(question, lang, room)
                text = words["permission"].format(title=shown_title, what=what, options=offered)
                over = count_tokens(text + hint) - QUESTION_TEXT_MAX_TOKENS
            text += hint
    elif kind == "confirmation":
        text = words["confirm"].format(title=title, question=str(question.get("question") or "").strip())
    else:
        if kind == "questions":
            asked = _question_lines(question.get("questions"), words)
        else:
            parts = [str(question.get("question") or "").strip(), str(question.get("details") or "").strip()]
            asked = " ".join(part for part in parts if part)
        text = words["ask"].format(title=title, question=asked)
    return truncate_to_tokens(text, QUESTION_TEXT_MAX_TOKENS)


def level_up_line(reached: dict[str, Any], lang: str) -> str:
    """Return the sentence that tells her a task agent reached a level: who, as the user calls it, and which."""
    from config.prompts._locale import normalize_prompt_locale
    from config.prompts.prompts_nekopower_brain import LEVEL_UP_TEXT, ROLE_NAMES
    from config.prompts.prompts_sys import _loc
    from nekopower.host.decision import quote_data

    lang = normalize_prompt_locale(lang)
    preset = str(reached.get("preset") or "")
    who = _loc(ROLE_NAMES, lang).get(preset, preset or "familiar")
    if reached.get("title"):
        # Quoted as the rest of what the host did not write: nothing in a title ends the sentence.
        who = f"{who} {quote_data(str(reached['title']))}"
    return _loc(LEVEL_UP_TEXT, lang).format(who=who, level=int(reached["level"]))


def with_level_up(kind: str, payload: dict[str, Any], reached: dict[str, Any]) -> dict[str, Any]:
    """Return the report of a commission that was done with one more sentence: its task agent reached a level.

    Of a ``task_result`` only, and from level ``growth.TOLD_FROM`` on
    (the level every task agent reaches with its first commission is
    put on record and shown, and not said). At the end of what she is
    handed (``summary``, and ``detail`` where it has one), which stay
    within the limit they had: the result gives way, not the sentence.
    What a page shows of the result (``text``) is left as it is; pages
    show the level with the task. Runs on the ledger's thread
    (``Ledger.transition``).
    """
    from nekopower.host.growth import TOLD_FROM

    if kind != KIND_TASK_RESULT or int(reached["level"]) < TOLD_FROM:
        return payload
    from config import TASK_LARGE_DETAIL_MAX_TOKENS, TASK_SUMMARY_MAX_TOKENS
    from config.nekopower_settings import TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
    from utils.tokenize import count_tokens, truncate_to_tokens

    line = level_up_line(reached, str(reached.get("lang") or "en"))
    room = count_tokens(line) + 1
    told = dict(payload)
    for name, limit in (
        ("summary", TASK_SUMMARY_MAX_TOKENS),
        ("detail", TASK_LARGE_DETAIL_MAX_TOKENS),
        ("spoken_brief", TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS),
    ):
        if name not in told:
            continue
        said = str(told.get(name) or "")
        if said:
            told[name] = truncate_to_tokens(said, max(limit - room, 0)) + "\n" + line
    return told


def _truncate_ui_notice(
    notice: dict[str, Any],
    *,
    summary_budget: int,
    detail_budget: int,
) -> dict[str, Any]:
    """Bound every free-text field in a structured HUD ``ui_notice`` payload.

    Mirrors ``text`` / ``error_message`` truncation in ``task_result_report`` so
    a long task reply (``prefix_text``) or runtime traceback (``params.detail``)
    cannot bypass HUD token budgets once the frontend renders ``ui_notice``.
    """
    from utils.tokenize import truncate_to_tokens

    def _bound_param(name: str, value: Any) -> Any:
        if isinstance(value, str):
            limit = detail_budget if name == "detail" else summary_budget
            return truncate_to_tokens(value, limit)
        if isinstance(value, dict) and isinstance(value.get("parts"), list):
            return _bound_part(value)
        return value

    def _bound_part(part: Any) -> Any:
        if isinstance(part, str):
            return truncate_to_tokens(part, summary_budget)
        if not isinstance(part, dict):
            return part
        out = dict(part)
        if isinstance(out.get("parts"), list):
            out["parts"] = [_bound_part(item) for item in out["parts"]]
        if isinstance(out.get("params"), dict):
            out["params"] = {k: _bound_param(k, v) for k, v in out["params"].items()}
        if isinstance(out.get("fallback"), str):
            out["fallback"] = truncate_to_tokens(out["fallback"], summary_budget)
        return out

    bounded = dict(notice)
    if isinstance(bounded.get("prefix_text"), str) and bounded["prefix_text"]:
        bounded["prefix_text"] = truncate_to_tokens(bounded["prefix_text"], summary_budget)
    if isinstance(bounded.get("parts"), list):
        bounded["parts"] = [_bound_part(item) for item in bounded["parts"]]
    if isinstance(bounded.get("params"), dict):
        bounded["params"] = {k: _bound_param(k, v) for k, v in bounded["params"].items()}
    if isinstance(bounded.get("fallback"), str):
        bounded["fallback"] = truncate_to_tokens(bounded["fallback"], summary_budget)
    return bounded


class Reporter:
    """Stores reports in the outbox and nudges the sender."""

    def __init__(self, ledger: Ledger, sender: OutboxSender | None = None) -> None:
        self._ledger = ledger
        self._sender = sender
        # Whether a page on the screen shows a session just now (``journal.stream.Hub.seen``); None: none can.
        self.seen: Callable[[str], bool] | None = None

    async def _add(self, commission: Commission | None, kind: str, payload: dict[str, Any], **how: Any) -> int:
        item_id = await self._ledger.outbox_add(commission.id if commission else None, kind, payload, **how)
        if self._sender is not None:
            self._sender.kick()
        return item_id

    def task_result_report(
        self,
        commission: Commission,
        *,
        channel: str,
        success: bool,
        summary: str,
        status: str,
        shown: str | None = None,
        ui_notice: dict[str, Any] | None = None,
        detail: str = "",
        error_message: str = "",
        source_kind: str = "",
        source_name: str = "",
        delivery_mode: str = "proactive",
        result_kind: str = "task_result",
        expires_in_s: float | None = None,
        visibility: list[str] | None = None,
        media_artifacts: list[dict[str, Any]] | None = None,
        output_hint: str = "",
        spoken_brief: str | None = None,
        outcome_brief: str | None = None,
        commission_ref: dict[str, Any] | None = None,
        highlights: list[str] | None = None,
        has_diff: bool = False,
        has_plan: bool = False,
        landed_files_count: int = 0,
        before: str = "",
    ) -> tuple[str, dict[str, Any]] | None:
        """Build the ``(kind, payload)`` row that reports how a commission ended.

        Stores nothing. Returns None for a silent commission and for one
        started by another task agent, which are not reported to her.
        ``shown`` is what the HUD shows, when that is not ``summary``.
        ``before`` is what its task agent reported done before that and nobody
        was told: ahead of each of these, within the room each has (``within``).
        ``ui_notice``, when given, carries structured frontend i18n keys so the
        HUD renders the notice in the active UI language while keeping ``text``
        as fallback.
        ``visibility``, when given, says where it is shown as it is written
        (``[]``: nowhere); without it the main server shows it on the HUD.
        ``spoken_brief``, ``outcome_brief``, and ``commission_ref`` populate the
        quad-surface presentation contract (250-token spoken brief, 48-char
        HUD summary, and deep-link reference) alongside legacy fields.
        """
        if commission.parent_id is not None or delivery_mode == "silent":
            return None
        from config import TASK_ERROR_MAX_TOKENS, TASK_LARGE_DETAIL_MAX_TOKENS, TASK_SUMMARY_MAX_TOKENS
        from config.nekopower_settings import (
            TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS,
            TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS,
        )
        from nekopower.host.commission_archive import (
            build_commission_ref,
            build_spoken_brief,
            extract_outcome_brief,
        )
        from nekopower.runtime.reported import within
        from utils.tokenize import truncate_to_tokens

        raw_summary = str(summary or "")
        raw_shown = str(shown) if shown is not None else ""
        raw_error = str(error_message or "")
        # Auto-generate the 250-token spoken_brief only for task_agent commissions
        # (which persist full_result and render companion cards). Direct plugin
        # completions keep their full summary/detail budget unless explicitly given.
        resolved_spoken_brief: str | None = None
        if spoken_brief is not None:
            resolved_spoken_brief = build_spoken_brief(
                spoken_brief,
                max_tokens=TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS,
            )
        elif channel == "task_agent":
            resolved_spoken_brief = within(
                TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS,
                *(build_spoken_brief(part, max_tokens=TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS) for part in (raw_summary, before)),
            )
        resolved_outcome_brief = extract_outcome_brief(
            outcome_brief if outcome_brief is not None else (raw_shown or raw_summary or raw_error or before),
            max_chars=TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS,
        )
        resolved_ref = (
            dict(commission_ref)
            if isinstance(commission_ref, dict) and commission_ref
            else build_commission_ref(
                commission.id,
                familiar=getattr(commission, "session_id", None),
                project=getattr(commission, "project", None),
                tab="overview",
            )
        )

        summary = within(TASK_SUMMARY_MAX_TOKENS, raw_summary, before)
        payload: dict[str, Any] = {
            "lanlan_name": commission.lanlan_name,
            "task_id": commission.id,
            "channel": channel,
            "status": status,
            "success": success,
            # The HUD uses the summary when no separate display text was supplied.
            "text": within(TASK_SUMMARY_MAX_TOKENS, raw_shown, before) if raw_shown else summary,
            "summary": summary,
            "detail": within(TASK_LARGE_DETAIL_MAX_TOKENS, detail, before) if detail or before else "",
            "outcome_brief": resolved_outcome_brief,
            "commission_ref": resolved_ref,
            "error_message": truncate_to_tokens(raw_error, TASK_ERROR_MAX_TOKENS) if raw_error else "",
            "source_kind": source_kind,
            "source_name": source_name,
            "delivery_mode": delivery_mode,
            "result_kind": result_kind,
            "expires_in_s": expires_in_s,
            "title": commission.title,
        }
        if resolved_spoken_brief is not None:
            payload["spoken_brief"] = resolved_spoken_brief
        if isinstance(ui_notice, dict) and ui_notice:
            payload["ui_notice"] = _truncate_ui_notice(
                ui_notice,
                summary_budget=TASK_SUMMARY_MAX_TOKENS,
                detail_budget=TASK_ERROR_MAX_TOKENS,
            )
        if visibility is not None:
            payload["visibility"] = list(visibility)
        if highlights:
            clean_highlights = [str(item).strip() for item in highlights if str(item).strip()][:3]
            if clean_highlights:
                payload["highlights"] = clean_highlights
        if has_diff:
            payload["has_diff"] = True
        if has_plan:
            payload["has_plan"] = True
        if landed_files_count > 0:
            payload["landed_files_count"] = int(landed_files_count)
        if media_artifacts:
            payload["media_artifacts"] = list(media_artifacts)
            payload["report_id"] = uuid.uuid4().hex
        if output_hint:
            payload["output_hint"] = str(output_hint)
        return KIND_TASK_RESULT, payload

    async def task_result(
        self,
        commission: Commission,
        *,
        channel: str,
        success: bool,
        summary: str,
        status: str,
        shown: str | None = None,
        ui_notice: dict[str, Any] | None = None,
        detail: str = "",
        error_message: str = "",
        source_kind: str = "",
        source_name: str = "",
        delivery_mode: str = "proactive",
        result_kind: str = "task_result",
        expires_in_s: float | None = None,
        visibility: list[str] | None = None,
        media_artifacts: list[dict[str, Any]] | None = None,
        output_hint: str = "",
        spoken_brief: str | None = None,
        outcome_brief: str | None = None,
        commission_ref: dict[str, Any] | None = None,
        highlights: list[str] | None = None,
        has_diff: bool = False,
        has_plan: bool = False,
        landed_files_count: int = 0,
    ) -> int | None:
        """Report how a commission ended. Nothing is stored for a silent one.

        This stores the row in a transaction of its own; to store it with the
        status change, use ``task_result_report`` and ``transition``.
        """
        report = self.task_result_report(
            commission,
            channel=channel,
            success=success,
            summary=summary,
            status=status,
            shown=shown,
            ui_notice=ui_notice,
            detail=detail,
            error_message=error_message,
            source_kind=source_kind,
            source_name=source_name,
            delivery_mode=delivery_mode,
            result_kind=result_kind,
            expires_in_s=expires_in_s,
            visibility=visibility,
            media_artifacts=media_artifacts,
            output_hint=output_hint,
            spoken_brief=spoken_brief,
            outcome_brief=outcome_brief,
            commission_ref=commission_ref,
            highlights=highlights,
            has_diff=has_diff,
            has_plan=has_plan,
            landed_files_count=landed_files_count,
        )
        if report is None:
            return None
        kind, payload = report
        return await self._add(commission, kind, payload)

    async def transition(
        self,
        commission_id: str,
        status: str,
        *,
        reason: str = "",
        report: tuple[str, dict[str, Any]] | None = None,
        unreported: tuple[str, dict[str, Any]] | None = None,
        archive_full_result: str | None = None,
        archive_artifacts: list[dict[str, Any]] | None = None,
        preserve_archive_full_result: bool = False,
        **values: Any,
    ) -> Transition:
        """Change a commission's status and store ``report`` in the same transaction.

        Same as ``Ledger.transition`` otherwise. ``report`` is what
        ``task_result_report`` built, or None to report nothing: then
        ``unreported`` is stored, where there is one (what ``hud_note``
        built, of something the user is to know in any case). When the
        change is refused nothing is stored, and the sender is nudged only
        when a row was stored. Where the change brought the commission's
        task agent to a level, the report says so (``with_level_up``).
        ``archive_full_result`` and ``archive_artifacts`` are written into
        ``commission_archives`` inside the same transaction.
        """
        told = report if report is not None else unreported
        moved = await self._ledger.transition(
            commission_id,
            status,
            reason=reason,
            outbox=[told] if told is not None else (),
            leveled=with_level_up,
            archive_full_result=archive_full_result,
            archive_artifacts=archive_artifacts,
            preserve_archive_full_result=preserve_archive_full_result,
            **values,
        )
        if moved.outbox_ids and self._sender is not None:
            self._sender.kick()
        return moved

    async def question(self, commission: Commission, question: dict[str, Any], *, again: bool = False) -> int | None:
        """Report that a commission waits for the user to answer or approve.

        ``again``: this was tried before, and is stored once all the same
        (``Ledger.outbox_add``).

        ``text`` is the question as one sentence for her to pass on, in the
        commission's language; ``question`` keeps its parts, and ``card``
        is those as an interface shows them with buttons.

        Of work the user handed over in the agency, while a page there is on
        the screen that shows who asks (``_user_sees``), she is not told yet:
        what is stored is held for ``QUESTION_HELD_WHILE_SEEN_SECONDS``.
        Answered, taken back or stopped before that, it goes with the
        question (``Ledger.transition``) and she never passes it on; it is
        told her once in any other case, and at once where the page goes
        (``nobody_sees``). That she has not said it yet is on record by that
        row alone.
        """
        from config.nekopower_settings import QUESTION_HELD_WHILE_SEEN_SECONDS
        from nekopower.host.commission_archive import build_commission_ref

        root = commission
        payload = {
            "lanlan_name": root.lanlan_name,
            "task_id": commission.id,
            "title": commission.title,
            "question": question,
            # The same as a card of a page shows it (``page_question``).
            "card": page_question(question, commission.lang or "en"),
            "route": commission.route,
            "text": render_question(commission.title, question, commission.lang or "en"),
            "commission_ref": build_commission_ref(
                commission.id,
                familiar=getattr(commission, "session_id", None),
                project=getattr(commission, "project", None),
                tab="plan" if question.get("plan_approval") else "overview",
            ),
            "delivery_mode": "proactive",
        }
        if not self._user_sees(commission):
            return await self._add(commission, KIND_QUESTION, payload, again=again)
        item_id = await self._add(commission, KIND_QUESTION, payload, held=QUESTION_HELD_WHILE_SEEN_SECONDS, again=again)
        if not self._user_sees(commission):
            # The page went as it was being written, which found nothing to let go of yet.
            await self.nobody_sees([str(commission.session_id)])
        return item_id

    def _user_sees(self, commission: Commission) -> bool:
        """Whether the user, who handed this over in the agency, has the session that asks on the screen there."""
        return (
            commission.source == "console" and bool(commission.session_id)
            and self.seen is not None and self.seen(str(commission.session_id))
        )

    async def nobody_sees(self, session_ids: Iterable[str]) -> None:
        """No page on the screen shows these sessions any more: what they ask and she was not told yet, she is told."""
        if await self._ledger.outbox_let_go(session_ids) and self._sender is not None:
            self._sender.kick()

    async def correction(self, commission: Commission, *, reason: str, detail: str = "", text: str = "") -> int | None:
        """Report that what she was told about a dispatch turned out wrong.

        ``reason`` is ``no_capability`` (accepted, but nothing can do it) or
        ``duplicate`` (accepted, but it repeats something under way).
        """
        if commission.parent_id is not None:
            return None
        payload = {
            "lanlan_name": commission.lanlan_name,
            "task_id": commission.id,
            "title": commission.title,
            "reason": reason,
            "detail": detail,
            "text": text,
            "delivery_mode": "proactive",
        }
        return await self._add(commission, KIND_CORRECTION, payload)

    async def receipt(
        self, lanlan_name: str, *, kind: str, text: str, commission: Commission | None = None, urgent: bool = False
    ) -> int:
        """Report the conclusion of a first round that outlasted its budget.

        She answered "received" meanwhile. A conclusion that agrees with that
        (accepted, passed on, stopped) comes along with her next turn; one
        she has to act on (nothing can do it, it repeats something, it is
        unclear which task is meant) wakes her, and so does one that is
        ``urgent`` (what the sentence did with the work could not be told:
        taken for new work, a question it may have answered still waits).
        """
        payload = {
            "lanlan_name": lanlan_name,
            "task_id": commission.id if commission else None,
            "receipt": kind,
            "text": text,
            "delivery_mode": "passive" if kind in QUIET_RECEIPTS and not urgent else "proactive",
        }
        return await self._add(commission, KIND_RECEIPT, payload)

    async def note(
        self,
        lanlan_name: str,
        *,
        about: str,
        text: str,
        commission: Commission | None = None,
        ui_notice: dict[str, Any] | None = None,
    ) -> int:
        """Show the user something of the host itself, as it is written: on the HUD, and to no model.

        For what is about how NekoPower is set (the context length a model
        is counted with, say), which the user is to know and no model has
        any use for: she is not told, so it is in nobody's context, costs
        no model call and no token, and is not worded anew. ``text`` is
        the fallback string; ``ui_notice`` carries frontend i18n keys so the
        HUD renders in the active UI language.

        Not tied to a commission in what is sent: it is about the host.
        Shown once, where a front end is connected then; what it says is
        on record wherever the host keeps it, for a screen to show later.
        """
        kind, payload = self.hud_note(lanlan_name, about=about, text=text, ui_notice=ui_notice)
        return await self._add(commission, kind, payload)

    @staticmethod
    def hud_note(
        lanlan_name: str, *, about: str, text: str, ui_notice: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Build what ``note`` stores, to be stored with something else (``transition``)."""
        payload: dict[str, Any] = {
            "lanlan_name": lanlan_name,
            "task_id": None,
            "receipt": about,
            "text": text,
            # Not into her context, and shown on the HUD (``send_report``
            # of the agent server reads both).
            "delivery_mode": "silent",
            "visibility": ["hud"],
        }
        if isinstance(ui_notice, dict) and ui_notice:
            from config import TASK_ERROR_MAX_TOKENS, TASK_SUMMARY_MAX_TOKENS

            payload["ui_notice"] = _truncate_ui_notice(
                ui_notice,
                summary_budget=TASK_SUMMARY_MAX_TOKENS,
                detail_budget=TASK_ERROR_MAX_TOKENS,
            )
        return KIND_RECEIPT, payload

    async def turn_notice(
        self,
        lanlan_name: str,
        *,
        reason: str,
        text: str,
        delivery_mode: str = "proactive",
        commission: Commission | None = None,
        filed_task: dict[str, str] | None = None,
    ) -> int:
        """Report what the turn check found: something she said does not match what was done.

        ``reason`` is ``can_do`` (she said it cannot be done; it can),
        ``no_record`` (she said it is done; no task says so), ``looked_up``
        (the same, right after an answer told her what is done), ``filed`` (she
        agreed; it was dispatched for her) or ``promised_failed`` (she agreed;
        it could not be dispatched).

        ``filed_task`` (``turn_key``, ``task``, ``receipt``) comes with a task
        handed over for her. Main puts it into the turn it belongs to, and
        tells her by this notice only where that turn is not in front of her.
        """
        payload = {
            "lanlan_name": lanlan_name,
            "task_id": commission.id if commission else None,
            "title": commission.title if commission else "",
            "reason": reason,
            "detail": "",
            "text": text,
            "delivery_mode": delivery_mode,
        }
        if filed_task:
            payload["filed_task"] = dict(filed_task)
        return await self._add(commission, KIND_CORRECTION, payload)

    async def builtin_turn_check(
        self,
        lanlan_name: str,
        *,
        event_id: str,
        verdict: str,
        lang: str,
        user_turn_serial: int,
        created_at: float | None = None,
    ) -> int:
        """Queue a "builtin" verdict for ``main_server`` (main_logic.toolkit.turn_check)."""
        payload = {
            "event_id": event_id,
            "lanlan_name": lanlan_name,
            "verdict": verdict,
            "lang": lang,
            "user_turn_serial": int(user_turn_serial),
            "created_at": float(created_at if created_at is not None else self._ledger._clock()),
        }
        return await self._add(None, KIND_BUILTIN_TURN_CHECK, payload)

    async def self_settings_turn_check(
        self,
        lanlan_name: str,
        *,
        event_id: str,
        verdict: str,
        task: str,
        user_text: str,
        reply_text: str,
        conversation_id: str | None = None,
        source_message_ref: str | None = None,
        lang: str = "en",
        dispatch_generation: int = 0,
        looked_up_status: bool = False,
        allow_external_fallback: bool = True,
        raw_scope: str = "",
        effective_scope: str = "settings",
        promoted_by_guard: bool = False,
        created_at: float | None = None,
        settings_write_generation: int | None = None,
    ) -> int:
        """Queue a self-settings turn-check handoff for ``main_server`` via the durable outbox."""
        payload = {
            "event_id": event_id,
            "lanlan_name": lanlan_name,
            "verdict": verdict,
            "task": task,
            "user_text": user_text,
            "reply_text": reply_text,
            "conversation_id": conversation_id,
            "source_message_ref": source_message_ref,
            "lang": lang,
            "dispatch_generation": int(dispatch_generation),
            "looked_up_status": bool(looked_up_status),
            "allow_external_fallback": bool(allow_external_fallback),
            "raw_scope": raw_scope,
            "effective_scope": effective_scope,
            "promoted_by_guard": bool(promoted_by_guard),
            "created_at": float(created_at if created_at is not None else self._ledger._clock()),
        }
        if isinstance(settings_write_generation, int) and not isinstance(settings_write_generation, bool):
            payload["settings_write_generation"] = settings_write_generation
        return await self._add(None, KIND_SELF_SETTINGS_TURN_CHECK, payload)
