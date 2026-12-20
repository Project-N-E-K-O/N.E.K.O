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

"""Shared turn-check verdict core and zero-token setting cues (L1).

Lives in ``utils`` so both ``nekopower/host`` (L5, NekoPower ON) and
``main_logic`` (L2, NekoPower OFF) share one exact verdict parser,
scope normalizer, D28 second-look judge, and zero-token setting gate
without violating module layering.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
import logging
import re
from typing import Any, Protocol

logger = logging.getLogger(__name__)

# Tier identifier used by both DecisionLLM and ConfiguredTurnCheckLLM.
TIER_TURN_CHECK = "turn_check"

# The turn check's second look scales the probability of "nothing to act on" by
# this before the verdicts are compared (owner decision D28).
TURN_CHECK_NONE_WEIGHT = 0.75

# Valid canonical scopes for non-"none" verdicts.
_SCOPE_ANNOTATION_RE = re.compile(r"^(settings|external|builtin|both)(?:\s*[(（:：-][^|/]*)?$")

_JSON_DECODER = json.JSONDecoder()
_MAX_EMBEDDED_TRAILING_COMMA_RETRIES = 32
_OPENING_FENCE_RE = re.compile(r"\A```[A-Za-z0-9_-]*[ \t]*\r?\n?")
_CLOSING_FENCE_RE = re.compile(r"\r?\n?[ \t]*```\Z")


@dataclass(slots=True)
class TurnVerdict:
    """What the turn check concluded about one finished turn."""

    # "none", "unable", "promised" or "claimed_done".
    kind: str
    # The action the turn was about, in one sentence; empty for "none".
    task: str = ""
    model_calls: int = 0
    # Normalized scope: "settings", "external", "builtin", "both", or "" when kind == "none".
    scope: str = ""
    # Raw parsed scope returned by the model before defaulting/guarding ("" if absent/invalid).
    raw_scope: str = ""


class TurnCheckLLM(Protocol):
    """Minimal LLM interface required by :func:`judge_turn_with_llm`."""

    async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
        """Return the text of one completion for ``tier``."""


def user_turn_key(conversation_id: str | None, user_turn_serial: Any, user_text: str) -> str:
    """Name one turn of the user's, the same on both sides of a turn check; "" when it cannot be.

    Main computes it when it hands the words to her reply, the agent process
    when it checks that turn. The serial alone would not do: a reply that ends
    late may carry the serial of one turn and the words of the next, and it
    starts over with the process. The words go in as a digest only.
    """
    words = " ".join(str(user_text or "").split())
    if (
        not conversation_id or not words
        or not isinstance(user_turn_serial, int) or isinstance(user_turn_serial, bool)
    ):
        return ""
    digest = hashlib.sha256(f"{conversation_id}\n{words}".encode("utf-8", "replace")).hexdigest()
    return f"{user_turn_serial}:{digest[:24]}"


# ---------------------------------------------------------------------------
# JSON object parsing (shared with nekopower.host.decision)
# ---------------------------------------------------------------------------


def _strip_fences(text: str) -> str:
    """Remove a Markdown fence around the whole answer; fences inside it stay."""
    text = text.strip()
    if text.startswith("```"):
        text = _CLOSING_FENCE_RE.sub("", _OPENING_FENCE_RE.sub("", text, count=1), count=1).strip()
    return text


def _drop_trailing_commas(text: str) -> str:
    """Remove commas right before a closing brace or bracket, outside strings."""
    out: list[str] = []
    in_string = False
    escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == ",":
            ahead = index + 1
            while ahead < len(text) and text[ahead] in " \t\r\n":
                ahead += 1
            if ahead < len(text) and text[ahead] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def _loads(text: str) -> Any:
    """Parse ``text`` as it is; only when that fails, again without trailing commas."""
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(_drop_trailing_commas(text))


def _extract_embedded_json_object(text: str) -> dict[str, Any] | None:
    """Scan ``text`` for the first valid JSON object using stdlib ``raw_decode``.

    Tries strict ``raw_decode`` at each ``{`` first so nested objects and braces
    inside strings are parsed accurately; only if strict decoding fails on a
    candidate containing commas does it retry after stripping trailing commas.
    """
    search_from = 0
    trailing_comma_retries = 0
    while True:
        start = text.find("{", search_from)
        if start < 0:
            return None
        try:
            value, _end = _JSON_DECODER.raw_decode(text, start)
        except ValueError:
            value = None
            if (
                trailing_comma_retries < _MAX_EMBEDDED_TRAILING_COMMA_RETRIES
                and "," in text[start:]
            ):
                trailing_comma_retries += 1
                try:
                    value, _end = _JSON_DECODER.raw_decode(_drop_trailing_commas(text[start:]))
                except ValueError:
                    value = None
        if isinstance(value, dict):
            return value
        search_from = start + 1


def parse_json_object(raw: str) -> dict[str, Any] | None:
    """Return the JSON object in a model answer, tolerating fences and trailing commas.

    The answer is parsed as it is first. Only when that fails are trailing
    commas removed, and never inside a string: what the model wrote into an
    argument reaches the plugin unchanged.
    """
    text = _strip_fences(raw)
    if not text:
        return None
    try:
        value = _loads(text)
    except ValueError:
        return _extract_embedded_json_object(text)
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------------------
# Scope normalization & D28 probability reading
# ---------------------------------------------------------------------------


def parse_turn_check_scope(raw_scope: Any) -> str:
    """Parse a raw ``scope`` field into a canonical scope or ``""`` when invalid.

    Rejects literal template echoes containing ``|`` or ``/`` (such as
    ``"external|settings|both"``, ``"settings|external|both"``, or
    ``"settings/external"``) and matches only exact enum values or a single
    value followed by a safe trailing annotation.
    """
    if not isinstance(raw_scope, str):
        return ""
    cleaned = " ".join(raw_scope.strip().lower().split())
    if not cleaned or "|" in cleaned or "/" in cleaned:
        return ""
    match = _SCOPE_ANNOTATION_RE.match(cleaned)
    if match is None:
        return ""
    return match.group(1)


def normalize_turn_check_scope(raw_scope: Any, verdict: str) -> str:
    """Normalize ``scope`` for a resolved turn-check ``verdict``.

    Forces ``""`` whenever ``verdict == "none"``; defaults missing or invalid
    scopes to ``"external"`` when ``verdict != "none"``.
    """
    if verdict == "none":
        return ""
    parsed = parse_turn_check_scope(raw_scope)
    return parsed if parsed else "external"


def _option_probabilities(answer: Any) -> dict[str, float]:
    """Return an answer's option probabilities; empty without them."""
    probs: dict[str, float] = {}
    for key, value in (getattr(answer, "probabilities", None) or {}).items():
        try:
            probs[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return probs


def turn_verdict_from(answer: Any) -> str | None:
    """Return the turn check verdict the second look gives, or None without probabilities."""
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_DECISION_VERDICT_OF, TURN_CHECK_VERDICTS

    probs = _option_probabilities(answer)
    if not probs:
        return None
    mass = {verdict: 0.0 for verdict in TURN_CHECK_VERDICTS}
    for option, p in probs.items():
        verdict = TURN_CHECK_DECISION_VERDICT_OF.get(option)
        if verdict is not None:
            mass[verdict] += p
    mass["none"] *= TURN_CHECK_NONE_WEIGHT
    return max(TURN_CHECK_VERDICTS, key=lambda verdict: mass[verdict])


# ---------------------------------------------------------------------------
# Zero-token setting cues (pre-gate & strict external -> settings guard)
# ---------------------------------------------------------------------------


def _compile_cue_table(table: dict[str, Sequence[str]]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for patterns in table.values():
        for pattern in patterns:
            compiled.append(re.compile(pattern, re.IGNORECASE))
    return compiled


class _SettingCues:
    """Compiled self-settings cue patterns, built lazily on first use."""

    _gate: list[re.Pattern[str]] | None = None
    _strict: list[re.Pattern[str]] | None = None
    _external_subjects: list[re.Pattern[str]] | None = None

    @classmethod
    def gate(cls) -> list[re.Pattern[str]]:
        if cls._gate is None:
            from config.prompts.prompts_self_settings import SELF_SETTINGS_TURN_CHECK_CUES

            cls._gate = _compile_cue_table(SELF_SETTINGS_TURN_CHECK_CUES)
        return cls._gate

    @classmethod
    def strict(cls) -> list[re.Pattern[str]]:
        if cls._strict is None:
            from config.prompts.prompts_self_settings import SELF_SETTINGS_TURN_CHECK_STRICT_CUES

            cls._strict = _compile_cue_table(SELF_SETTINGS_TURN_CHECK_STRICT_CUES)
        return cls._strict

    @classmethod
    def external_subjects(cls) -> list[re.Pattern[str]]:
        if cls._external_subjects is None:
            from config.prompts.prompts_self_settings import SELF_SETTINGS_EXTERNAL_SUBJECT_CUES

            cls._external_subjects = _compile_cue_table(SELF_SETTINGS_EXTERNAL_SUBJECT_CUES)
        return cls._external_subjects


def has_external_subject_cue(*texts: str) -> bool:
    """Return whether any text mentions an external OS, browser, or third-party app subject."""
    combined = "\n".join(str(t or "") for t in texts if t).strip()
    if not combined:
        return False
    return any(pattern.search(combined) for pattern in _SettingCues.external_subjects())


def looks_like_settings_request(user_text: str, reply_text: str = "") -> bool:
    """Zero-token pre-gate: whether this turn appears to reference app or character settings."""
    combined = "\n".join(part for part in (str(user_text or "").strip(), str(reply_text or "").strip()) if part)
    if not combined:
        return False
    return any(pattern.search(combined) for pattern in _SettingCues.gate())


_builtin_cues: list[re.Pattern[str]] | None = None


def _builtin_cue_patterns() -> list[re.Pattern[str]]:
    global _builtin_cues
    if _builtin_cues is None:
        from config.prompts.prompts_toolkit import TOOLKIT_TURN_CHECK_CUES

        _builtin_cues = _compile_cue_table(TOOLKIT_TURN_CHECK_CUES)
    return _builtin_cues


def looks_like_builtin_request(user_text: str, reply_text: str = "") -> bool:
    """Zero-token pre-gate: whether this turn may be about something she can do herself (the toolkit)."""
    combined = "\n".join(part for part in (str(user_text or "").strip(), str(reply_text or "").strip()) if part)
    if not combined:
        return False
    return any(pattern.search(combined) for pattern in _builtin_cue_patterns())


def looks_like_strict_neko_setting(user_text: str, task: str = "") -> bool:
    """Zero-token strict guard: whether an ``external`` verdict clearly names a N.E.K.O. setting.

    Uses ``SELF_SETTINGS_TURN_CHECK_STRICT_CUES`` (unambiguous N.E.K.O., character,
    dialogue, or canonical setting cues) while suppressing whenever an external OS,
    browser, document, developer-tool, or third-party app subject is mentioned so
    external requests stay on the external route.
    """
    combined = "\n".join(part for part in (str(user_text or "").strip(), str(task or "").strip()) if part)
    if not combined:
        return False
    return (
        any(pattern.search(combined) for pattern in _SettingCues.strict())
        and not has_external_subject_cue(user_text, task)
    )


# ---------------------------------------------------------------------------
# Shared turn-check judge (Stage 1 chat + Stage 2 D28 second look)
# ---------------------------------------------------------------------------


async def _turn_second_look(llm: Any, state: str) -> tuple[bool, str | None]:
    """Run the D28 decision second look when ``llm`` supports ``decide``."""
    decide = getattr(llm, "decide", None)
    if decide is None:
        return False, None
    from config.prompts.prompts_nekopower_brain import TURN_CHECK_DECISION_INSTRUCTIONS, TURN_CHECK_DECISION_OPTIONS
    from utils.decision_client import ChoiceQuestion
    from utils.decision_client.routing import SITE_TURN_CHECK

    try:
        answers = await decide(
            TIER_TURN_CHECK,
            SITE_TURN_CHECK,
            state=state,
            questions={
                "verdict": ChoiceQuestion(
                    instructions=TURN_CHECK_DECISION_INSTRUCTIONS,
                    criteria=dict(TURN_CHECK_DECISION_OPTIONS),
                )
            },
            rehost=True,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the chat prompt verdict still stands
        logger.info("decision question for %s skipped: %s", SITE_TURN_CHECK, type(exc).__name__)
        answers = {}
    return answers is not None, turn_verdict_from((answers or {}).get("verdict"))


async def judge_turn_with_llm(
    llm: Any, user_text: str, reply_text: str, lang: str, *, before_text: str = "",
) -> TurnVerdict:
    """Classify one finished turn with the small model plus optional D28 second look.

    ``before_text`` is what she had said right before the user's sentence: it
    tells what a short answer is about, and is not judged itself.
    """
    from config.nekopower_settings import (
        TURN_CHECK_BEFORE_MAX_TOKENS,
        TURN_CHECK_REPLY_MAX_TOKENS,
        TURN_CHECK_TASK_MAX_TOKENS,
        TURN_CHECK_USER_TEXT_MAX_TOKENS,
    )
    from config.prompts._locale import normalize_prompt_locale
    from config.prompts.prompts_nekopower_brain import (
        TURN_CHECK_BEFORE_TEMPLATE,
        TURN_CHECK_INPUT_TEMPLATE,
        TURN_CHECK_PROMPT,
        TURN_CHECK_VERDICTS,
    )
    from config.prompts.prompts_sys import _loc
    from utils.tokenize import truncate_tail_tokens, truncate_to_tokens

    norm_lang = normalize_prompt_locale(lang)
    bounded_user = truncate_to_tokens(str(user_text or ""), TURN_CHECK_USER_TEXT_MAX_TOKENS)
    bounded_reply = truncate_to_tokens(str(reply_text or ""), TURN_CHECK_REPLY_MAX_TOKENS)
    state = TURN_CHECK_INPUT_TEMPLATE.format(user_text=bounded_user, reply_text=bounded_reply)
    before = truncate_tail_tokens(" ".join(str(before_text or "").split()), TURN_CHECK_BEFORE_MAX_TOKENS)
    if before:
        state = TURN_CHECK_BEFORE_TEMPLATE.format(before_text=before) + state
    messages = [
        {"role": "system", "content": _loc(TURN_CHECK_PROMPT, norm_lang)},
        {"role": "user", "content": state},
    ]
    try:
        raw = await llm.complete(TIER_TURN_CHECK, messages)
    except asyncio.CancelledError:
        raise
    except _TurnCheckUnconfiguredError:
        logger.debug("turn check skipped: recognition model slot is not configured")
        return TurnVerdict(kind="none", model_calls=0)
    except Exception as exc:  # noqa: BLE001 - an unanswered check changes nothing
        logger.warning("turn check failed: %s", type(exc).__name__)
        return TurnVerdict(kind="none", model_calls=1)

    answer = parse_json_object(raw) or {}
    kind = str(answer.get("verdict") or "").strip().lower()
    if kind not in TURN_CHECK_VERDICTS:
        kind = "none"
    task = answer.get("task")
    task = " ".join(task.split()) if isinstance(task, str) else ""
    raw_scope = answer.get("scope")
    parsed_raw_scope = parse_turn_check_scope(raw_scope)
    calls = 1
    if kind != "none":
        asked, checked = await _turn_second_look(llm, messages[1]["content"])
        if asked:
            calls = 2
        if checked is not None:
            kind = checked

    if kind == "none":
        return TurnVerdict(kind="none", task="", model_calls=calls, scope="", raw_scope="")

    scope = normalize_turn_check_scope(raw_scope, kind)
    return TurnVerdict(
        kind=kind,
        task=truncate_to_tokens(task, TURN_CHECK_TASK_MAX_TOKENS),
        model_calls=calls,
        scope=scope,
        raw_scope=parsed_raw_scope,
    )


# ---------------------------------------------------------------------------
# ConfiguredTurnCheckLLM for in-process main_server execution (NekoPower OFF)
# ---------------------------------------------------------------------------


class _TurnCheckUnconfiguredError(RuntimeError):
    """Raised when the recognition slot has no usable model or credentials configured."""


class ConfiguredTurnCheckLLM:
    """Turn-check LLM client backed by the configured ``recognition`` and ``decision`` slots."""

    def __init__(self) -> None:
        self._clients: dict[int, tuple[tuple[Any, ...], Any]] = {}
        self._in_flight: dict[int, int] = {}
        self._retired: dict[int, Any] = {}

    @staticmethod
    async def _close_client_best_effort(client: Any, *, reason: str) -> None:
        closer = getattr(client, "aclose", None)
        if closer is None:
            return
        try:
            await closer()
        except Exception:  # noqa: BLE001 - closing is best effort
            logger.debug("closing a %s turn-check LLM client failed", reason, exc_info=True)

    async def decide(
        self,
        tier: str,
        site: str,
        *,
        state: str,
        questions: dict[str, Any],
        rehost: bool = True,
    ) -> dict[str, Any] | None:
        """Ask the turn-check decision question on the route allowed by the user's vendor."""
        del tier
        from config.nekopower_settings import DECISION_QUESTION_TIMEOUT_SECONDS
        from utils.config_manager import get_config_manager
        from utils.decision_client import ask_site_questions, site_question_would_send

        manager = get_config_manager(migrate=False)
        chat_config = await asyncio.to_thread(manager.get_model_api_config, "recognition")
        decision_config = await asyncio.to_thread(manager.get_model_api_config, "decision")
        if not site_question_would_send(site, decision_config=decision_config, chat_config=chat_config, rehost=rehost):
            return None
        answers = await ask_site_questions(
            site,
            state=state,
            questions=questions,
            chat_config=chat_config,
            decision_config=decision_config,
            config_manager=manager,
            rehost=rehost,
            timeout=DECISION_QUESTION_TIMEOUT_SECONDS,
            call_type="agent",
        )
        return answers if answers is not None else {}

    async def _acquire_client(self, budget: int, *, track_in_flight: bool) -> Any:
        from utils.config_manager import get_config_manager
        from utils.http.pool_utils import DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS
        from utils.llm_client import create_chat_llm_async

        config = await asyncio.to_thread(get_config_manager(migrate=False).get_model_api_config, "recognition")
        if (
            not isinstance(config, dict)
            or not config.get("model")
            or (not config.get("api_key") and config.get("provider_type") != "chatgpt")
        ):
            raise _TurnCheckUnconfiguredError("recognition model slot is not configured")
        key = ("recognition", config.get("api_key"), config.get("base_url"), config.get("model"), config.get("provider_type"), config.get("api_protocol"), budget)
        cached = self._clients.get(budget)
        if cached is not None and cached[0] == key:
            chosen = cached[1]
            if track_in_flight:
                cid = id(chosen)
                self._in_flight[cid] = self._in_flight.get(cid, 0) + 1
            return chosen
        client = await create_chat_llm_async(
            model=config["model"],
            base_url=config.get("base_url"),
            api_key=config.get("api_key"),
            max_completion_tokens=budget,
            max_retries=0,
            timeout=120.0,
            keepalive_expiry=DEFAULT_HTTP_KEEPALIVE_EXPIRY_SECONDS,
            provider_type=config.get("provider_type"),
            api_protocol=config.get("api_protocol"),
        )
        previous = self._clients.get(budget)
        if previous is not None and previous[0] == key:
            # Another coroutine won the cold-start race with the identical config key:
            # keep the winner active, register in-flight synchronously, and close the duplicate.
            winner = previous[1]
            if track_in_flight:
                cid = id(winner)
                self._in_flight[cid] = self._in_flight.get(cid, 0) + 1
            try:
                await self._close_client_best_effort(client, reason="duplicate")
            except BaseException:
                if track_in_flight:
                    await self._release_client(winner)
                raise
            return winner

        self._clients[budget] = (key, client)
        if track_in_flight:
            cid = id(client)
            self._in_flight[cid] = self._in_flight.get(cid, 0) + 1

        if previous is not None and previous[1] is not client:
            old_client = previous[1]
            old_id = id(old_client)
            if self._in_flight.get(old_id, 0) > 0:
                self._retired[old_id] = old_client
            else:
                try:
                    await self._close_client_best_effort(old_client, reason="superseded")
                except BaseException:
                    if track_in_flight:
                        await self._release_client(client)
                    raise
        return client

    async def _release_client(self, client: Any) -> None:
        cid = id(client)
        remaining = self._in_flight.get(cid, 0) - 1
        if remaining > 0:
            self._in_flight[cid] = remaining
            return
        self._in_flight.pop(cid, None)
        retired = self._retired.pop(cid, None)
        if retired is not None:
            await self._close_client_best_effort(retired, reason="retired")

    async def _client(self, budget: int) -> Any:
        return await self._acquire_client(budget, track_in_flight=False)

    async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
        """Run one bounded turn-check completion on the configured ``recognition`` tier."""
        del tier
        from config.nekopower_settings import TURN_CHECK_OUTPUT_MAX_TOKENS
        from utils.token_tracker import set_call_type

        set_call_type("agent")
        client = await self._acquire_client(TURN_CHECK_OUTPUT_MAX_TOKENS, track_in_flight=True)
        try:
            response = await client.ainvoke(messages)
            return str(getattr(response, "content", "") or "")
        finally:
            await self._release_client(client)

    async def aclose(self) -> None:
        """Close all cached and retired turn-check HTTP/LLM clients."""
        entries, self._clients = list(self._clients.values()), {}
        retired_clients, self._retired = list(self._retired.values()), {}
        self._in_flight.clear()
        seen: set[int] = set()
        for client in [c for _key, c in entries] + retired_clients:
            cid = id(client)
            if cid in seen:
                continue
            seen.add(cid)
            await self._close_client_best_effort(client, reason="cached")


_default_turn_check_llm: ConfiguredTurnCheckLLM | None = None


def get_turn_check_llm() -> ConfiguredTurnCheckLLM:
    """Return the process-wide shared ``ConfiguredTurnCheckLLM`` instance."""
    global _default_turn_check_llm
    if _default_turn_check_llm is None:
        _default_turn_check_llm = ConfiguredTurnCheckLLM()
    return _default_turn_check_llm


async def aclose_turn_check_llm() -> None:
    """Close and reset the process-wide shared ``ConfiguredTurnCheckLLM`` instance."""
    global _default_turn_check_llm
    instance, _default_turn_check_llm = _default_turn_check_llm, None
    if instance is not None:
        await instance.aclose()
