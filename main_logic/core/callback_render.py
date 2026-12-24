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
"""Pure rendering helpers for agent-task callbacks and voice-swap injections.

Split out of the former single-file ``main_logic/core.py`` as a pure move (no
behavior change): these helpers render agent_task_callback payloads and
voice-mode ``pending_extra_replies`` into LLM prompt strings. The package
``__init__`` re-exports every name defined here, so existing
``main_logic.core.<name>`` imports keep working (plugins import
``apply_role_placeholders`` through that path).
"""
import inspect
import re
from functools import cache

from config.prompts.prompts_sys import (
    _loc,
    PLUGIN_CALLBACK_GUIDANCE,
    PLUGIN_CALLBACK_GUIDANCE_SPEECH_ONLY,
    SYSTEM_NOTIFICATION_TASK_ACTIVE,
    SYSTEM_NOTIFICATION_TASK_PASSIVE,
    SYSTEM_NOTIFICATION_EVENT_ACTIVE,
    SYSTEM_NOTIFICATION_EVENT_PASSIVE,
    SYSTEM_NOTIFICATION_PLUGIN_NO_TOOLS_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_OWN_TOOLS_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_PUSH_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_ACTIVE,
    SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL,
    SOURCE_DESCRIPTORS,
    TASK_STATUS_PHRASES,
    TASK_ACTION_PHRASES,
    CONTEXT_SUMMARY_TASK_HEADER, CONTEXT_SUMMARY_TASK_FOOTER,
    CONTEXT_SUMMARY_EVENT_HEADER, CONTEXT_SUMMARY_EVENT_FOOTER,
    RESULT_PARSER_PHRASES,
    normalize_sys_prompt_locale,
)

from . import push_scope
from ._shared import logger


# Visual markers for internal item rendering. State information is already expressed by the outer SYSTEM_NOTIFICATION_TASK_ACTIVE;
# emoji only aid quick visual recognition.
_STATUS_EMOJI = {
    "completed": "✅",
    "partial": "⚠️",
    "blocked": "⚠️",
    "failed": "❌",
    "cancelled": "🚫",
}

# Fallback wait window before a voice-injected task_outcome card degrades from
# pending turn-attach to standalone when no AI text/transcript frame arrives.
_VOICE_OUTCOME_ATTACH_WAIT_S = 5.0

def _format_callback_source(cb: dict, lang: str) -> str:
    """Render an agent_task_callback's source as user-facing text in ``lang``.

    Reads ``cb["source_kind"]`` (one of SOURCE_DESCRIPTORS keys) and
    ``cb["source_name"]`` (free-form string used as ``{name}`` slot). Falls
    back to the ``unknown`` descriptor for missing/unrecognized kinds.
    """
    kind = (cb.get("source_kind") or "unknown").strip()
    descriptor = SOURCE_DESCRIPTORS.get(kind) or SOURCE_DESCRIPTORS["unknown"]
    name = (cb.get("source_name") or "").strip()
    return _loc(descriptor, lang).format(name=name)


def apply_role_placeholders(
    text: str,
    *,
    character_name: str = "",
    master_name: str = "",
) -> str:
    """Substitute ``{MASTER_NAME}`` / ``{LANLAN_NAME}`` placeholders in
    plugin-supplied text at the LLM-injection boundary.

    Plugin authors don't know which ``LLMSessionManager`` (and therefore which
    ``master_name`` / ``character_name`` pair) the text will route to — that's a
    host-side visibility decision. So the canonical contract is:

        plugin writes ``"Report to {MASTER_NAME}…"`` →
        host expands at the injection site, per session.

    ``{LANLAN_NAME}`` is a legacy name for the character name. Plugins and
    users' saved character cards already contain it, so it stays.

    Uses ``str.replace`` rather than ``str.format`` so that other braces in
    the text (JSON fragments, code snippets, user content containing stray
    ``{``) don't raise ``KeyError``. Empty names short-circuit — the
    placeholder is left in place rather than replaced with ``""``, on the
    theory that the literal token is less misleading than an empty hole.

    This is the SINGLE source of truth for the placeholder contract. New
    plugin-text injection sites should funnel through this helper.
    """
    if not text:
        return text
    if isinstance(master_name, str) and master_name:
        text = text.replace("{MASTER_NAME}", master_name)
    if isinstance(character_name, str) and character_name:
        text = text.replace("{LANLAN_NAME}", character_name)
    return text


