# -- coding: utf-8 --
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

"""Compatibility facade and offline-client mixin for native google-genai support.

Generic google-genai SDK loading, message/content conversion, thought-signature
translation, proxy URL normalization, and usage helpers live in
``utils.llm_client.genai_support``. This module re-exports them and forwards
mutable SDK state (``_genai``, ``_genai_types``, ``_GENAI_AVAILABLE``) to that
canonical owner while keeping ``_GenaiMixin`` co-located with
``OmniOfflineClient``.
"""

from dataclasses import replace

from utils.llm_client import genai_support as _genai_support_impl
from utils.llm_client.genai_support import (
    _EXTRA_CONTENT_VENDOR_KEY as _EXTRA_CONTENT_VENDOR_KEY,
    _GENAI_AVAILABLE as _GENAI_AVAILABLE,
    _GENAI_PROXY_PLACEHOLDER_KEY as _GENAI_PROXY_PLACEHOLDER_KEY,
    _GENAI_SDK_HOSTS as _GENAI_SDK_HOSTS,
    _GENAI_SDK_HOST_SUFFIX as _GENAI_SDK_HOST_SUFFIX,
    _GENAI_TRAILING_API_PATH as _GENAI_TRAILING_API_PATH,
    _GenaiToolsUnsupported as _GenaiToolsUnsupported,
    _THOUGHT_SIGNATURE_KEY as _THOUGHT_SIGNATURE_KEY,
    _build_genai_client as _build_genai_client,
    _ensure_genai as _ensure_genai,
    _extra_content_from_thought_signature as _extra_content_from_thought_signature,
    _extract_genai_thinking_config as _extract_genai_thinking_config,
    _extract_genai_usage_dict as _extract_genai_usage_dict,
    _genai as _genai,
    _genai_client_base_url as _genai_client_base_url,
    _genai_function_call_part as _genai_function_call_part,
    _genai_messages_to_contents as _genai_messages_to_contents,
    _genai_parts_from_content as _genai_parts_from_content,
    _genai_reason_str as _genai_reason_str,
    _genai_types as _genai_types,
    _resolve_genai_extra_body as _resolve_genai_extra_body,
    _should_use_genai_sdk as _should_use_genai_sdk,
    _thought_signature_from_extra_content as _thought_signature_from_extra_content,
)
from utils.llm_client.genai_support import _install_genai_state_proxy

__all__ = [
    "_EXTRA_CONTENT_VENDOR_KEY",
    "_GENAI_AVAILABLE",
    "_GENAI_PROXY_PLACEHOLDER_KEY",
    "_GENAI_SDK_HOSTS",
    "_GENAI_SDK_HOST_SUFFIX",
    "_GENAI_TRAILING_API_PATH",
    "_GenaiMixin",
    "_GenaiToolsUnsupported",
    "_THOUGHT_SIGNATURE_KEY",
    "_build_genai_client",
    "_ensure_genai",
    "_extra_content_from_thought_signature",
    "_extract_genai_thinking_config",
    "_extract_genai_usage_dict",
    "_genai",
    "_genai_client_base_url",
    "_genai_function_call_part",
    "_genai_messages_to_contents",
    "_genai_parts_from_content",
    "_genai_reason_str",
    "_genai_types",
    "_record_genai_usage",
    "_resolve_genai_extra_body",
    "_should_use_genai_sdk",
    "_thought_signature_from_extra_content",
]

from ._shared import (
    _answered_chunk,
    _generation_check,
    LLMStreamChunk,
    Optional,
    ToolCall,
    json,
    log_tool_leak_filtered,
    logger,
    strip_thinking_segments,
)
from ._lifecycle import _slop_reduced_for_genai
from ._turn_context import CardProjection

_GENAI_USAGE_SOURCE = "main_logic/omni_offline_client"


def _record_genai_usage(
    model: str,
    usage_meta,
    *,
    success: bool = True,
    source: str = _GENAI_USAGE_SOURCE,
) -> None:
    """Compatibility wrapper preserving legacy ``main_logic/omni_offline_client`` default source."""
    _genai_support_impl._record_genai_usage(
        model,
        usage_meta,
        success=success,
        source=source,
    )


