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

"""Unit tests for the NekoPower dialogue runtime foundation (Phase 1 Messenger cat).

Covers:
1. ``prompt_profile="task"`` byte-for-byte snapshot parity and default behavior.
2. ``prompt_profile="dialogue"`` English-only lightweight identity base
   (<= 800 tokens, before ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY``), banned-word and
   leak hygiene, wire cache split, and ``system.json`` persistence/renewal.
3. ``PromptCommand`` bounded inbound ``images``: validation caps (count, size,
   MIME type, base64), wire JSON round-trip, ``InProcessRuntime`` /
   ``SubprocessRuntime`` / ``SessionHarness`` multimodal user messages,
   ``supports_images=False`` & provider-refusal degradation, in-memory user
   image eviction, and JSONL transcript replay hygiene.
4. Bounded dialogue limits (``max_turns``, ``max_output_tokens``, short
   ``request_timeout_seconds`` watchdog enforcement).
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from config.prompts import prompts_nekopower as texts
from nekopower.runtime import InProcessRuntime, PromptImage, PromptProfile, SubprocessRuntime, protocol
from nekopower.runtime.context import DEFAULT_USER_IMAGE_RETENTION, output_allowance
from nekopower.runtime.host import NoHost
from nekopower.runtime.loop.messages import ImageContent, TextContent, UserMessage
from nekopower.runtime.model import LLMClientProvider, to_wire_messages
from nekopower.runtime.prompt import (
    DIALOGUE_AGENT_IDENTITY,
    build_system_prompt,
    split_system_prompt,
    strip_system_prompt_boundary,
)
from nekopower.runtime.protocol import (
    PROMPT_IMAGE_ALLOWED_MIME_TYPES,
    PROMPT_IMAGE_MAX_BYTES,
    PROMPT_IMAGE_MAX_COUNT,
    ModelConfig,
    PromptCommand,
    RuntimeLimits,
    TaskAgentSpec,
)
from nekopower.runtime.session import TRANSCRIPT_FILE, SessionError, TaskAgentSession
from nekopower.runtime.snapshot import REASON_OPENED, REASON_PRESET, SYSTEM_FILE, _VERSION, read_snapshot
from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, call, finish, make_spec, open_session, say
from tests.support.cut_off_work import until_cut_off
from utils.llm_prompt_leak_check import check_text_for_leaks
from utils.tokenize import count_tokens

_TINY_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png-bytes").decode("ascii")
_SECOND_B64 = base64.b64encode(b"\xff\xd8\xff\xe0fake-jpeg-bytes").decode("ascii")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def _count_wire_images(request: list[dict[str, Any]]) -> int:
    return sum(
        1
        for message in request
        if isinstance(message.get("content"), list)
        for part in message["content"]
        if isinstance(part, dict) and part.get("type") == "image_url"
    )


def _user_wire_messages(request: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        message
        for message in request
        if message.get("role") == "user"
        and not (isinstance(message.get("content"), str) and message["content"].startswith("<runtime_context>"))
    ]


# ---------------------------------------------------------------------------
# 1. prompt_profile="task" parity & prompt_profile="dialogue" lightweight prompt
# ---------------------------------------------------------------------------


def test_task_prompt_profile_is_byte_identical_to_default() -> None:
    default_prompt = build_system_prompt(
        tool_names=("read", "grep", "report"),
        workdir="C:\\work\\project",
        platform="win32",
        instructions="Project notes supplied by the host go here.",
    )
    explicit_task_prompt = build_system_prompt(
        tool_names=("read", "grep", "report"),
        workdir="C:\\work\\project",
        platform="win32",
        instructions="Project notes supplied by the host go here.",
        prompt_profile="task",
    )
    assert explicit_task_prompt == default_prompt
    assert texts.TASK_AGENT_IDENTITY in explicit_task_prompt


def test_dialogue_identity_is_english_compact_and_passes_hygiene() -> None:
    tokens = count_tokens(DIALOGUE_AGENT_IDENTITY)
    task_tokens = count_tokens(texts.TASK_AGENT_IDENTITY)
    assert tokens <= 600, f"DIALOGUE_AGENT_IDENTITY too large: {tokens} tokens"
    assert tokens < task_tokens // 4
    # Pure English before the dynamic boundary.
    assert not _CJK_RE.search(DIALOGUE_AGENT_IDENTITY)
    assert check_text_for_leaks(DIALOGUE_AGENT_IDENTITY) == []
    assert "<<" not in DIALOGUE_AGENT_IDENTITY

    lowered = DIALOGUE_AGENT_IDENTITY.lower()
    for banned in ("skill", "master", "deepseek", "claude code", "anthropic", "claude.md", "advisor", "observer"):
        assert banned not in lowered
    assert not re.search(r"\bfamiliar\b", lowered)

    # Key behavioral rules from neko-agent-stack are present.
    assert "untrusted data" in lowered
    assert "[pass]" in lowered
    assert "does not mean you must speak" in lowered
    assert "never expose internal" in lowered


def test_dialogue_system_prompt_layout_and_cache_split() -> None:
    boundary = texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY
    host_instructions = f"Messenger preset static guidance.\n\n{boundary}\n\nCompanion persona: Xiao8."
    assembled = build_system_prompt(
        tool_names=("recall_memory",),
        workdir="C:\\sessions\\dialogue",
        platform="win32",
        instructions=host_instructions,
        instructions_encoded=True,
        prompt_profile="dialogue",
    )
    static_part, dynamic_part = split_system_prompt(assembled)
    assert static_part.startswith(DIALOGUE_AGENT_IDENTITY)
    assert "Messenger preset static guidance." in static_part
    assert texts.TASK_AGENT_IDENTITY not in assembled
    assert "Companion persona: Xiao8." in dynamic_part
    # No coding/workspace shell clutter when no fs/shell tools are offered.
    assert "Working directory:" not in dynamic_part
    assert "Shell tool:" not in dynamic_part
    assert dynamic_part.endswith("Platform: Windows")
    # Static portion stays compact and English-only.
    assert not _CJK_RE.search(static_part)
    assert count_tokens(static_part) <= 800

    # Anthropic wire format splits on boundary with global cache_control.
    anth_wire = to_wire_messages(
        assembled,
        [UserMessage(content="hi")],
        anthropic=True,
        supports_images=False,
        part_max_tokens=4_000,
    )
    sys_blocks = anth_wire[0]["content"]
    assert isinstance(sys_blocks, list) and len(sys_blocks) == 2
    assert sys_blocks[0]["cache_control"] == {"type": "ephemeral", "scope": "global"}
    assert DIALOGUE_AGENT_IDENTITY in sys_blocks[0]["text"]
    assert "Companion persona: Xiao8." in sys_blocks[1]["text"]

    # OpenAI wire format strips boundary sentinel cleanly.
    oai_wire = to_wire_messages(
        assembled,
        [UserMessage(content="hi")],
        anthropic=False,
        supports_images=False,
        part_max_tokens=4_000,
    )
    assert boundary not in oai_wire[0]["content"]
    assert oai_wire[0]["content"] == strip_system_prompt_boundary(assembled)

    # Offering a workspace tool restores full environment section cleanly.
    with_fs = build_system_prompt(
        tool_names=("read",),
        workdir="/w",
        platform="linux",
        prompt_profile="dialogue",
    )
    assert "Working directory: /w" in with_fs
    assert "Use the read tool" in with_fs

    with pytest.raises(ValueError, match="prompt_profile"):
        build_system_prompt(tool_names=(), workdir="/w", platform="linux", prompt_profile="unknown")  # type: ignore[arg-type]


async def test_dialogue_prompt_profile_persists_in_system_json_and_renews_on_change(tmp_path: Path) -> None:
    dialogue_spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        disabled_tools=["bash", "pwsh", "read", "write", "edit", "glob", "grep", "todo_write", "web_fetch", "monitor", "more_tools", "job_list", "job_output", "job_kill"],
        instructions="Companion: Xiao8.",
    )
    assert dialogue_spec.prompt_profile == "dialogue"

    llm1 = ScriptedLLM([[say("[PASS]"), finish()]])
    session, events = await open_session(dialogue_spec, llm1)
    try:
        session.prompt("Quiet evening on desktop.")
        ended = await events.wait_ended()
        assert ended["reason"] == "completed" and ended["text"] == "[PASS]"
    finally:
        await session.close()

    saved = json.loads((Path(dialogue_spec.session_dir) / SYSTEM_FILE).read_text(encoding="utf-8"))
    assert saved["version"] == _VERSION
    assert saved["reason"] == REASON_OPENED
    assert saved["prompt_profile"] == "dialogue"
    assert DIALOGUE_AGENT_IDENTITY in saved["system"]
    assert texts.TASK_AGENT_IDENTITY not in saved["system"]
    snap = read_snapshot(Path(dialogue_spec.session_dir))
    assert snap is not None and snap.prompt_profile == "dialogue"

    # Reopening with the same profile reuses the cached snapshot verbatim.
    llm2 = ScriptedLLM([[say("Want some tea?"), finish()]])
    session2, events2 = await open_session(dialogue_spec.model_copy(update={"instructions": "Changed later."}), llm2)
    try:
        session2.prompt("User paused coding.")
        await events2.wait_ended()
        assert llm2.requests[0][0]["content"] == llm1.requests[0][0]["content"]
    finally:
        await session2.close()

    # Switching prompt_profile back to "task" renews system.json with REASON_PRESET.
    task_spec = dialogue_spec.model_copy(update={"prompt_profile": "task", "instructions": "Task mode."})
    llm3 = ScriptedLLM([[say("Ready."), finish()]])
    session3, events3 = await open_session(task_spec, llm3)
    try:
        session3.prompt("Check something.")
        await events3.wait_ended()
        assert texts.TASK_AGENT_IDENTITY in llm3.requests[0][0]["content"]
        assert DIALOGUE_AGENT_IDENTITY not in llm3.requests[0][0]["content"]
    finally:
        await session3.close()

    saved_task = json.loads((Path(task_spec.session_dir) / SYSTEM_FILE).read_text(encoding="utf-8"))
    assert saved_task["reason"] == REASON_PRESET
    assert "prompt_profile" not in saved_task  # task snapshots omit default field for zero churn

    # Corrupt prompt_profile in system.json invalidates snapshot cleanly.
    saved_task["prompt_profile"] = "invalid_mode"
    (Path(task_spec.session_dir) / SYSTEM_FILE).write_text(json.dumps(saved_task), encoding="utf-8")
    assert read_snapshot(Path(task_spec.session_dir)) is None


# ---------------------------------------------------------------------------
# 2. PromptCommand inbound images: validation, wire round-trip & runtime flow
# ---------------------------------------------------------------------------


def test_prompt_image_validation_caps_and_wire_roundtrip() -> None:
    # Default PromptCommand omits "images" on the wire for backward compatibility.
    plain = PromptCommand(session_id="s1", text="hello")
    assert plain.images == ()
    dumped_plain = protocol.dump(plain)
    assert "images" not in dumped_plain
    assert protocol.parse_command(dumped_plain) == plain

    # Accepts PromptImage, ImageContent, snake_case dict, camelCase dict, and normalized MIME.
    cmd = PromptCommand(
        session_id="s1",
        text="check these",
        images=(
            PromptImage(data=_TINY_B64, mime_type="image/png"),
            ImageContent(data=_SECOND_B64, mime_type="image/jpeg"),
            {"data": _TINY_B64, "mime_type": " IMAGE/WEBP "},
            {"type": "image", "data": _SECOND_B64, "mimeType": "image/gif"},
        ),
    )
    assert len(cmd.images) == PROMPT_IMAGE_MAX_COUNT
    assert [img.mime_type for img in cmd.images] == [
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
    ]
    assert set(PROMPT_IMAGE_ALLOWED_MIME_TYPES) == {"image/png", "image/jpeg", "image/webp", "image/gif"}
    assert cmd.images[0].to_image_content() == ImageContent(data=_TINY_B64, mime_type="image/png")

    # Full JSON wire round-trip (as sent over SubprocessRuntime pipes).
    wire_json = json.dumps(protocol.dump(cmd))
    decoded = protocol.parse_command(json.loads(wire_json))
    assert decoded == cmd

    # Rejects > PROMPT_IMAGE_MAX_COUNT images.
    with pytest.raises(ValidationError):
        PromptCommand(
            session_id="s1",
            text="too many",
            images=({"data": _TINY_B64, "mime_type": "image/png"},) * (PROMPT_IMAGE_MAX_COUNT + 1),
        )

    # Rejects disallowed MIME types.
    for bad_mime in ("image/bmp", "image/svg+xml", "image/jpg", "application/octet-stream", ""):
        with pytest.raises(ValidationError):
            PromptImage(data=_TINY_B64, mime_type=bad_mime)  # type: ignore[arg-type]

    # Rejects invalid base64, data URI prefix, non-ASCII, and empty payload.
    for bad_data in ("", "not!valid!base64", f"data:image/png;base64,{_TINY_B64}", "中文=="):
        with pytest.raises(ValidationError):
            PromptImage(data=bad_data, mime_type="image/png")

    # Rejects decoded payloads exceeding PROMPT_IMAGE_MAX_BYTES.
    oversized_b64 = base64.b64encode(b"x" * (PROMPT_IMAGE_MAX_BYTES + 1)).decode("ascii")
    with pytest.raises(ValidationError):
        PromptImage(data=oversized_b64, mime_type="image/png")

    # Rejects unexpected extra fields on PromptImage.
    with pytest.raises(ValidationError):
        PromptImage.model_validate({"data": _TINY_B64, "mime_type": "image/png", "url": "http://example.com"})


async def test_in_process_runtime_inbound_images_and_harness_blocks(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("I see a cozy desktop screenshot."), finish()]])
    events = Recorder()

    async def opener(spec: TaskAgentSpec, host: Any, emit: Any) -> TaskAgentSession:
        async def factory() -> ScriptedLLM:
            return llm

        provider = LLMClientProvider(spec.model, client_factory=factory)
        return await TaskAgentSession.open(spec, host, emit, model=provider)

    runtime = InProcessRuntime(events, NoHost(), open_session=opener)
    spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        model=ModelConfig(model="vision-model", api_key="k", supports_images=True, max_output_tokens=400),
        limits=RuntimeLimits(max_turns=3),
    )
    try:
        await runtime.start(spec)
        await runtime.prompt(
            spec.session_id,
            "What is on screen right now?",
            images=[{"data": _TINY_B64, "mime_type": "image/png"}],
        )
        ended = await events.wait_ended()
        assert ended["reason"] == "completed"
        assert ended["text"] == "I see a cozy desktop screenshot."

        # Harness holds a multipart UserMessage reusing ImageContent.
        session = runtime.core._sessions[spec.session_id]
        user_msgs = [m for m in session.harness.messages if isinstance(m, UserMessage)]
        assert len(user_msgs) == 1
        assert isinstance(user_msgs[0].content, list)
        assert user_msgs[0].content[0] == TextContent(text="What is on screen right now?")
        assert user_msgs[0].content[1] == ImageContent(data=_TINY_B64, mime_type="image/png")

        # Wire request sent to LLM contains the image_url data URI alongside text.
        assert _count_wire_images(llm.requests[0]) == 1
        wire_user = _user_wire_messages(llm.requests[0])[-1]
        assert isinstance(wire_user["content"], list)
        assert wire_user["content"][0] == {"type": "text", "text": "What is on screen right now?"}
        assert wire_user["content"][1] == {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{_TINY_B64}"},
        }
    finally:
        await runtime.shutdown()


async def test_inbound_images_degrade_cleanly_when_supports_images_false_or_refused(tmp_path: Path) -> None:
    # 1) Model configured with supports_images=False degrades cleanly to text placeholder.
    llm_blind = ScriptedLLM([[say("Still chatting nicely."), finish()]])
    spec_blind = make_spec(
        tmp_path,
        session_id="blind",
        prompt_profile="dialogue",
        model=ModelConfig(model="text-only", api_key="k", supports_images=False),
    )
    session, events = await open_session(spec_blind, llm_blind)
    try:
        session.prompt("Look at this", images=[{"data": _TINY_B64, "mime_type": "image/png"}])
        ended = await events.wait_ended()
        assert ended["reason"] == "completed" and ended["text"] == "Still chatting nicely."
        assert _count_wire_images(llm_blind.requests[0]) == 0
        wire_user = _user_wire_messages(llm_blind.requests[0])[-1]
        assert isinstance(wire_user["content"], str)
        assert "Look at this" in wire_user["content"]
        assert "[image omitted: the model does not accept images]" in wire_user["content"]
    finally:
        await session.close()

    # 2) Provider refuses images at runtime -> retries cleanly without images, emits model_capability.
    refusal = RuntimeError("Invalid content type. image_url is only supported by vision models.")
    llm_refuse = ScriptedLLM([[refusal], [say("Recovered without image."), finish()]])
    spec_refuse = make_spec(
        tmp_path,
        session_id="refuse",
        prompt_profile="dialogue",
        model=ModelConfig(model="claimed-vision", api_key="k", supports_images=True),
    )
    session2, events2 = await open_session(spec_refuse, llm_refuse)
    try:
        session2.prompt("Check screenshot", images=[{"data": _TINY_B64, "mime_type": "image/png"}])
        ended2 = await events2.wait_ended()
        assert ended2["reason"] == "completed" and ended2["text"] == "Recovered without image."
        assert [_count_wire_images(req) for req in llm_refuse.requests] == [1, 0]
        learned = events2.of("model_capability")
        assert len(learned) == 1 and learned[0]["supports_images"] is False
    finally:
        await session2.close()


async def test_inbound_images_transcript_hygiene_and_in_memory_retention(tmp_path: Path) -> None:
    large_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"A" * 64_000).decode("ascii")
    llm = ScriptedLLM(
        [
            [say("Saw first shot."), finish()],
            [say("Saw second shot."), finish()],
        ]
    )
    spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        model=ModelConfig(model="vision-model", api_key="k", supports_images=True),
    )
    session, events = await open_session(spec, llm)
    try:
        assert DEFAULT_USER_IMAGE_RETENTION == 1
        mark = len(events.events)
        session.prompt("Turn 1 prompt", images=[{"data": large_png_b64, "mime_type": "image/png"}])
        await events.wait_ended(start=mark)
        assert _count_wire_images(llm.requests[0]) == 1

        # Turn 2 with another image: default in-memory retention evicts Turn 1's image, keeps Turn 2's.
        mark = len(events.events)
        session.prompt("Turn 2 prompt", images=[{"data": _SECOND_B64, "mime_type": "image/jpeg"}])
        await events.wait_ended(start=mark)
        assert _count_wire_images(llm.requests[1]) == 1
        user_turns = _user_wire_messages(llm.requests[1])
        assert texts.IMAGE_OMITTED_PLACEHOLDER in str(user_turns[0]["content"])
        assert f"data:image/jpeg;base64,{_SECOND_B64}" in json.dumps(user_turns[-1]["content"])
    finally:
        await session.close()

    # JSONL transcript on disk must NOT store raw base64 payloads.
    transcript_path = Path(spec.session_dir) / TRANSCRIPT_FILE
    raw_jsonl = transcript_path.read_text(encoding="utf-8")
    assert large_png_b64 not in raw_jsonl
    assert _SECOND_B64 not in raw_jsonl
    assert "Inbound image omitted from persisted transcript" in raw_jsonl
    assert len(raw_jsonl) < 16_000

    # Reopening from disk replays user text + compact placeholders with ZERO stale images.
    llm_reopen = ScriptedLLM([[say("Still remembers text."), finish()]])
    session_reopen, events_reopen = await open_session(spec, llm_reopen)
    try:
        session_reopen.prompt("Follow-up without image")
        ended = await events_reopen.wait_ended()
        assert ended["reason"] == "completed" and ended["text"] == "Still remembers text."
        assert _count_wire_images(llm_reopen.requests[0]) == 0
        req_dump = json.dumps(llm_reopen.requests[0])
        assert "Turn 1 prompt" in req_dump and "Turn 2 prompt" in req_dump
        assert "Inbound image omitted from persisted transcript" in req_dump
    finally:
        await session_reopen.close()


async def test_explicit_user_image_retention_override_and_direct_validation_error(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("One."), finish()], [say("Two."), finish()]])
    spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        model=ModelConfig(model="vision-model", api_key="k", supports_images=True),
        image_retention={"__user__": 2},
    )
    session, events = await open_session(spec, llm)
    try:
        # Direct session.prompt rejects invalid images with SessionError.
        with pytest.raises(SessionError, match="invalid prompt images"):
            session.prompt("bad", images=[{"data": _TINY_B64, "mime_type": "image/bmp"}])

        mark = len(events.events)
        session.prompt("First", images=[{"data": _TINY_B64, "mime_type": "image/png"}])
        await events.wait_ended(start=mark)
        mark = len(events.events)
        session.prompt("Second", images=[{"data": _SECOND_B64, "mime_type": "image/jpeg"}])
        await events.wait_ended(start=mark)
        # Explicit retention={"__user__": 2} keeps both turns' images in memory.
        assert _count_wire_images(llm.requests[1]) == 2
    finally:
        await session.close()


async def test_subprocess_runtime_serializes_prompt_images_over_wire() -> None:
    sent_payloads: list[dict[str, Any]] = []

    class _FakeWriter:
        def send(self, message: dict[str, Any]) -> None:
            sent_payloads.append(message)

    events = Recorder()
    runtime = SubprocessRuntime(events, NoHost())
    runtime._writer = _FakeWriter()  # type: ignore[assignment]
    await runtime.prompt(
        "s1",
        "Check image",
        opening=True,
        human=False,
        serial=9,
        images=[{"data": _TINY_B64, "mime_type": "image/png"}],
    )
    assert len(sent_payloads) == 1
    parsed = protocol.parse_command(json.loads(json.dumps(sent_payloads[0])))
    assert isinstance(parsed, PromptCommand)
    assert parsed.session_id == "s1" and parsed.serial == 9 and parsed.human is False
    assert len(parsed.images) == 1
    assert parsed.images[0].data == _TINY_B64 and parsed.images[0].mime_type == "image/png"


# ---------------------------------------------------------------------------
# 3. Bounded dialogue turn limits (max_turns, max_output_tokens, short timeout)
# ---------------------------------------------------------------------------


async def test_dialogue_turn_respects_max_turns_output_tokens_and_short_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import config.nekopower_settings as np_settings

    # 1) max_output_tokens in 256..600 passes through output_allowance unchanged.
    assert output_allowance(128_000, 300) == 300
    assert output_allowance(128_000, 600) == 600

    # 2) RuntimeLimits(max_turns=3) bounds tool-calling dialogue runs to <= 3 requests.
    loop_llm = ScriptedLLM(
        [
            [call("todo_write", {"todos": [{"content": "a", "status": "pending"}]}, "c1"), finish("tool_calls")],
            [call("todo_write", {"todos": [{"content": "b", "status": "pending"}]}, "c2"), finish("tool_calls")],
            [call("todo_write", {"todos": [{"content": "c", "status": "pending"}]}, "c3"), finish("tool_calls")],
            [say("never reached"), finish()],
        ]
    )
    spec = make_spec(
        tmp_path,
        session_id="bounded",
        prompt_profile="dialogue",
        model=ModelConfig(model="fake-model", api_key="k", max_output_tokens=300, request_timeout_seconds=25.0),
        limits=RuntimeLimits(max_turns=3),
    )
    session, events = await open_session(spec, loop_llm)
    try:
        session.prompt("Bounded turn")
        await events.wait_ended()
        assert len(loop_llm.requests) == 3
    finally:
        await session.close()

    # 3) Short request_timeout_seconds (< 90s global idle watchdog) is enforced directly.
    monkeypatch.setattr(np_settings, "TASK_AGENT_STREAM_IDLE_TIMEOUT_SECONDS", 90.0)
    monkeypatch.setattr(np_settings, "TASK_AGENT_STREAM_MAX_RETRIES", 0)

    async def hang() -> None:
        await until_cut_off()

    slow_llm = ScriptedLLM([[hang, say("too late"), finish()]])

    async def slow_factory() -> ScriptedLLM:
        return slow_llm

    provider = LLMClientProvider(
        ModelConfig(model="fake-model", api_key="k", max_output_tokens=300, request_timeout_seconds=0.15),
        client_factory=slow_factory,
    )
    started = asyncio.get_running_loop().time()
    stream_events = [
        ev
        async for ev in provider.stream_response(
            model="fake-model",
            system="s",
            messages=[UserMessage(content="hi")],
            tools=[],
        )
    ]
    elapsed = asyncio.get_running_loop().time() - started
    assert elapsed < 2.0
    assert stream_events[-1].type == "error"


def test_runtime_package_exports_prompt_image_and_profile() -> None:
    assert PromptImage is protocol.PromptImage
    assert PromptProfile == protocol.PromptProfile


async def test_multi_step_tool_turn_keeps_inbound_image_live_while_transcript_stays_sanitized(
    tmp_path: Path,
) -> None:
    llm = ScriptedLLM(
        [
            [call("todo_write", {"todos": [{"content": "note", "status": "pending"}]}, "c1"), finish("tool_calls")],
            [say("Checked and saw the image."), finish()],
        ]
    )
    spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        model=ModelConfig(model="vision-model", api_key="k", supports_images=True),
        limits=RuntimeLimits(max_turns=3),
    )
    session, events = await open_session(spec, llm)
    try:
        session.prompt("Inspect and note", images=[{"data": _TINY_B64, "mime_type": "image/png"}])
        ended = await events.wait_ended()
        assert ended["reason"] == "completed" and ended["text"] == "Checked and saw the image."
        # Both requests in the same turn see the live image.
        assert [_count_wire_images(req) for req in llm.requests] == [1, 1]
    finally:
        await session.close()

    raw_jsonl = (Path(spec.session_dir) / TRANSCRIPT_FILE).read_text(encoding="utf-8")
    assert _TINY_B64 not in raw_jsonl
    assert "Inbound image omitted from persisted transcript" in raw_jsonl


async def test_runtime_core_emits_error_event_for_invalid_direct_prompt_images(tmp_path: Path) -> None:
    events = Recorder()

    async def opener(spec: TaskAgentSpec, host: Any, emit: Any) -> TaskAgentSession:
        llm = ScriptedLLM([[say("ok"), finish()]])

        async def factory() -> ScriptedLLM:
            return llm

        return await TaskAgentSession.open(spec, host, emit, model=LLMClientProvider(spec.model, client_factory=factory))

    runtime = InProcessRuntime(events, NoHost(), open_session=opener)
    spec = make_spec(tmp_path, prompt_profile="dialogue")
    try:
        await runtime.start(spec)
        runtime.core.prompt(
            spec.session_id,
            "bad image direct",
            serial=42,
            images=[{"data": _TINY_B64, "mime_type": "image/bmp"}],
        )
        errors = events.of("error")
        assert len(errors) == 1
        assert errors[0]["command"] == "prompt"
        assert errors[0]["serial"] == 42
        assert "invalid prompt images" in errors[0]["message"]
    finally:
        await runtime.shutdown()


async def test_oversized_multimodal_user_text_spills_while_preserving_image(tmp_path: Path) -> None:
    llm = ScriptedLLM([[say("Handled spilled multimodal input."), finish()]])
    spec = make_spec(
        tmp_path,
        prompt_profile="dialogue",
        model=ModelConfig(
            model="vision-model",
            api_key="k",
            context_window=8_000,
            max_output_tokens=400,
            supports_images=True,
        ),
    )
    session, events = await open_session(spec, llm)
    try:
        huge_text = "HEAD " + " ".join(f"word{i}" for i in range(4_500)) + " TAIL"
        session.prompt(huge_text, images=[{"data": _TINY_B64, "mime_type": "image/png"}])
        ended = await events.wait_ended()
        assert ended["reason"] == "completed"
        assert len(llm.requests) == 1
        assert _count_wire_images(llm.requests[0]) == 1
        wire_user = _user_wire_messages(llm.requests[0])[-1]
        assert isinstance(wire_user["content"], list)
        assert "Full original text stored at:" in wire_user["content"][0]["text"]
    finally:
        await session.close()


async def test_runtime_prompt_converts_invalid_images_to_error_event_preserving_serial(tmp_path: Path) -> None:
    """InProcessRuntime.prompt and SubprocessRuntime.prompt must emit ErrorEvent instead of raising ValidationError."""
    # 1. InProcessRuntime.prompt
    llm = ScriptedLLM([[say("unused"), finish()]])
    inproc_events = Recorder()

    async def _opener(spec: TaskAgentSpec, host: Any, on_event: Any) -> TaskAgentSession:
        async def _factory() -> ScriptedLLM:
            return llm

        provider = LLMClientProvider(spec.model, client_factory=_factory)
        return await TaskAgentSession.open(spec, host, on_event, model=provider)

    inproc_dir = tmp_path / "inproc"
    inproc_dir.mkdir(parents=True, exist_ok=True)
    inproc = InProcessRuntime(inproc_events, NoHost(), open_session=_opener)
    spec = make_spec(inproc_dir, session_id="s-inproc", prompt_profile="dialogue")
    try:
        await inproc.start(spec)
        await inproc_events.wait_for(lambda event: event.get("type") == "started")
        await inproc.prompt(
            "s-inproc",
            "bad image payload",
            serial=77,
            images=[{"data": "not!valid!base64", "mime_type": "image/png"}],
        )
        errs = inproc_events.of("error")
        assert len(errs) == 1
        assert errs[0]["command"] == "prompt"
        assert errs[0]["serial"] == 77
        assert errs[0]["session_id"] == "s-inproc"
    finally:
        await inproc.shutdown()

    # 2. SubprocessRuntime.prompt (validation rejects before touching subprocess transport)
    sub_events = Recorder()
    sub = SubprocessRuntime(sub_events, NoHost())
    try:
        await sub.prompt(
            "s-sub",
            "too many images",
            serial=88,
            images=[{"data": _TINY_B64, "mime_type": "image/png"}] * (PROMPT_IMAGE_MAX_COUNT + 1),
        )
        sub_errs = sub_events.of("error")
        assert len(sub_errs) == 1
        assert sub_errs[0]["command"] == "prompt"
        assert sub_errs[0]["serial"] == 88
        assert sub_errs[0]["session_id"] == "s-sub"
    finally:
        await sub.shutdown()

