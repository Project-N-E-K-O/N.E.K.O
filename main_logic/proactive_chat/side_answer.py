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

"""Main-process body-side silent side-answer for cross-session ``ask_session("main")``.

Design invariants (Messenger Phase 2/3 §4.2 C):
- Executes strictly in the main process without acquiring conversation turn locks.
- Zero TTS, zero chat-history writes, zero memory writes, zero proactive preemption.
- Hard-caps ``/new_dialog`` history tail (keeping persona prefix + opening summary memo
  + newest recent turns within ``SIDE_ANSWER_NEW_DIALOG_TOTAL_MAX_TOKENS <= 8000``) so
  a 60,000-token ``recent.json`` never explodes prompt cost.
- Merges deduplicated unflushed live turns from the main-process ``session_manager``.
- Runs one programmatic ``/query_memory`` recall capped at 800 tokens.
- Strips screen/vision/activity cues fail-closed whenever ``privacy_mode`` is enabled.
- Reuses ``_make_proactive_llm`` (free-tier compatible via the standard prompt
  watermark, no ``temperature``, explicit ``max_completion_tokens`` and ``timeout``).
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import quote

from config import MEMORY_SERVER_PORT
from config.proactive_settings import (
    SIDE_ANSWER_HISTORY_TAIL_MAX_TOKENS,
    SIDE_ANSWER_LIVE_TAIL_MAX_TOKENS,
    SIDE_ANSWER_MEMORY_RECALL_MAX_TOKENS,
    SIDE_ANSWER_NEW_DIALOG_TOTAL_MAX_TOKENS,
    SIDE_ANSWER_OPENING_MEMO_MAX_TOKENS,
    SIDE_ANSWER_OUTPUT_MAX_TOKENS,
    SIDE_ANSWER_QUESTION_MAX_TOKENS,
    SIDE_ANSWER_RECALL_BUDGET_MS,
    SIDE_ANSWER_TIMEOUT_SECONDS,
)
from config.prompts.prompts_memory import split_inner_thoughts_and_history
from config.prompts.prompts_messenger import SIDE_ANSWER_SYSTEM_PROMPT
from main_logic.proactive_chat.generation import ProactiveModelConfig, _make_proactive_llm
from utils.internal_http_client import get_internal_http_client
from utils.llm_client import HumanMessage, SystemMessage
from utils.logger_config import get_module_logger
from utils.prompt_fence import fence_safe
from utils.tokenize import count_tokens, truncate_to_tokens

logger = get_module_logger(__name__, "Main")

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_PRIVACY_LINE_MARKERS = (
    "[live_vision]",
    "live_vision",
    "[屏幕",
    "[螢幕",
    "[视觉",
    "[視覺",
    "[screen",
    "[window",
    "active_window",
    "window_title",
    "屏幕内容",
    "螢幕內容",
)
_TURN_LINE_RE = re.compile(r"^[^|\n]{1,40}\s\|\s")


def _is_privacy_sensitive_line(line: str) -> bool:
    lowered = line.strip().lower()
    if not lowered:
        return False
    return any(marker in lowered for marker in _PRIVACY_LINE_MARKERS)


def _strip_privacy_lines(text: str) -> str:
    if not text:
        return ""
    kept = [line for line in text.splitlines() if not _is_privacy_sensitive_line(line)]
    return "\n".join(kept)


def _split_opening_memo_and_tail(history_text: str) -> tuple[str, list[str]]:
    """Separate the compressed opening memo (if any) from recent speaker turn lines."""
    lines = [ln for ln in (history_text or "").splitlines() if ln.strip()]
    if not lines:
        return "", []
    # Check if the first block before speaker turn lines (or an explicit '---' memo line)
    # holds the compressed opening summary memo written by recent_history_manager.
    memo_lines: list[str] = []
    idx = 0
    first = lines[0].strip()
    if first.startswith(("system |", "System |", "此前", "之前", "Earlier:", "Right now:", "眼下：")) or not _TURN_LINE_RE.match(first):
        while idx < len(lines):
            cur = lines[idx]
            if idx > 0 and _TURN_LINE_RE.match(cur) and not cur.strip().startswith(("system |", "System |")):
                break
            memo_lines.append(cur)
            idx += 1
            if cur.strip() == "---" and idx < len(lines):
                # Include the continuation paragraph right after '---' until the first speaker turn.
                continue
    return "\n".join(memo_lines), lines[idx:]


def _take_tail_lines_within_budget(lines: list[str], max_tokens: int) -> str:
    """Keep the newest lines from ``lines`` fitting within ``max_tokens``."""
    if not lines or max_tokens <= 0:
        return ""
    selected: list[str] = []
    used = 0
    for line in reversed(lines):
        tok = count_tokens(line) + 1
        if selected and used + tok > max_tokens:
            break
        if not selected and tok > max_tokens:
            selected.append(truncate_to_tokens(line, max_tokens))
            break
        selected.append(line)
        used += tok
    selected.reverse()
    return "\n".join(selected)


def cap_new_dialog_for_side_answer(
    raw_dialog: str,
    *,
    privacy_mode: bool = False,
    total_max_tokens: int = SIDE_ANSWER_NEW_DIALOG_TOTAL_MAX_TOKENS,
    opening_memo_max_tokens: int = SIDE_ANSWER_OPENING_MEMO_MAX_TOKENS,
    history_tail_max_tokens: int = SIDE_ANSWER_HISTORY_TAIL_MAX_TOKENS,
) -> str:
    """Bound ``/new_dialog`` while preserving persona, opening memo, and freshest recent turns.

    Guarantees output stays <= ``total_max_tokens`` (default 7,500) even when
    ``recent.json`` has grown to 60,000+ tokens.
    """
    text = str(raw_dialog or "").strip()
    if not text:
        return ""
    if privacy_mode:
        text = _strip_privacy_lines(text)

    split = split_inner_thoughts_and_history(text)
    if split is None:
        # No recognized inner-thoughts split marker: keep head + tail bounded.
        head_budget = max(256, total_max_tokens - history_tail_max_tokens)
        lines = text.splitlines()
        head_lines: list[str] = []
        used = 0
        split_at = 0
        for i, line in enumerate(lines):
            tok = count_tokens(line) + 1
            if used + tok > head_budget:
                break
            head_lines.append(line)
            used += tok
            split_at = i + 1
        tail_budget = max(256, total_max_tokens - used - 16)
        tail_str = _take_tail_lines_within_budget(lines[split_at:], tail_budget)
        joined = "\n".join(part for part in ("\n".join(head_lines), tail_str) if part.strip())
        return truncate_to_tokens(joined, total_max_tokens)

    prefix_part, history_part = split
    opening_memo, turn_lines = _split_opening_memo_and_tail(history_part)
    bounded_memo = truncate_to_tokens(opening_memo, opening_memo_max_tokens) if opening_memo else ""
    bounded_tail = _take_tail_lines_within_budget(turn_lines, history_tail_max_tokens)

    history_tokens = count_tokens(bounded_memo) + count_tokens(bounded_tail) + 16
    prefix_budget = max(512, total_max_tokens - history_tokens)
    bounded_prefix = truncate_to_tokens(prefix_part.strip(), prefix_budget)

    sections = [part for part in (bounded_prefix, bounded_memo, bounded_tail) if part.strip()]
    combined = "\n\n".join(sections)
    if count_tokens(combined) > total_max_tokens:
        combined = truncate_to_tokens(combined, total_max_tokens)
    return combined


def _extract_message_role_and_text(msg: Any) -> tuple[str, str]:
    """Extract normalized ``(role, text)`` from a dict or LangChain-style message object."""
    if isinstance(msg, dict):
        role = str(msg.get("role") or msg.get("type") or "").strip().lower()
        content = msg.get("content")
        if content is None and isinstance(msg.get("data"), dict):
            content = msg["data"].get("content")
    else:
        role = str(getattr(msg, "type", "") or getattr(msg, "role", "")).strip().lower()
        content = getattr(msg, "content", "")

    if role in ("user", "human"):
        norm_role = "user"
    elif role in ("assistant", "ai", "model"):
        norm_role = "assistant"
    else:
        norm_role = role or "unknown"

    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict) and item.get("type") == "text":
                t = str(item.get("text") or "").strip()
                if t:
                    parts.append(t)
        text = "\n".join(parts)
    else:
        text = ""
    return norm_role, text


def collect_unflushed_live_tail(
    mgr: Any,
    *,
    existing_context: str = "",
    master_name: str = "",
    lanlan_name: str = "",
    privacy_mode: bool = False,
    max_tokens: int = SIDE_ANSWER_LIVE_TAIL_MAX_TOKENS,
) -> str:
    """Snapshot unflushed live tail messages from ``mgr`` without taking turn locks, deduped against ``existing_context``."""
    if mgr is None:
        return ""
    candidates: list[Any] = []
    session = getattr(mgr, "session", None)
    for source in (
        getattr(session, "_conversation_history", None) if session is not None else None,
        getattr(session, "chat_history", None) if session is not None else None,
        getattr(session, "messages", None) if session is not None else None,
        getattr(mgr, "pending_input_data", None),
        getattr(mgr, "_recent_live_turns", None),
    ):
        if isinstance(source, (list, tuple)):
            candidates.extend(source[-16:])
        elif hasattr(source, "__iter__") and not isinstance(source, (str, bytes, dict)):
            try:
                candidates.extend(list(source)[-16:])
            except Exception:  # noqa: BLE001 - defensive snapshot over concurrent deque
                continue

    if not candidates:
        return ""

    existing_norm = " ".join((existing_context or "").split())
    user_label = master_name.strip() or "User"
    ai_label = lanlan_name.strip() or "Assistant"

    lines: list[str] = []
    seen_snippets: set[str] = set()
    for item in candidates:
        role, text = _extract_message_role_and_text(item)
        if not text or role not in ("user", "assistant"):
            continue
        if privacy_mode and _is_privacy_sensitive_line(text):
            continue
        compact = " ".join(text.split())
        if not compact or compact in seen_snippets:
            continue
        # Deduplicate against turns already flushed to /new_dialog.
        if len(compact) >= 6 and compact in existing_norm:
            continue
        seen_snippets.add(compact)
        speaker = user_label if role == "user" else ai_label
        lines.append(f"{speaker} | {compact}")

    return _take_tail_lines_within_budget(lines, max_tokens)


def _format_recall_results(
    payload: Any,
    *,
    max_tokens: int = SIDE_ANSWER_MEMORY_RECALL_MAX_TOKENS,
    language: str | None = None,
) -> str:
    """Format memory recall JSON payload via the shared ``recall_render`` entry point."""
    from memory.recall_render import render_recall_block

    if not isinstance(payload, dict):
        return ""
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return ""
    normalized: list[dict[str, Any]] = []
    for item in results[:10]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text:
            continue
        entry = dict(item)
        entry["text"] = text
        normalized.append(entry)
    if not normalized:
        return ""
    lang = str(language or "zh").strip() or "zh"
    rendered = render_recall_block(normalized, lang=lang).text
    if not rendered:
        return ""
    return truncate_to_tokens(rendered, max_tokens)


def _strip_think_tags(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", str(text or ""))
    return cleaned.strip()


async def _privacy_mode_active() -> bool:
    from utils.preferences import ais_privacy_mode_enabled

    try:
        return bool(await ais_privacy_mode_enabled(fail_closed=True))
    except Exception:  # noqa: BLE001 - fail-closed on unreadable privacy setting
        return True


async def run_main_side_answer(
    *,
    lanlan_name: str,
    question: str,
    caller_label: str = "",
    language: str | None = None,
    session_manager: Any = None,
    config_manager: Any = None,
    memory_server_port: int | None = None,
) -> dict[str, Any]:
    """Answer one cross-session question silently using the main process's bounded context.

    Returns ``{"ok": bool, "answer": str, "reason": str, "context_tokens": int, "privacy_mode": bool}``.
    Never invokes TTS, never writes chat history, and never writes memory.
    """
    clean_name = str(lanlan_name or "").strip()
    clean_question = truncate_to_tokens(str(question or "").strip(), SIDE_ANSWER_QUESTION_MAX_TOKENS)
    if not clean_name or not clean_question:
        return {
            "ok": False,
            "answer": "",
            "reason": "invalid_request",
            "context_tokens": 0,
            "privacy_mode": True,
        }

    if config_manager is None:
        from utils.config_manager import get_config_manager

        config_manager = get_config_manager()

    privacy_active = await _privacy_mode_active()

    master_name = ""
    character_prompt = ""
    try:
        char_data = await config_manager.aget_character_data()
        master_name = str(char_data[0] or "").strip()
        lanlan_prompt_map = char_data[5] if len(char_data) > 5 and isinstance(char_data[5], dict) else {}
        character_prompt = str(lanlan_prompt_map.get(clean_name) or "").strip()
    except Exception as exc:  # noqa: BLE001 - continue with bounded fallback
        logger.debug("[SideAnswer] character data lookup failed for %s: %s", clean_name, type(exc).__name__)

    port = int(memory_server_port or MEMORY_SERVER_PORT)
    encoded_name = quote(clean_name, safe="")
    client = get_internal_http_client()

    async def _fetch_new_dialog() -> str:
        params: dict[str, str] = {}
        if language and str(language).strip():
            params["render_language"] = str(language).strip()
        try:
            resp = await client.get(
                f"http://127.0.0.1:{port}/new_dialog/{encoded_name}",
                params=params or None,
                timeout=3.0,
            )
            if resp.status_code == 200:
                return str(resp.text or "")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - degrade cleanly
            logger.debug("[SideAnswer] /new_dialog failed for %s: %s", clean_name, type(exc).__name__)
        return ""

    async def _fetch_recall() -> str:
        body: dict[str, Any] = {
            "query": clean_question,
            "budget_ms": int(SIDE_ANSWER_RECALL_BUDGET_MS),
        }
        if language and str(language).strip():
            body["language"] = str(language).strip()
        try:
            resp = await client.post(
                f"http://127.0.0.1:{port}/query_memory/{encoded_name}",
                json=body,
                timeout=max(2.5, (SIDE_ANSWER_RECALL_BUDGET_MS / 1000.0) + 1.5),
            )
            if resp.status_code == 200:
                return await asyncio.to_thread(
                    _format_recall_results,
                    resp.json(),
                    max_tokens=SIDE_ANSWER_MEMORY_RECALL_MAX_TOKENS,
                    language=language,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - degrade cleanly
            logger.debug("[SideAnswer] /query_memory failed for %s: %s", clean_name, type(exc).__name__)
        return ""

    raw_dialog, recall_block = await asyncio.gather(_fetch_new_dialog(), _fetch_recall())

    bounded_dialog = await asyncio.to_thread(
        cap_new_dialog_for_side_answer,
        raw_dialog,
        privacy_mode=privacy_active,
    )
    from collections.abc import Mapping

    mgr = session_manager.get(clean_name) if isinstance(session_manager, Mapping) else None
    live_tail = await asyncio.to_thread(
        collect_unflushed_live_tail,
        mgr,
        existing_context=bounded_dialog,
        master_name=master_name,
        lanlan_name=clean_name,
        privacy_mode=privacy_active,
        max_tokens=SIDE_ANSWER_LIVE_TAIL_MAX_TOKENS,
    )

    context_sections: list[str] = []
    if character_prompt and not bounded_dialog:
        context_sections.append(truncate_to_tokens(character_prompt, 1200))
    if bounded_dialog:
        context_sections.append(bounded_dialog)
    if live_tail:
        context_sections.append(f"[Live unflushed turns]\n{live_tail}")
    if recall_block and privacy_active:
        recall_block = _strip_privacy_lines(recall_block)
    if recall_block:
        context_sections.append(f"[Recalled memories]\n{recall_block}")
    assembled_context = "\n\n".join(context_sections)
    # Final hard input budget across all combined sections.
    max_total_context = (
        SIDE_ANSWER_NEW_DIALOG_TOTAL_MAX_TOKENS
        + SIDE_ANSWER_LIVE_TAIL_MAX_TOKENS
        + SIDE_ANSWER_MEMORY_RECALL_MAX_TOKENS
    )
    assembled_context = await asyncio.to_thread(truncate_to_tokens, assembled_context, max_total_context)

    system_prompt = SIDE_ANSWER_SYSTEM_PROMPT.format(context=assembled_context)
    safe_caller = fence_safe(" ".join(str(caller_label or "internal_session").split())[:80])
    safe_question = fence_safe(clean_question)
    human_prompt = f"Caller: {safe_caller}\nQuestion:\n{safe_question}"
    measured_input_tokens = await asyncio.to_thread(
        lambda: count_tokens(system_prompt) + count_tokens(human_prompt)
    )

    try:
        conv_cfg = await asyncio.to_thread(config_manager.get_model_api_config, "conversation")
    except Exception as exc:  # noqa: BLE001 - unconfigured model fails cleanly
        logger.warning("[SideAnswer] conversation model config unavailable: %s", type(exc).__name__)
        return {
            "ok": False,
            "answer": "",
            "reason": "model_not_configured",
            "context_tokens": measured_input_tokens,
            "privacy_mode": privacy_active,
        }
    if not isinstance(conv_cfg, dict) or not conv_cfg.get("model"):
        return {
            "ok": False,
            "answer": "",
            "reason": "model_not_configured",
            "context_tokens": measured_input_tokens,
            "privacy_mode": privacy_active,
        }

    model_config = ProactiveModelConfig(
        conversation_model=str(conv_cfg.get("model") or ""),
        conversation_base_url=conv_cfg.get("base_url"),
        conversation_api_key=str(conv_cfg.get("api_key") or ""),
        conversation_provider_type=conv_cfg.get("provider_type"),
        conversation_api_protocol=conv_cfg.get("api_protocol"),
    )

    from utils.token_tracker import llm_call_context

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=human_prompt),
    ]
    try:
        async with await _make_proactive_llm(
            model_config,
            max_completion_tokens=SIDE_ANSWER_OUTPUT_MAX_TOKENS,
            use_vision=False,
            disable_thinking=True,
        ) as llm:
            with llm_call_context("messenger_side_answer"):
                response = await asyncio.wait_for(
                    llm.ainvoke(messages),
                    timeout=float(SIDE_ANSWER_TIMEOUT_SECONDS),
                )
        raw_content = getattr(response, "content", "")
        if isinstance(raw_content, list):
            raw_text = "\n".join(
                str(part.get("text") or "")
                for part in raw_content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        else:
            raw_text = str(raw_content or "")
        answer = _strip_think_tags(raw_text)
        if not answer:
            return {
                "ok": False,
                "answer": "",
                "reason": "empty_answer",
                "context_tokens": measured_input_tokens,
                "privacy_mode": privacy_active,
            }
        return {
            "ok": True,
            "answer": answer,
            "reason": "",
            "context_tokens": measured_input_tokens,
            "privacy_mode": privacy_active,
        }
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        logger.warning("[SideAnswer] timed out for %s after %.1fs", clean_name, SIDE_ANSWER_TIMEOUT_SECONDS)
        return {
            "ok": False,
            "answer": "",
            "reason": "timeout",
            "context_tokens": measured_input_tokens,
            "privacy_mode": privacy_active,
        }
    except Exception as exc:  # noqa: BLE001 - never crash caller
        logger.warning("[SideAnswer] LLM call failed for %s: %s", clean_name, type(exc).__name__)
        return {
            "ok": False,
            "answer": "",
            "reason": "llm_error",
            "context_tokens": measured_input_tokens,
            "privacy_mode": privacy_active,
        }