_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_WIN_DEEP_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/\\])[A-Za-z]:\\(?:[^\\\s\"'`,;()<>]+\\){2,}([^\\\s\"'`,;()<>]+)")
_POSIX_DEEP_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:/~.-])(?:~|\.\.?)?/(?:[^/\s\"'`,;()<>]+/){2,}([^/\s\"'`,;()<>]+)")
_LONG_URL_RE = re.compile(r"https?://([A-Za-z0-9.-]+(?::\d+)?)/[^\s)\"'>]+")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_SPOKEN_FENCE_MAX_LINES = 4
_SPOKEN_FENCE_MAX_CHARS = 240
_TECH_LOG_CUE_RE = re.compile(
    r"(?im)"
    r"(?:Traceback \(most recent call last\):|"
    r"File \"[^\"]+\",\s*line \d+|"
    r"^\s+at\s+\S+\s*\([^)]+:\d+:\d+\)|"
    r"\b(?:full\s+log|stack\s*trace|traceback|stderr|stdout)\s*:)"
)
_LOG_LINE_RE = re.compile(
    r"^(?:\[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}|\[?(?:DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL)\b)"
)


def _unwrap_fenced_blocks_for_spoken(text: str) -> str:
    """Unwrap CommonMark fenced blocks for spoken prompts, preserving concise content.

    Because this output is fed to the voice LLM (which summarizes it naturally)
    rather than directly to raw TTS, short fenced results such as a brief
    lead-in followed by a fenced summary block must keep their inner content
    with fence markers removed. Long code/log dumps are trimmed to a short
    preview, and raw tracebacks/log dumps are omitted when prose already
    surrounds them.
    """
    lines = text.splitlines()
    segments: list[tuple[bool, list[str]]] = []
    prose_buf: list[str] = []
    block_buf: list[str] = []
    fence_char = ""
    fence_len = 0

    for line in lines:
        if not fence_char:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                marker, info = m.group(1), m.group(2)
                if marker[0] == "`" and "`" in info:
                    prose_buf.append(line)
                    continue
                if prose_buf:
                    segments.append((False, prose_buf))
                    prose_buf = []
                fence_char = marker[0]
                fence_len = len(marker)
                block_buf = []
                continue
            prose_buf.append(line)
        else:
            stripped = line.lstrip(" \t")
            indent = len(line) - len(stripped)
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char)
                if not rest.strip(" \t"):
                    segments.append((True, block_buf))
                    block_buf = []
                    fence_char = ""
                    fence_len = 0
                    continue
            block_buf.append(line)

    if fence_char:
        segments.append((True, block_buf))
    if prose_buf:
        segments.append((False, prose_buf))

    has_prose = any(not is_block and any(ln.strip() for ln in seg) for is_block, seg in segments)
    out_lines: list[str] = []
    for is_block, seg in segments:
        if not is_block:
            out_lines.extend(seg)
            continue
        raw_block = "\n".join(seg)
        # Drop any nested fence delimiter lines when unwrapping an outer fence (e.g. ```` wrapping ```).
        content_lines = [ln.strip() for ln in seg if ln.strip() and not _FENCE_OPEN_RE.match(ln)]
        if not content_lines:
            continue
        is_log_or_trace = bool(_TECH_LOG_CUE_RE.search(raw_block)) or (
            sum(1 for ln in content_lines if _LOG_LINE_RE.match(ln)) >= 2
        )
        if has_prose and is_log_or_trace:
            continue
        joined = "\n".join(content_lines)
        if len(content_lines) <= _SPOKEN_FENCE_MAX_LINES and len(joined) <= _SPOKEN_FENCE_MAX_CHARS:
            out_lines.extend(content_lines)
        else:
            preview: list[str] = []
            used = 0
            for ln in content_lines[: max(1, _SPOKEN_FENCE_MAX_LINES - 1)]:
                if used + len(ln) > _SPOKEN_FENCE_MAX_CHARS:
                    remaining = _SPOKEN_FENCE_MAX_CHARS - used
                    if remaining > 16:
                        preview.append(ln[:remaining].rstrip())
                    break
                preview.append(ln)
                used += len(ln) + 1
            if preview:
                preview[-1] = preview[-1] + " ..."
                out_lines.extend(preview)
    return "\n".join(out_lines).strip()