class _GenaiMixin:
    def _ensure_genai_client(self) -> None:
        """Build the genai client if nothing holds one right now.

        Called at every point that dereferences it, not once up front: a tool
        that hands back a picture makes the host call
        ``prepare_for_tool_images``, whose ``switch_model`` drops the client
        because the vision slot may carry its own key and endpoint. Anything
        that cached the client above the tool loop would then be holding None.
        """
        if self._genai_client is not None:
            return
        self._genai_client = _build_genai_client(
            api_key=self.api_key,
            base_url=getattr(self, "base_url", None),
        )

    async def _astream_genai_with_tools(self, messages, **overrides):
        """google-genai streaming with tool support. Yields
        ``LLMStreamChunk``-shaped objects so the caller can be agnostic
        to which path delivered the stream.

        Tool calls (``part.function_call``) are aggregated within the
        current generation, then executed via ``on_tool_call``; the
        result is appended to ``messages`` (as a plain dict in the
        OpenAI-style "assistant w/ tool_calls" + "tool role" shape so
        the SAME history works for both genai and OpenAI-compat paths
        on subsequent turns) and ``generate_content_stream`` is
        re-invoked.

        Raises ``_GenaiToolsUnsupported`` if the SDK or this model
        cannot handle tools — caller falls back to OpenAI-compat."""
        tool_leak_filter = overrides.pop("_tool_leak_filter", None)
        tool_leak_provider = overrides.pop("_tool_leak_provider", None)
        tool_image_slots = overrides.pop("_tool_image_slots", None)
        tool_bus_frames = overrides.pop("_tool_bus_frames", None)
        tool_frames_turn_id = overrides.pop("_tool_frames_turn_id", None)
        call_gate = overrides.pop("_call_gate", None)
        # Local conversion or config validation may fall back to the original
        # instruction. Leave its card available until we actually call the SDK.
        instruction = overrides.get("_instruction")
        card = getattr(instruction, "read_card", None)
        if isinstance(card, CardProjection):
            overrides["_instruction"] = replace(instruction, read_card=card.preview)
        tool_rounds, _instruction, request_view = self._turn_request_view(overrides)
        proposal = getattr(_instruction, "proposal", None)
        # Loop rounds this attempt completed, read by an OpenAI fallback: it
        # counts rounds that executed nothing (nameless fragments) too.
        rounds_used = overrides.pop("_tool_rounds_used", None)
        if rounds_used is None:
            rounds_used = {}
        response_generation = overrides.pop("_response_generation", None)
        has_extra_body_override = "extra_body" in overrides
        override_extra_body = overrides.pop("extra_body", None)
        token_limit = overrides.pop("max_completion_tokens", None)
        if token_limit is None:
            token_limit = overrides.pop("max_tokens", None)
        if token_limit is None and self.llm is not None:
            token_limit = (
                getattr(self.llm, "max_completion_tokens", None)
                or getattr(self.llm, "max_tokens", None)
            )

        generation_is_active = _generation_check(self, response_generation)

        if not generation_is_active():
            return
        if not _ensure_genai():
            raise _GenaiToolsUnsupported("google-genai SDK not importable")
        types = _genai_support_impl._genai_types

        # Build tools once per session (registry is identity-stable
        # across iterations within one stream_text call).
        tools_payload: list = []
        allow_tools = overrides.pop("_allow_tools", True)
        if allow_tools and self.has_tools():
            decls = [t.to_gemini_function_declaration() for t in self._request_tool_definitions()]
            tools_payload = [types.Tool(function_declarations=decls)]

        # max_completion_tokens semantics: same intent as OpenAI path.
        gen_config_kw: dict = {}
        if token_limit:
            gen_config_kw["max_output_tokens"] = int(token_limit)
        if tools_payload:
            gen_config_kw["tools"] = tools_payload

        # Accumulate genuinely executed calls across iterations, symmetric with OpenAI;
        # zero versus nonzero makes cap diagnostics fundamentally different.
        executed_tool_calls = 0
        # Track early exit after zero execution with already streamed text, so logs do not
        # falsely claim iteration exhaustion when cap=3 may stop in round 1.
        zero_exec_break = False
        # The cap that ended the loop, for its log line: the round count at the
        # break, taken then (a later look at the request may see a released image).
        round_cap = getattr(self, "screen_tool_iterations", self.max_tool_iterations)
        for tool_iter in range(round_cap):
            rounds_used["count"] = tool_iter
            if not generation_is_active():
                return
            await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
            if not generation_is_active():
                return
            if self._tool_rounds_spent(tool_iter, tool_image_slots, lambda: request_view(messages)):
                round_cap = tool_iter
                break
            self._ensure_genai_client()
            system_instruction, contents = _genai_messages_to_contents(
                _slop_reduced_for_genai(request_view(messages, with_tools=bool(tools_payload)))
            )
            cfg_kw = dict(gen_config_kw)
            if system_instruction:
                cfg_kw["system_instruction"] = system_instruction
            effective_extra_body = _resolve_genai_extra_body(
                self,
                has_override=has_extra_body_override,
                override_extra_body=override_extra_body,
            )
            thinking_cfg = _extract_genai_thinking_config(types, effective_extra_body)
            if thinking_cfg is not None:
                cfg_kw["thinking_config"] = thinking_cfg
            try:
                config = types.GenerateContentConfig(**cfg_kw)
            except Exception as e:
                raise _GenaiToolsUnsupported(f"GenerateContentConfig rejected: {e}") from e

            request_model = getattr(self, "model", None) or "unknown"
            rejected_before_generation = False
            try:
                stream = await self._genai_client.aio.models.generate_content_stream(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
            except Exception as e:
                _record_genai_usage(
                    request_model,
                    None,
                    success=False,
                    source=_GENAI_USAGE_SOURCE,
                )
                # Never wrap all exceptions as _GenaiToolsUnsupported.
                # Catching it in _astream_with_tools permanently sets
                # _genai_tools_unsupported=True, making transient
                # 429/5xx/network/auth failures downgrade every later session turn
                # to OpenAI compatibility, which cannot handle Gemini tools.
                # Mark SDK/model tools unsupported only when messages explicitly contain
                # tool-support keywords. Reraise others to outer generic handlers,
                # which fall back for one turn and retry native genai next turn.
                err_msg = str(e).lower()
                if (
                    ("tool" in err_msg or "function" in err_msg)
                    and ("not support" in err_msg or "not_support" in err_msg or "unsupported" in err_msg or "invalid" in err_msg)
                ):
                    # Only a request validation rejection can pass the card
                    # to this turn's compatibility request. Similar wording
                    # in a server error cannot establish non-delivery.
                    rejected_before_generation = bool(tools_payload) and getattr(e, "code", None) in (400, 422)
                    raise _GenaiToolsUnsupported(
                        f"generate_content_stream rejected tools: {e}"
                    ) from e
                raise
            finally:
                if isinstance(card, CardProjection) and not rejected_before_generation:
                    card.consume()
                    card = None

            # No cancellation check here. With tools declared the SDK sends the
            # request during the await above, so a cancellation that landed
            # meanwhile is handled on the first chunk: publish what the request
            # carried, hand callers the answered chunk, and let the consumed
            # stream release its connection (the dual of _astream_declining_
            # tools). Without tools the SDK is lazy and the loop-top check has
            # already covered it.

            # Per-iteration accumulators.
            # list of (id, name, args_dict, raw_args_str, extra_content|None)
            collected_tool_calls: list = []
            # Whether any function_call appeared, including empty names later dropped:
            # use this, not collected, to identify tool rounds; all-dropped
            # calls leave collected empty without making this ordinary text.
            saw_tool_call_fragment = False
            had_text = False
            # Nonempty text actually yielded to users this turn differs from had_text,
            # whose text parts may be entirely suppressed by leak filters.
            # Base zero-execution retries only on visible text, matching OpenAI,
            # whose streamed_text_buffer already accumulates filtered output.
            visible_text = False
            # Accumulate user-yielded text as assistant-history content;
            # otherwise next-turn content="" leaves models unaware of
            # their own words, causing repeats/reversals.
            streamed_text_buffer = ""
            usage_emitted = False
            last_usage_meta = None
            stream_errored = False
            # Empty-completion diagnostics: latest finish_reason and prompt_feedback.
            # block_reason expose Gemini SAFETY/RECITATION/MAX_TOKENS.
            # Compatibility routes lose these details, so read directly from raw SDK
            # chunks here.
            iter_finish_reason: Optional[str] = None
            iter_block_reason: Optional[str] = None

            try:
                # Match OpenAI: previous-turn injected tool images count as delivered only when
                # the current SDK actually produces output.
                tool_frames_published = False
                async for chunk in stream:
                    if not tool_frames_published:
                        tool_frames_published = True
                        await self._publish_answered_tool_frames(
                            tool_image_slots, tool_bus_frames, turn_id=tool_frames_turn_id
                        )
                    if not generation_is_active():
                        # Answered, then cancelled: what the request carried was
                        # delivered. Publish (above), then let callers publish
                        # their pending bus copies on one empty chunk.
                        yield _answered_chunk()
                        return
                    # prompt_feedback.block_reason identifies safety-blocked inputs,
                    # possibly without any candidate appearing.
                    pf = getattr(chunk, "prompt_feedback", None)
                    if pf is not None:
                        br = getattr(pf, "block_reason", None)
                        if br:
                            iter_block_reason = _genai_reason_str(br)
                    usage_meta = getattr(chunk, "usage_metadata", None)
                    if usage_meta is not None:
                        last_usage_meta = usage_meta
                    candidates = getattr(chunk, "candidates", None) or []
                    if not candidates:
                        continue
                    cand = candidates[0]
                    fr = getattr(cand, "finish_reason", None)
                    if fr:
                        iter_finish_reason = _genai_reason_str(fr)
                    cand_content = getattr(cand, "content", None)
                    parts = getattr(cand_content, "parts", None) or []
                    for part in parts:
                        if not generation_is_active():
                            return
                        # Skip thinking parts (Gemini 2.5+ thinking models) — but
                        # surface the boolean "is thinking" pulse first so the
                        # bubble shows on genai reasoning turns too (dual with the
                        # OpenAI-compat reasoning_content path). The thought TEXT
                        # itself is still dropped.
                        if getattr(part, "thought", False):
                            if proposal is not None:
                                proposal.thought(getattr(part, "text", None) or "")
                            await self._notify_reasoning_active()
                            if not generation_is_active():
                                # Thought parts are never yielded, so callers
                                # may not have seen this answered request yet.
                                yield _answered_chunk()
                                return
                            continue
                        text = getattr(part, "text", None) or ""
                        fn_call = getattr(part, "function_call", None)
                        if allow_tools and fn_call is not None:
                            if proposal is not None:
                                proposal.invalidate()
                            saw_tool_call_fragment = True
                            tc_name = (getattr(fn_call, "name", "") or "").strip()
                            if not tc_name:
                                # Match OpenAI: empty-name function_calls result from SDK
                                # glitches/interrupted streams; storing them makes next-turn
                                # generate_content_stream reject anonymous-call schemas.
                                # Drop and warn.
                                logger.warning(
                                    "OmniOfflineClient(genai): dropping function_call "
                                    "with empty name (id=%r)",
                                    getattr(fn_call, "id", ""),
                                )
                                continue
                            args = dict(getattr(fn_call, "args", None) or {})
                            try:
                                raw_args = json.dumps(args, ensure_ascii=False)
                            except (TypeError, ValueError):
                                raw_args = "{}"
                            # thought_signature belongs to Part, not FunctionCall;
                            # capture into history here because next-turn Gemini thinking
                            # replay requires it unchanged alongside that call.
                            collected_tool_calls.append((
                                getattr(fn_call, "id", "") or "",
                                tc_name,
                                args,
                                raw_args,
                                _extra_content_from_thought_signature(
                                    getattr(part, "thought_signature", None)
                                ),
                            ))
                        elif text:
                            if proposal is not None:
                                text = proposal.feed(text)
                            if tool_leak_filter is not None:
                                text = self._filter_tool_leak_content(
                                    text, tool_leak_filter, provider=tool_leak_provider,
                                )
                            had_text = True
                            if text:
                                visible_text = True
                            streamed_text_buffer += text
                            chunk_out = LLMStreamChunk(content=text)
                            if tool_leak_filter is not None:
                                setattr(chunk_out, "_tool_leak_filtered", True)
                            yield chunk_out
                    # Usage metadata may arrive on the chunk.
                    if not generation_is_active():
                        return
                    if usage_meta is not None and not usage_emitted:
                        try:
                            counts = _extract_genai_usage_dict(usage_meta)
                            usage_dict = {
                                "prompt_tokens": counts["prompt_tokens"],
                                "completion_tokens": counts["completion_tokens"],
                                "total_tokens": counts["total_tokens"],
                            }
                            # Empty-completion diagnostics: store prompt_tokens on self,
                            # for upper stream_text fallback warnings, symmetric with OpenAI.
                            if usage_dict["prompt_tokens"]:
                                self._last_prompt_tokens = usage_dict["prompt_tokens"]
                            yield LLMStreamChunk(
                                content="",
                                usage_metadata=usage_dict,
                                response_metadata={"token_usage": usage_dict},
                            )
                            usage_emitted = True
                        except Exception as usage_err:
                            # Optional usage telemetry must not break streaming for SDK differences,
                            # missing fields, or incorrect types. Debug-log only,
                            # letting user replies continue.
                            logger.debug(
                                "genai usage_metadata emit skipped: %s",
                                usage_err,
                            )
            except Exception as e:
                stream_errored = True
                _record_genai_usage(
                    request_model,
                    last_usage_meta,
                    success=False,
                    source=_GENAI_USAGE_SOURCE,
                )
                err_msg = str(e).lower()
                # Match generate_content_stream's own exception handling:
                # only messages explicitly combining tool/function with not_support/unsupported/
                # invalid identify unsupported SDK/model tools and permanently
                # downgrade compatibility. Other stream exceptions, including function-call
                # timeouts, propagate for temporary fallback and retry next turn.
                if (
                    ("tool" in err_msg or "function" in err_msg)
                    and ("not support" in err_msg or "not_support" in err_msg or "unsupported" in err_msg or "invalid" in err_msg)
                ):
                    raise _GenaiToolsUnsupported(f"genai stream rejected tools: {e}") from e
                raise
            finally:
                if not stream_errored and last_usage_meta is not None:
                    _record_genai_usage(
                        request_model,
                        last_usage_meta,
                        success=True,
                        source=_GENAI_USAGE_SOURCE,
                    )

            if not generation_is_active():
                return
            if proposal is not None and (tail := proposal.end(iter_finish_reason, iter_block_reason)):
                streamed_text_buffer += tail
                yield LLMStreamChunk(content=tail)
            if last_usage_meta is not None and not usage_emitted:
                try:
                    counts = _extract_genai_usage_dict(last_usage_meta)
                    usage_dict = {
                        "prompt_tokens": counts["prompt_tokens"],
                        "completion_tokens": counts["completion_tokens"],
                        "total_tokens": counts["total_tokens"],
                    }
                    if usage_dict["prompt_tokens"]:
                        self._last_prompt_tokens = usage_dict["prompt_tokens"]
                    yield LLMStreamChunk(
                        content="",
                        usage_metadata=usage_dict,
                        response_metadata={"token_usage": usage_dict},
                    )
                    usage_emitted = True
                except Exception as usage_err:
                    logger.debug("genai usage_metadata emit skipped: %s", usage_err)
            # Empty-completion diagnostics persist self fields and emit dedicated INFO logs,
            # symmetric with OpenAI; either finish_reason/block_reason may arrive first, and whichever
            # arrives wins; stream_text/prompt_ephemeral fallback warnings read both fields.
            self._last_finish_reason = iter_finish_reason
            self._last_block_reason = iter_block_reason
            if not had_text and not collected_tool_calls:
                # Defensive getattr matches OpenAI and supports __new__ test doubles bypassing initialization.
                logger.info(
                    "OmniOfflineClient(genai): empty completion finish_reason=%s "
                    "block_reason=%s tool_iter=%d model=%s prompt_tokens=%s",
                    iter_finish_reason, iter_block_reason, tool_iter,
                    getattr(self, "model", None),
                    getattr(self, "_last_prompt_tokens", None),
                )

            if call_gate is not None and saw_tool_call_fragment:
                allowed_names = self._gate_tool_calls(
                    [(name, extra) for _id, name, _args, _raw, extra in collected_tool_calls], call_gate,
                )
                if not allowed_names:
                    # An answer of calls alone yielded nothing so far: tell the
                    # caller the request was answered, so it publishes its copies.
                    yield _answered_chunk()
                    return
                collected_tool_calls = [call for call in collected_tool_calls if call[1] in allowed_names]
            if saw_tool_call_fragment and self._has_tool_handler():
                # Ordering invariant, symmetric with OpenAI _tools.py's finalize/yield-tail-before-notify:
                # emit every leak-filter-held pretool fragment before
                # round-start callbacks. Buffered callers clear reply_chunks
                # there; notifying before yielding tail puts held text into
                # newly cleared buffers and still sends it externally,
                # defeating the filter's holdback.
                #
                # This is a tool round even if every empty-name call drops;
                # attaching round-start only under nonempty collected misses
                # all-dropped calls, precisely where pretool text would escape
                # as a complete reply.
                #
                # Tail enters streamed_text_buffer only for nonempty collected,
                # where an assistant history turn is written and tail belongs to
                # its content. All-dropped rounds write no assistant turn and
                # yield tail only to users.
                if tool_leak_filter is not None:
                    tail, event = tool_leak_filter.finalize()
                    if event:
                        log_tool_leak_filtered(event, provider=tool_leak_provider)
                    if tail:
                        if collected_tool_calls:
                            streamed_text_buffer += tail
                        # Tail is genuinely user-visible even without buffer insertion
                        # on all-drop paths; include it in zero-execution decisions.
                        visible_text = True
                        tail_chunk = LLMStreamChunk(content=tail)
                        setattr(tail_chunk, "_tool_leak_filtered", True)
                        yield tail_chunk
                    tool_leak_filter.reset()
                await self._notify_tool_round_start()
            if (
                saw_tool_call_fragment
                and not collected_tool_calls
                and self._has_tool_handler()
            ):
                # Zero-execution rounds with all empty-name calls dropped leave messages
                # unchanged. Retrying provides no new information and repeats
                # the same pretool text; cap=3 produced repeated checking
                # promises before a final answer in actual main-app testing.
                #
                # Retry only if nothing reached users this round, making retries
                # visibility-free while SDK glitches may resolve next round. Otherwise
                # break toward forced-finalize. This preserves #2597's purpose:
                # avoid early returns and reach forced-finalize plus cap
                # diagnostics; only excessive retries are reduced.
                #
                # Use visible_text rather than had_text: tool-marker text entirely
                # suppressed by leak filters still sets had_text but shows users
                # nothing. Abandoning retries there discards calls that could succeed
                # next round (Codex P2).
                #
                # Round-start subscribers such as QQ recall buffer replies and
                # already cleared reply_chunks above, so none of this pretool text
                # actually reached users. Replay concerns do not apply;
                # breaking only loses recoverable tool calls and leaves recall
                # replies without memory results (Codex).
                if visible_text and getattr(self, "on_tool_round_start", None) is None:
                    zero_exec_break = True
                    break
                continue
            if collected_tool_calls and self._has_tool_handler():
                if not generation_is_active():
                    return
                # Execute tools, append a unified assistant + tool history (dict shape
                # accepted by both paths), then continue tool-iteration loop.
                tool_calls_dict = []
                for i, (tc_id, tc_name, _args, tc_raw, tc_extra) in enumerate(collected_tool_calls):
                    entry = {
                        "id": tc_id or f"call_{i}",
                        "type": "function",
                        "function": {"name": tc_name, "arguments": tc_raw},
                    }
                    if tc_extra:
                        entry["extra_content"] = tc_extra
                    tool_calls_dict.append(entry)
                # Persist this turn's already-streamed text alongside history. Gemini allows
                # text and function_call parts within one turn; leaving
                # content empty hides prior words from next-turn context,
                # causing repetition/reversal and history ordering inconsistent with actual generation.
                assistant_turn = {
                    "role": "assistant",
                    # Symmetric with the OpenAI path: strip leaked <think> CoT
                    # before persisting the pre-tool text to history (no-op on
                    # clean replies / the genai path, which routes thought out).
                    "content": strip_thinking_segments(streamed_text_buffer),
                    "tool_calls": tool_calls_dict,
                }
                # Built before the round (see _run_tool_round): a call that
                # cannot be constructed stops the turn before any side effect.
                tool_calls = [
                    ToolCall(
                        name=tc_name,
                        arguments=tc_args,
                        call_id=tc_id or f"call_{i}",
                        raw_arguments=tc_raw,
                        may_run=call_gate[0] if call_gate is not None else None,
                        never_ran=call_gate[2] if call_gate is not None else None,
                    )
                    for i, (tc_id, tc_name, tc_args, tc_raw, _tc_extra)
                    in enumerate(collected_tool_calls)
                ]
                executed, live = await self._run_tool_round(
                    messages,
                    assistant_turn,
                    tool_calls,
                    tool_image_slots=tool_image_slots,
                    tool_bus_frames=tool_bus_frames,
                    generation_is_active=generation_is_active,
                    log_prefix="OmniOfflineClient(genai)",
                    tool_rounds=tool_rounds,
                )
                executed_tool_calls += executed
                if not live:
                    # Cancelled: the kept prefix is persisted, so the caller
                    # still needs the sentinel; no image turns, no next call.
                    if executed:
                        yield LLMStreamChunk(content="", tool_round_persisted=True)
                    return
                # Sentinel mirrors OpenAI, telling upper stream_text to clear
                # final-segment buffers because pretool text now resides in
                # assistant-turn content.
                yield LLMStreamChunk(content="", tool_round_persisted=True)
                # Loop again to let the model produce a final answer. A
                # cancellation during that yield is caught at the loop top or,
                # after the last round, at the loop exit.
                if not had_text:
                    continue
                # Edge case: model emitted text AND tool calls — text already
                # streamed to the user. Continue to next iter to give the
                # model a chance to follow up after seeing tool results.
                continue
            return
        # Every loop round ran: the cap, or the round that broke off after
        # streaming text (the spent-budget break set round_cap to its count).
        rounds_used["count"] = tool_iter + 1 if zero_exec_break else round_cap
        if not generation_is_active():
            return
        if executed_tool_calls == 0:
            # Match OpenAI: tool rounds executing nothing because every call has
            # empty names deserve their own high-value diagnostic.
            logger.warning(
                "OmniOfflineClient(genai): %s with 0 executed tool calls "
                "(dropped nameless function_call parts); forcing final answer "
                "without tools",
                "zero-execution round after streaming text" if zero_exec_break
                else f"tool iteration cap {round_cap} reached",
            )
        elif zero_exec_break:
            # Prior successful calls followed by a zero-execution visible-text round do not
            # exhaust iterations; never label them runaway caps.
            logger.warning(
                "OmniOfflineClient(genai): zero-execution round after streaming "
                "text (dropped nameless function_call parts) with %d executed "
                "tool calls so far; forcing final answer without tools",
                executed_tool_calls,
            )
        elif round_cap == 1:
            # cap=1 is the intended QQ single-round budget; normal recall necessarily
            # exhausts it, so log INFO, symmetric with OpenAI.
            logger.info(
                "OmniOfflineClient(genai): single tool round budget spent; "
                "forcing final answer without tools",
            )
        else:
            logger.warning(
                "OmniOfflineClient(genai): tool iteration cap %d reached; forcing final answer without tools",
                round_cap,
            )
        # Forced-finalize matches OpenAI: remove tools and regenerate final text
        # from accumulated results, preventing total silence at caps.
        # Propagate SDK failures unchanged to existing stream_text/prompt_ephemeral
        # retry/status/response_discarded bubble-cleanup handling, matching OpenAI.
        # Converting failures to warnings disguises them as empty replies, potentially
        # restoring postcap silence for weak models, contrary to this fallback's purpose.
        # Loop-exit checks already cover cancellation; only synchronous logging intervenes.
        # Same consent check as every loop round, before the final request is built:
        # consent may have been revoked while the last round's sentinel was consumed.
        await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
        if not generation_is_active():
            return
        final_cfg_kw = {k: v for k, v in gen_config_kw.items() if k != "tools"}
        final_system_instruction, final_contents = _genai_messages_to_contents(
            _slop_reduced_for_genai(request_view(messages, with_tools=False))
        )
        if final_system_instruction:
            final_cfg_kw["system_instruction"] = final_system_instruction
        final_extra_body = _resolve_genai_extra_body(
            self,
            has_override=has_extra_body_override,
            override_extra_body=override_extra_body,
        )
        final_thinking_cfg = _extract_genai_thinking_config(types, final_extra_body)
        if final_thinking_cfg is not None:
            final_cfg_kw["thinking_config"] = final_thinking_cfg
        final_config = types.GenerateContentConfig(**final_cfg_kw)
        # Same reason as inside the loop: the forced finalize is reached after
        # the tool iterations, so a switch_model that happened in one of them
        # has already dropped the client.
        self._ensure_genai_client()
        final_request_model = getattr(self, "model", None) or "unknown"
        if isinstance(card, CardProjection):
            card.consume()
        try:
            final_stream = await self._genai_client.aio.models.generate_content_stream(
                model=self.model,
                contents=final_contents,
                config=final_config,
            )
        except Exception:
            _record_genai_usage(
                final_request_model,
                None,
                success=False,
                source=_GENAI_USAGE_SOURCE,
            )
            raise
        # Safe to return here: the forced final call carries no tools, and
        # without tools the SDK is lazy, so nothing was sent yet.
        if not generation_is_active():
            return
        final_finish_reason: Optional[str] = None
        final_block_reason: Optional[str] = None
        final_prompt_tokens: Optional[int] = None
        final_had_text = False
        final_last_usage_meta = None
        final_stream_errored = False
        # Match OpenAI by retaining unreleased tool images for forced finalization too.
        tool_frames_published = False
        try:
            async for chunk in final_stream:
                if not tool_frames_published:
                    tool_frames_published = True
                    await self._publish_answered_tool_frames(
                        tool_image_slots, tool_bus_frames, turn_id=tool_frames_turn_id
                    )
                if not generation_is_active():
                    # Answered, then cancelled: see the tool-loop stream above.
                    yield _answered_chunk()
                    return
                # Collect block_reason/finish_reason/prompt_tokens symmetrically with normal genai,
                # or safety/recitation/max-token suppression during forced finalization
                # makes upper diagnostics cite the previous tool iteration's
                # stale finish reason.
                pf = getattr(chunk, "prompt_feedback", None)
                if pf is not None:
                    br = getattr(pf, "block_reason", None)
                    if br:
                        final_block_reason = _genai_reason_str(br)
                usage_meta = getattr(chunk, "usage_metadata", None)
                if usage_meta is not None:
                    final_last_usage_meta = usage_meta
                    pt = getattr(usage_meta, "prompt_token_count", 0) or 0
                    if pt:
                        final_prompt_tokens = pt
                candidates = getattr(chunk, "candidates", None) or []
                if not candidates:
                    continue
                cand = candidates[0]
                fr = getattr(cand, "finish_reason", None)
                if fr:
                    final_finish_reason = _genai_reason_str(fr)
                cand_content = getattr(cand, "content", None)
                for part in (getattr(cand_content, "parts", None) or []):
                    if not generation_is_active():
                        return
                    if getattr(part, "thought", False):
                        continue
                    text = getattr(part, "text", None) or ""
                    if text:
                        if proposal is not None:
                            text = proposal.feed(text)
                        if tool_leak_filter is not None:
                            text = self._filter_tool_leak_content(
                                text, tool_leak_filter, provider=tool_leak_provider,
                            )
                        final_had_text = True
                        chunk_out = LLMStreamChunk(content=text)
                        if tool_leak_filter is not None:
                            setattr(chunk_out, "_tool_leak_filtered", True)
                        yield chunk_out
        except Exception:
            final_stream_errored = True
            _record_genai_usage(
                final_request_model,
                final_last_usage_meta,
                success=False,
                source=_GENAI_USAGE_SOURCE,
            )
            raise
        finally:
            if not final_stream_errored and final_last_usage_meta is not None:
                _record_genai_usage(
                    final_request_model,
                    final_last_usage_meta,
                    success=True,
                    source=_GENAI_USAGE_SOURCE,
                )
        if proposal is not None and (tail := proposal.end(final_finish_reason, final_block_reason)):
            yield LLMStreamChunk(content=tail)
        # Persist this forced-finalize call's own diagnostics, including prompt_tokens.
        # Keep prompt_tokens local and assign unconditionally after streaming; blocked/missing usage writes None,
        # never prior iteration values that contaminate INFO/LLM_NO_RESPONSE diagnostics.
        self._last_finish_reason = final_finish_reason
        self._last_block_reason = final_block_reason
        self._last_prompt_tokens = final_prompt_tokens
        if not final_had_text:
            logger.info(
                "OmniOfflineClient(genai): forced-finalize empty completion "
                "finish_reason=%s block_reason=%s model=%s prompt_tokens=%s",
                final_finish_reason, final_block_reason,
                getattr(self, "model", None),
                final_prompt_tokens,
            )


_install_genai_state_proxy(__name__)
del _install_genai_state_proxy