def _is_technical_log_detail(raw_detail: str, simplified_detail: str) -> bool:
    """Return True when ``raw_detail`` is unmistakably a raw technical log or traceback."""
    if not raw_detail:
        return False
    if _TECH_LOG_CUE_RE.search(raw_detail):
        return True
    log_lines = sum(1 for ln in simplified_detail.splitlines() if _LOG_LINE_RE.match(ln.strip()))
    if log_lines >= 2:
        return True
    return False


def simplify_for_spoken_delivery(text: str) -> str:
    """Reduce raw technical artifacts in task results for natural voice/TTS delivery.

    Leaves ordinary conversational prose untouched while unwrapping fenced code
    blocks (preserving concise substantive content, trimming long code/logs,
    and omitting tracebacks when prose exists), shortening deep local
    filesystem paths to their filename, shortening long URLs to their host, and
    removing inline markdown formatting markers.
    """
    if not text:
        return text
    cleaned = text
    if "```" in cleaned or "~~~" in cleaned:
        unwrapped = _unwrap_fenced_blocks_for_spoken(cleaned)
        if unwrapped:
            cleaned = unwrapped
    cleaned = _WIN_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _POSIX_DEEP_PATH_RE.sub(r"\1", cleaned)
    cleaned = _LONG_URL_RE.sub(lambda m: m.group(1) if len(m.group(0)) > 48 else m.group(0), cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned or text.strip()


def _render_callback_inner_item(
    cb: dict,
    lang: str,
    *,
    character_name: str = "",
    master_name: str = "",
    spoken: bool = False,
) -> str:
    """Render one callback as a single inline string for the LLM prompt.

    Returns ``""`` when there is genuinely nothing to convey (both summary
    and detail empty); the caller can then drop the line and rely on the
    outer header alone to express that something happened.

    Plugin-supplied ``summary``/``detail`` may contain ``{MASTER_NAME}`` /
    ``{LANLAN_NAME}`` placeholders; see :func:`apply_role_placeholders`.

    When ``cb`` carries ``spoken_brief`` or originates from a ``task_agent``,
    only a single bounded brief (up to ``TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS``)
    plus optional ``output_hint`` is injected so long reports never duplicate
    ``summary`` and ``detail`` into the prompt. When ``spoken=True``, technical
    cleanup applies uniformly across both ``task_result`` and ``event`` origins.
    """
    raw_spoken_brief = apply_role_placeholders(
        (cb.get("spoken_brief") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    raw_summary = apply_role_placeholders(
        (cb.get("summary") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    raw_detail = apply_role_placeholders(
        (cb.get("detail") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    single_brief_mode = bool(raw_spoken_brief) or (
        cb.get("channel") == "task_agent" or cb.get("source_kind") == "task_agent"
    )
    if single_brief_mode:
        from config.nekopower_settings import TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        text = raw_spoken_brief or raw_summary or raw_detail
        if text and spoken:
            text = simplify_for_spoken_delivery(text)
        if text:
            text = truncate_to_tokens(text, TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS).strip()
        if not text:
            return ""
        status = cb.get("status") or "completed"
        emoji = _STATUS_EMOJI.get(status, "•")
        line = f"{emoji} {text}"
        output_hint = (cb.get("output_hint") or "").strip()
        if output_hint:
            line += f"\n{output_hint}"
        return line

    summary = raw_summary
    detail = raw_detail
    if spoken:
        if summary:
            summary = simplify_for_spoken_delivery(summary)
        if detail:
            detail = simplify_for_spoken_delivery(detail)
    text = summary or detail
    if not text:
        return ""
    status = cb.get("status") or "completed"
    emoji = _STATUS_EMOJI.get(status, "•")
    line = f"{emoji} {text}"
    include_detail = (
        bool(summary)
        and bool(detail)
        and detail != summary
        and (
            (len(detail) > len(summary) or len(raw_detail) > len(raw_summary))
            if spoken
            else len(detail) > len(summary)
        )
    )
    if include_detail and spoken:
        if detail in summary or _is_technical_log_detail(raw_detail, detail):
            include_detail = False
    if include_detail:
        label = _loc(RESULT_PARSER_PHRASES["detail_result"], lang)
        line += f"\n{label}{detail}"
    output_hint = (cb.get("output_hint") or "").strip()
    if output_hint:
        line += f"\n{output_hint}"
    return line


@cache
def _plugin_callback_guidance_token_budget() -> int:
    # The shared tokenizer caches its encoder or fallback for this process.
    from utils.tokenize import count_tokens

    lines = list(PLUGIN_CALLBACK_GUIDANCE.values()) + list(PLUGIN_CALLBACK_GUIDANCE_SPEECH_ONLY.values())
    return max(count_tokens(line + "\n\n") for line in lines)


def _plugin_callback_guidance(callbacks: list, lang: str, *, speech_only: bool = False) -> str:
    if any(cb.get("source_kind") == "plugin" for cb in callbacks):
        table = PLUGIN_CALLBACK_GUIDANCE_SPEECH_ONLY if speech_only else PLUGIN_CALLBACK_GUIDANCE
        return _loc(table, lang) + "\n\n"
    return ""


# How a push turn is told about its tools (``push_scope.push_scope``).
_PUSH_HEADERS = {
    push_scope.OPEN: SYSTEM_NOTIFICATION_PLUGIN_PUSH_ACTIVE,
    push_scope.OWN_TOOLS: SYSTEM_NOTIFICATION_PLUGIN_OWN_TOOLS_ACTIVE,
    push_scope.NO_TOOLS: SYSTEM_NOTIFICATION_PLUGIN_NO_TOOLS_ACTIVE,
    push_scope.SPEECH_ONLY: SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_ACTIVE,
}


def _build_callback_instruction(
    callbacks,
    *,
    lang: str,
    character_name: str,
    master_name: str,
    passive: bool = False,
    spoken: bool = False,
    include_plugin_guidance: bool = True,
    tool_scope: str | None = None,
    truncate: bool = True,
) -> str:
    """Render a list of agent_task_callbacks into the LLM injection string.

    Specialized prompts that already define how the character handles plugin
    messages can omit the generic guidance to retain their data budget.

    ``truncate=False`` returns the text without the total token cap, for
    ``split_callbacks_by_instruction_budget`` to see what the cap would cut.

    Each callback carries an ``origin`` tag stamped by the host at the
    EventBus → callback boundary:
      - ``"task_result"`` — real task completion (agent_server._emit_task_result),
        e.g. Computer Use / Browser Use / plugin entry / MCP tool result.
      - ``"event"`` — plugin push_message stream (proactive_bridge), or a
        successful user-plugin entry result explicitly downgraded via the
        host-validated ``result_kind="event"`` contract.

    Plugin authors cannot set ``origin`` directly. The host derives it from
    event_type and, only for successful user-plugin results, the validated
    result-kind contract.

    Two axes (origin × passive) pick one of four outer templates:

    +--------------+----------------------+-----------------------------+
    | origin       | active (proactive)   | passive                     |
    +==============+======================+=============================+
    | task_result  | TASK_ACTIVE          | TASK_PASSIVE                |
    |              | ("done, report it")  | ("task result")             |
    +--------------+----------------------+-----------------------------+
    | event        | EVENT_ACTIVE         | EVENT_PASSIVE               |
    |              | ("new msg, respond") | ("message")                 |
    +--------------+----------------------+-----------------------------+

    ``tool_scope`` is the ``PushScope.kind`` of a turn that answers nothing but
    these callbacks, None for any other. An active event a plugin pushed on its
    own (``plugin_push``) then gets the header of that scope, and a speech-only
    turn a closing line too. They steer tool use, so a
    batch that rides along with the user's message must not set it: the limit
    would hold back what the user asked for. Neither does a voice inject, which
    stays in the provider's conversation and would limit later turns too.

    Unknown origin defaults to ``"event"`` + warning. Rationale: rather
    have the AI naturally react than fabricate "I completed a task".

    Callbacks are grouped by (passive, origin, status, source) so each
    group can pick the right outer template and (for task_result+active)
    slot in the right status/action phrases. Event templates ignore
    status/action — the concept doesn't apply to passive event streams.
    ``lang`` is normalized to a prompt-dict key *here* rather than at the call
    sites. Every template this renders (SYSTEM_NOTIFICATION_*, SOURCE_DESCRIPTORS,
    TASK_STATUS_PHRASES, ...) carries a ``zh-TW`` row, and ``_loc`` degrades a
    stray tag (``zh_TW`` / ``zh-Hant`` / ``zh-CN``) *silently* to the Simplified
    row — a wrong-script notification, not an error, so nothing downstream would
    ever notice. Four call sites feed this function; normalizing once here is the
    only shape a fifth one cannot get wrong (issue #2500).
    """
    if not callbacks:
        return ""
    from collections import OrderedDict

    lang = normalize_sys_prompt_locale(lang)

    speech_only = tool_scope == push_scope.SPEECH_ONLY and not passive

    grouped: "OrderedDict[tuple, list]" = OrderedDict()
    for cb in callbacks:
        # passive=True call = drain path; treat all as passive regardless
        # of per-callback delivery_mode.
        cb_passive = passive or (cb.get("delivery_mode") == "passive")
        origin = cb.get("origin")
        if origin not in ("task_result", "event"):
            if origin:
                logger.warning(
                    "[callback_instruction] unknown origin=%r, falling back to 'event'; "
                    "source=%s/%s",
                    origin, cb.get("source_kind"), cb.get("source_name"),
                )
            origin = "event"
        key = (
            cb_passive,
            origin,
            cb.get("status") or "completed",
            cb.get("source_kind") or "unknown",
            (cb.get("source_name") or ""),
            tool_scope is not None and cb.get("plugin_push") is True,
        )
        grouped.setdefault(key, []).append(cb)

    parts: list[str] = []
    for (cb_passive, origin, status, _src_kind, _src_name, plugin_push), cbs in grouped.items():
        source_text = _format_callback_source(cbs[0], lang)
        if origin == "task_result":
            if cb_passive:
                header = _loc(SYSTEM_NOTIFICATION_TASK_PASSIVE, lang).format(source=source_text)
            else:
                status_phrase = _loc(
                    TASK_STATUS_PHRASES.get(status) or TASK_STATUS_PHRASES["completed"],
                    lang,
                )
                action_phrase = _loc(
                    TASK_ACTION_PHRASES.get(status) or TASK_ACTION_PHRASES["completed"],
                    lang,
                )
                header = _loc(SYSTEM_NOTIFICATION_TASK_ACTIVE, lang).format(
                    source=source_text,
                    status_phrase=status_phrase,
                    action_phrase=action_phrase,
                    name=character_name,
                    master=master_name,
                )
        else:  # origin == "event"
            if cb_passive:
                header = _loc(SYSTEM_NOTIFICATION_EVENT_PASSIVE, lang).format(source=source_text)
            else:
                template = SYSTEM_NOTIFICATION_EVENT_ACTIVE
                if plugin_push:
                    template = _PUSH_HEADERS[tool_scope]
                header = _loc(template, lang).format(
                    source=source_text,
                    name=character_name,
                    master=master_name,
                )
        items = [
            _render_callback_inner_item(
                cb, lang, character_name=character_name, master_name=master_name, spoken=spoken,
            )
            for cb in cbs
        ]
        items = [s for s in items if s]
        if items:
            parts.append(header + "\n".join(items))
        else:
            # No item text — outer header alone (e.g. "task X failed") still
            # tells the AI that something happened. Strip trailing newline so
            # the joined output is clean.
            parts.append(header.rstrip())
    rendered = "\n\n".join(parts)
    # On a speech-only turn use the speech-only guidance (own voice; backstage
    # notes stay background-only) — the generic guidance's "合适的台词可以照说"
    # would pull her back to repeating the push as it is.
    if include_plugin_guidance:
        rendered = _plugin_callback_guidance(callbacks, lang, speech_only=speech_only) + rendered
    # Last line of the request, so a long message cannot truncate it away.
    tail = "\n" + _loc(SYSTEM_NOTIFICATION_PLUGIN_SPEECH_ONLY_TAIL, lang) if speech_only else ""
    if not truncate:
        return rendered + tail
    # Total input budget: many callbacks accumulating must not blow up the turn.
    # A caller that acknowledges what it rendered selects within it beforehand.
    from utils.tokenize import count_tokens, truncate_to_tokens
    from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS
    budget = max(0, AGENT_CALLBACK_TOTAL_MAX_TOKENS - count_tokens(tail))
    return truncate_to_tokens(rendered, budget) + tail


def split_callbacks_by_instruction_budget(callbacks: list, render) -> tuple[list, list]:
    """Split a FIFO batch into (what one instruction holds whole, the rest).

    ``render(batch, truncate=...)`` is the caller's own rendering, so headers,
    guidance and the closing line count as they really come out, and a body that
    is both summary and detail counts once. Adding up estimates per callback
    would send fewer at a time, and each extra turn is another model call.

    The first callback is always taken: alone over the budget it goes out cut,
    as waiting would never make it fit.
    """
    def fits(size: int) -> bool:
        batch = callbacks[:size]
        return render(batch, truncate=True) == render(batch, truncate=False)

    if len(callbacks) < 2 or fits(len(callbacks)):
        return callbacks, []
    low, high = 1, len(callbacks)
    while high - low > 1:
        middle = (low + high) // 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return callbacks[:low], callbacks[low:]


_SPLIT_TAIL_KEY = "_split_batch_tail"


def mark_split_tail(callbacks: list) -> None:
    """Note on each cue that the turn its batch went out in had no room for it.

    Kept on the cue because it outlives any one attempt: however often it fails,
    it stays ahead of what arrived later, and no session is opened just for it.
    """
    for cb in callbacks:
        cb[_SPLIT_TAIL_KEY] = True


def has_split_tail(callbacks: list) -> bool:
    return any(cb.get(_SPLIT_TAIL_KEY) for cb in callbacks)


def _format_voice_swap_item(
    entry: dict,
    lang: str,
    *,
    character_name: str = "",
    master_name: str = "",
    spoken: bool = True,
) -> str:
    """Render a single voice-mode pending_extra_replies entry to a bulleted
    line for the hot-swap injection.

    Priority: ``summary`` → ``detail`` → synthesized "{status_phrase} from
    {source}[: error_message]" placeholder. The placeholder path matters for
    failure callbacks whose body is empty — without it, header information
    like "execution failed / from plugin X / Connection refused" would be
    silently dropped (the voice-mode equivalent of the header-only branch in
    ``_build_callback_instruction``).

    Plugin-supplied ``summary``/``detail`` may contain ``{MASTER_NAME}`` /
    ``{LANLAN_NAME}`` placeholders; see :func:`apply_role_placeholders`. The
    synthesized placeholder fallback uses host-side localized phrases so it
    needs no role substitution.

    Returns ``""`` when the entry is genuinely empty (no body, no error, and
    a benign ``completed`` status) — caller filters those out.
    """
    spoken_brief = apply_role_placeholders(
        (entry.get("spoken_brief") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    summary = apply_role_placeholders(
        (entry.get("summary") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    detail = apply_role_placeholders(
        (entry.get("detail") or "").strip(),
        character_name=character_name, master_name=master_name,
    )
    single_brief_mode = bool(spoken_brief) or (
        entry.get("channel") == "task_agent" or entry.get("source_kind") == "task_agent"
    )
    text = spoken_brief or summary or detail
    if text:
        if spoken:
            text = simplify_for_spoken_delivery(text)
        if single_brief_mode:
            from config.nekopower_settings import TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
            from utils.tokenize import truncate_to_tokens

            text = truncate_to_tokens(text, TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS).strip()
    status = entry.get("status") or "completed"
    emoji = _STATUS_EMOJI.get(status, "•")

    if text:
        output_hint = (entry.get("output_hint") or "").strip()
        if output_hint:
            return f"- {emoji} {text} ({output_hint})"
        return f"- {emoji} {text}"

    # No body text — synthesize from header info so the failure status
    # doesn't disappear silently.
    error_message = (entry.get("error_message") or "").strip()
    source_name = (entry.get("source_name") or "").strip()
    if not error_message and not source_name and status == "completed":
        # Truly nothing to convey; drop. (enqueue_agent_callback already
        # filters these out, but be defensive against legacy entries.)
        return ""

    source_text = _format_callback_source(entry, lang)
    status_phrase = _loc(
        TASK_STATUS_PHRASES.get(status) or TASK_STATUS_PHRASES["completed"],
        lang,
    )
    line = f"- {emoji} {source_text} {status_phrase}"
    if error_message:
        line += f"：{error_message}"
    return line


def _render_pending_extra_replies_by_origin(
    entries,
    *,
    lang: str,
    character_name: str,
    master_name: str,
    spoken: bool = True,
) -> str:
    """Render voice-mode ``pending_extra_replies`` into the hot-swap injection
    string, grouped by ``origin``.

    Each entry should be a structured dict with at least ``origin``;
    ``summary``/``detail``/``status``/``source_kind``/``source_name``/
    ``error_message`` are consumed by :func:`_format_voice_swap_item`. Legacy
    plain-string entries (pre-migration code paths) are tolerated and
    treated as ``origin="event"`` event-stream content — the safer default,
    since the "report the result of a previously executed task" framing on
    what may actually be a push event is the bug this refactor fixes.

    Returns a single string suitable for appending to ``final_prime_text``.
    Order: task block first (if any), then event block — matches the original
    single-block placement where everything followed the cache dump.
    """
    if not entries:
        return ""

    lang = normalize_sys_prompt_locale(lang)

    task_entries: list[dict] = []
    event_entries: list[dict] = []
    for entry in entries:
        if isinstance(entry, dict):
            normalized = dict(entry)
            origin = normalized.get("origin")
            if origin not in ("task_result", "event"):
                normalized["origin"] = "event"  # fail-safe
                origin = "event"
            if origin == "task_result":
                task_entries.append(normalized)
            else:
                event_entries.append(normalized)
        elif isinstance(entry, str):
            stripped = entry.strip()
            if stripped:
                event_entries.append({
                    "origin": "event",
                    "summary": stripped,
                    "detail": "",
                    "status": "completed",
                    "source_kind": "unknown",
                    "source_name": "",
                    "error_message": "",
                })

    blocks: list[str] = []
    if task_entries:
        items = [
            _format_voice_swap_item(
                e,
                lang,
                character_name=character_name,
                master_name=master_name,
                spoken=spoken,
            )
            for e in task_entries
        ]
        items = [s for s in items if s]
        if items:
            blocks.append(
                _loc(CONTEXT_SUMMARY_TASK_HEADER, lang).format(name=character_name, master=master_name)
                + "\n".join(items)
                + _loc(CONTEXT_SUMMARY_TASK_FOOTER, lang)
            )
    if event_entries:
        items = [
            _format_voice_swap_item(
                e,
                lang,
                character_name=character_name,
                master_name=master_name,
                spoken=spoken,
            )
            for e in event_entries
        ]
        items = [s for s in items if s]
        if items:
            blocks.append(
                _loc(CONTEXT_SUMMARY_EVENT_HEADER, lang).format(name=character_name, master=master_name)
                + "\n".join(items)
                + _loc(CONTEXT_SUMMARY_EVENT_FOOTER, lang)
            )
    rendered = "".join(blocks)
    if rendered:
        rendered = _plugin_callback_guidance(task_entries + event_entries, lang) + rendered
    # Total input budget for the voice hot-swap injection (mirror of the
    # text-mode cap in _build_callback_instruction). Backstop only — callers
    # should pre-select within budget via _select_callbacks_within_token_budget
    # so whole callbacks are never silently dropped after a successful ack.
    from utils.tokenize import truncate_to_tokens
    from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS
    return truncate_to_tokens(rendered, AGENT_CALLBACK_TOTAL_MAX_TOKENS)


def _select_callbacks_within_token_budget(
    callbacks,
    total_budget,
    *,
    character_name: str = "",
    master_name: str = "",
    plugin_guidance_split_at: int | None = None,
):
    """Greedily take the oldest prefix of ``callbacks`` whose cumulative
    summary/detail token count stays within ``total_budget``.

    Expands ``{LANLAN_NAME}`` / ``{MASTER_NAME}`` placeholders before counting
    so selection accounts for the same expanded text the renderer emits.
    A split charges for plugin guidance again if both rendered batches need it.
    Returns ``(selected, deferred)``. Always selects at least one item so the
    queue makes forward progress (each item is already per-item capped at
    enqueue). The point: a caller that acks + clears must ack/clear only the
    *selected* items and re-queue ``deferred`` for the next turn — otherwise
    callbacks beyond the cap would be acked as delivered but never reach the
    model (see PR review)."""
    from utils.tokenize import count_tokens

    def _expand(raw: str) -> str:
        if not raw or (not character_name and not master_name):
            return raw
        return apply_role_placeholders(
            raw,
            character_name=character_name,
            master_name=master_name,
        )

    # Per-item overhead for the emoji/bullet, the per-group outer header, and the
    # template wrapper that the renderer adds around the body. Over-counting is
    # the SAFE direction: we select fewer, so the rendered instruction stays
    # under budget and the builder's backstop truncation never cuts an already
    # selected (and acked) callback.
    _ITEM_OVERHEAD_TOKENS = 48
    selected: list = []
    used = 0
    has_plugin_guidance = False
    for i, cb in enumerate(callbacks):
        if i == plugin_guidance_split_at:
            has_plugin_guidance = False
        if isinstance(cb, dict):
            # Single-brief callbacks (explicit spoken_brief or task_agent) inject
            # one bounded brief rather than both summary and detail.
            if (
                (cb.get("spoken_brief") or "").strip()
                or cb.get("channel") == "task_agent"
                or cb.get("source_kind") == "task_agent"
            ):
                from config.nekopower_settings import TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS

                body_text = _expand(
                    cb.get("spoken_brief")
                    or cb.get("summary")
                    or cb.get("detail")
                    or ""
                )
                body_tokens = min(count_tokens(body_text), TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS)
            else:
                body_tokens = (
                    count_tokens(_expand(cb.get("summary") or ""))
                    + count_tokens(_expand(cb.get("detail") or ""))
                )
            t = (
                body_tokens
                + count_tokens(_expand(cb.get("error_message") or ""))
                + count_tokens(_expand(cb.get("source_name") or ""))
                + count_tokens(_expand(cb.get("output_hint") or ""))
                + _ITEM_OVERHEAD_TOKENS
            )
            if not has_plugin_guidance and cb.get("source_kind") == "plugin":
                t += _plugin_callback_guidance_token_budget()
                has_plugin_guidance = True
        else:
            t = count_tokens(_expand(str(cb))) + _ITEM_OVERHEAD_TOKENS
        if selected and used + t > total_budget:
            return selected, list(callbacks[i:])
        selected.append(cb)
        used += t
    return selected, []


def call_select_callbacks_within_token_budget(
    selector,
    callbacks,
    total_budget,
    *,
    character_name: str = "",
    master_name: str = "",
    plugin_guidance_split_at: int | None = None,
):
    """Forward budget parameters while supporting older two-argument test stubs."""
    kwargs = {"character_name": character_name, "master_name": master_name}
    if plugin_guidance_split_at is not None:
        kwargs["plugin_guidance_split_at"] = plugin_guidance_split_at
    if selector is _select_callbacks_within_token_budget:
        return selector(callbacks, total_budget, **kwargs)
    try:
        sig = inspect.signature(selector)
    except (TypeError, ValueError):
        return selector(callbacks, total_budget)
    params = sig.parameters
    has_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    kw_kinds = (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )
    if not has_var_kw:
        kwargs = {
            name: value for name, value in kwargs.items()
            if name in params and params[name].kind in kw_kinds
        }
    return selector(callbacks, total_budget, **kwargs)


def ws_supports_capability(ws, capability: str) -> bool:
    """Return True iff the connected WebSocket declared ``capability`` at handshake.

    Frontend clients opt in by appending ``?caps=task_outcome,spoken_delta`` to
    ``/ws/{lanlan_name}`` (comma-separated or repeated ``caps`` query params).
    Absent ``caps`` defaults to ``False`` so older frontends keep legacy wire
    frames without lost images or duplicate spoken-summary bubbles.
    """
    target = str(capability or "").strip().lower()
    if ws is None or not target:
        return False

    raw_values: list[str] = []
    qp = getattr(ws, "query_params", None)
    if qp is not None:
        getlist = getattr(qp, "getlist", None)
        if callable(getlist):
            raw_values.extend(str(v) for v in getlist("caps") if v)
        elif hasattr(qp, "get"):
            val = qp.get("caps")
            if isinstance(val, (list, tuple, set, frozenset)):
                raw_values.extend(str(v) for v in val if v)
            elif val:
                raw_values.append(str(val))

    if not raw_values:
        scope = getattr(ws, "scope", None)
        if isinstance(scope, dict):
            qs = scope.get("query_string")
            if isinstance(qs, (bytes, bytearray)) and qs:
                from urllib.parse import parse_qs

                parsed = parse_qs(qs.decode("latin-1", errors="ignore"))
                raw_values.extend(parsed.get("caps", ()))
            elif isinstance(qs, str) and qs:
                from urllib.parse import parse_qs

                parsed = parse_qs(qs)
                raw_values.extend(parsed.get("caps", ()))

    for raw in raw_values:
        for token in str(raw).split(","):
            if token.strip().lower() == target:
                return True

    explicit = getattr(ws, "client_capabilities", None)
    if isinstance(explicit, (set, frozenset, list, tuple)):
        return any(str(item).strip().lower() == target for item in explicit)

    return False
