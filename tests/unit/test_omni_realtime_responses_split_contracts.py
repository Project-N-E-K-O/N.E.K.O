# -*- coding: utf-8 -*-
"""Facade, late-binding, isolation, and symmetry contract tests for _responses split."""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config import MAX_MULTIMODAL_TURN_IMAGES
from main_logic.omni_realtime_client import (
    OmniRealtimeClient,
    RealtimeImagePayloadTooLargeError,
    _protocol_capabilities,
    _response_arbiter,
    _responses,
    _responses_external_turns,
    _responses_gemini_quarantine,
    _responses_proactive_ephemeral,
    _responses_proactive_inject,
    _shared,
    _transport_contract,
)
from main_logic.proactive_delivery import (
    TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
    fit_images_to_turn_budget,
)


_REPO_ROOT = Path(__file__).resolve().parents[2]
_PKG_DIR = _REPO_ROOT / "main_logic" / "omni_realtime_client"
_TESTS_DIR = _REPO_ROOT / "tests"

_RESPONSES_MIXIN_FILES = (
    "_responses_external_turns.py",
    "_responses_gemini_quarantine.py",
    "_responses_proactive_inject.py",
    "_responses_proactive_ephemeral.py",
)

_RESPONSES_LATE_BOUND_SYMBOLS = frozenset(
    {
        "asyncio",
        "base64",
        "json",
        "logger",
        "time",
        "uuid",
        "new_client_item_id",
        "OMNI_WS_FRAME_LIMIT_BYTES",
        "MAX_MULTIMODAL_TURN_IMAGES",
        "TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES",
        "fit_images_to_turn_budget",
        "GEMINI_TURN_IMAGE_MIME",
        "_IMAGE_ANALYSIS_PENDING_DESCRIPTION",
        "_PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS",
        "_PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS",
        "_GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS",
        "_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS",
        "_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL",
        "_proactive_text_instruction",
        "MultimodalTurnDelivery",
        "VisualDeliveryMode",
    }
)

_RESPONSES_FORBIDDEN_IMPORTS = frozenset(
    {
        "_shared",
        "_transport",
        "_transport_ingress",
        "_transport_media",
        "_transport_lifecycle",
        "_client",
        "_gemini_support",
        "websockets",
        "soxr",
        "numpy",
        "google",
    }
)

_EXPECTED_RESPONSE_MIXIN_METHODS = frozenset(
    {
        "get_conversation_turn_type",
        "_ensure_response_arbiter",
        "_ensure_prime_context_lock",
        "prime_context",
        "create_response",
        "submit_external_text_turn",
        "get_multimodal_turn_delivery",
        "supports_separate_passive_swap_prime",
        "supports_async_native_image_rejection",
        "uses_websocket_native_image_delivery",
        "uses_response_arbiter",
        "bind_external_turn_pause_guard",
        "clear_external_turn_pause_guard",
        "_decode_multimodal_turn_image",
        "_normalize_multimodal_turn_images",
        "submit_multimodal_turn",
        "_delivered_multimodal_frames",
        "_schedule_turn_frame_publish",
        "_publish_turn_frames_task",
        "_publish_turn_frames",
        "_cancel_gemini_proactive_submit",
        "prepare_external_voice_turn",
        "_consume_cancelled_terminal",
        "_settle_gemini_external_turn",
        "_start_gemini_external_submit_quarantine",
        "_quarantine_gemini_external_submit",
        "_await_gemini_external_quarantine",
        "_await_gemini_proactive_quarantine",
        "abandon_external_voice_turn",
        "_submit_external_gemini_turn",
        "_gemini_delivered_frames",
        "submit_external_voice_turn",
        "is_active_response",
        "_response_reserved",
        "_live_reply_expects_terminal",
        "live_reply_pending",
        "_note_live_result_sent",
        "inject_text_and_request_response",
        "_settle_tools_before_gemini_proactive",
        "_abandon_tool_calls_for_gemini_proactive",
        "_settle_gemini_proactive_inject",
        "_expire_gemini_proactive_outcome",
        "_interrupt_and_quarantine_gemini_proactive_outcome",
        "_expire_inject_rejection_handler",
        "_looks_like_response_conflict",
        "_route_inject_rejection",
        "prompt_ephemeral",
        "cancel_for_audio_takeover",
        "cancel_response",
        "_cancel_response_gemini",
        "_cancel_response_websocket",
    }
)

_DUMMY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsL"
    "DBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/"
    "2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QA"
    "HwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAFBABAAAAAAAAAAAAAA"
    "AAAAAACf/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AE0A/9k="
)


def _annotation_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        roots: list[ast.AST] = []
        if isinstance(node, ast.arg) and node.annotation is not None:
            roots.append(node.annotation)
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.returns is not None
        ):
            roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            roots.append(node.annotation)
        for root in roots:
            for sub in ast.walk(root):
                ids.add(id(sub))
    return ids


def _harvest_patched_responses_symbols() -> set[str]:
    """AST-harvest every attribute name patched on _responses across tests/."""
    patched: set[str] = set()
    prefix = "main_logic.omni_realtime_client._responses."
    for path in sorted(_TESTS_DIR.rglob("*.py")):
        raw = path.read_bytes()
        if b"_responses" not in raw:
            continue
        try:
            tree = ast.parse(raw, filename=str(path))
        except (SyntaxError, ValueError):
            continue

        # Collect variable aliases bound to the _responses module in this file.
        module_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "main_logic.omni_realtime_client._responses":
                        module_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module == "main_logic.omni_realtime_client":
                    for alias in node.names:
                        if alias.name == "_responses":
                            module_aliases.add(alias.asname or alias.name)

        for node in ast.walk(tree):
            # String targets: monkeypatch.setattr("..._responses.SYM", ...) or patch("..._responses.SYM", ...)
            if isinstance(node, ast.Call):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(
                    node.args[0].value, str
                ):
                    target = node.args[0].value
                    if target.startswith(prefix):
                        sym = target[len(prefix) :].split(".", 1)[0]
                        if sym:
                            patched.add(sym)
                # Object form: monkeypatch.setattr(alias, "SYM", ...) / patch.object(alias, "SYM", ...)
                func = node.func
                func_name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else func.id
                    if isinstance(func, ast.Name)
                    else ""
                )
                if func_name in {"setattr", "delattr", "object"} and len(node.args) >= 2:
                    receiver = node.args[0]
                    attr_arg = node.args[1]
                    if (
                        isinstance(receiver, ast.Name)
                        and receiver.id in module_aliases
                        and isinstance(attr_arg, ast.Constant)
                        and isinstance(attr_arg.value, str)
                    ):
                        patched.add(attr_arg.value)
                    elif (
                        isinstance(receiver, ast.Attribute)
                        and isinstance(receiver.value, ast.Name)
                        and receiver.value.id in module_aliases
                    ):
                        # e.g. monkeypatch.setattr(responses_module.asyncio, "wait_for", ...)
                        patched.add(receiver.attr)
                elif func_name == "multiple" and node.args:
                    receiver = node.args[0]
                    if isinstance(receiver, ast.Name) and receiver.id in module_aliases:
                        for kw in node.keywords:
                            if kw.arg:
                                patched.add(kw.arg)
            # Direct attribute writes: responses_module.SYM = ...
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (
                        isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id in module_aliases
                    ):
                        patched.add(tgt.attr)
    return patched


@pytest.mark.unit
def test_responses_facade_and_package_identity_exports():
    assert issubclass(OmniRealtimeClient, _responses._ResponseMixin)
    for mixin_cls in (
        _responses_external_turns._ResponseExternalTurnsMixin,
        _responses_gemini_quarantine._ResponseGeminiQuarantineMixin,
        _responses_proactive_inject._ResponseProactiveInjectMixin,
        _responses_proactive_ephemeral._ResponseProactiveEphemeralMixin,
    ):
        assert issubclass(_responses._ResponseMixin, mixin_cls)
        assert issubclass(OmniRealtimeClient, mixin_cls)

    assert (
        _responses._GEMINI_PROACTIVE_TASK_UNSET
        is _responses_gemini_quarantine._GEMINI_PROACTIVE_TASK_UNSET
    )
    assert _responses.asyncio is asyncio
    assert _responses.base64 is base64
    assert _responses.json is json
    assert _responses.time is time
    assert _responses.uuid is uuid
    assert _responses.logger is _shared.logger
    assert _responses.new_client_item_id is _shared.new_client_item_id
    assert (
        _responses.response_arbiter_fail_open_enabled
        is _shared.response_arbiter_fail_open_enabled
    )
    assert _responses.OMNI_WS_FRAME_LIMIT_BYTES == _shared.OMNI_WS_FRAME_LIMIT_BYTES
    assert _responses.GEMINI_TURN_IMAGE_MIME == _shared.GEMINI_TURN_IMAGE_MIME
    assert (
        _responses._IMAGE_ANALYSIS_PENDING_DESCRIPTION
        == _shared._IMAGE_ANALYSIS_PENDING_DESCRIPTION
    )
    assert _responses.VisualDeliveryMode is _shared.VisualDeliveryMode
    assert _responses.MAX_MULTIMODAL_TURN_IMAGES == MAX_MULTIMODAL_TURN_IMAGES
    assert (
        _responses.TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES
        == TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES
    )
    assert _responses.fit_images_to_turn_budget is fit_images_to_turn_budget
    assert _responses.RealtimeResponseArbiter is _response_arbiter.RealtimeResponseArbiter
    assert _responses.ResponseTicket is _response_arbiter.ResponseTicket
    assert (
        _responses.MultimodalTurnDelivery
        is _protocol_capabilities.MultimodalTurnDelivery
    )
    assert (
        _responses.STRICT_REALTIME_PROTOCOL_CAPABILITIES
        is _protocol_capabilities.STRICT_REALTIME_PROTOCOL_CAPABILITIES
    )
    assert (
        _responses.resolve_realtime_transport_adapter
        is _transport_contract.resolve_realtime_transport_adapter
    )
    assert callable(_responses._proactive_text_instruction)

    for method_name in _EXPECTED_RESPONSE_MIXIN_METHODS:
        assert hasattr(_responses._ResponseMixin, method_name), (
            f"_ResponseMixin missing expected method {method_name}"
        )
        assert hasattr(OmniRealtimeClient, method_name), (
            f"OmniRealtimeClient missing expected method {method_name}"
        )


@pytest.mark.unit
def test_responses_mixins_have_disjoint_methods_and_stay_isolated():
    classes = (
        _responses_external_turns._ResponseExternalTurnsMixin,
        _responses_gemini_quarantine._ResponseGeminiQuarantineMixin,
        _responses_proactive_inject._ResponseProactiveInjectMixin,
        _responses_proactive_ephemeral._ResponseProactiveEphemeralMixin,
        _responses._ResponseMixin,
    )
    owners: dict[str, str] = {}
    duplicates: list[str] = []
    for cls in classes:
        for name, value in cls.__dict__.items():
            if name.startswith("__") and name.endswith("__"):
                continue
            assert callable(value) or isinstance(
                value, (property, staticmethod, classmethod)
            ), f"{cls.__name__}.{name} must be a method/descriptor, not class state"
            if name in owners:
                duplicates.append(f"{name} ({owners[name]} vs {cls.__name__})")
            else:
                owners[name] = cls.__name__
    assert duplicates == [], f"Duplicate method definitions across mixins: {duplicates}"
    assert set(owners) == _EXPECTED_RESPONSE_MIXIN_METHODS

    response_files = [
        _PKG_DIR / "_responses.py",
        *sorted(_PKG_DIR.glob("_responses_*.py")),
    ]
    assert [p.name for p in response_files] == [
        "_responses.py",
        *sorted(_RESPONSES_MIXIN_FILES),
    ]

    for filename in _RESPONSES_MIXIN_FILES:
        path = _PKG_DIR / filename
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    root = alias.name.split(".")[0]
                    assert root not in _RESPONSES_FORBIDDEN_IMPORTS, (
                        f"{filename}:{stmt.lineno} must not import {alias.name} at top level"
                    )
            elif isinstance(stmt, ast.ImportFrom):
                root = (stmt.module or "").split(".")[0]
                assert root not in _RESPONSES_FORBIDDEN_IMPORTS, (
                    f"{filename}:{stmt.lineno} must not import from {stmt.module} at top level"
                )
                for alias in stmt.names:
                    assert alias.name not in _RESPONSES_FORBIDDEN_IMPORTS, (
                        f"{filename}:{stmt.lineno} must not import {alias.name} at top level"
                    )


@pytest.mark.unit
def test_responses_mixins_read_patchable_symbols_only_via_facade():
    harvested = _harvest_patched_responses_symbols()
    assert harvested, "AST harvester expected to find existing _responses monkeypatches"
    missing_from_contract = harvested - _RESPONSES_LATE_BOUND_SYMBOLS
    assert missing_from_contract == set(), (
        "Tests patch symbols on _responses that are not covered by "
        f"_RESPONSES_LATE_BOUND_SYMBOLS: {sorted(missing_from_contract)}"
    )
    for sym in harvested:
        assert hasattr(_responses, sym), f"_responses facade missing patched symbol {sym!r}"

    violations: list[str] = []
    for filename in _RESPONSES_MIXIN_FILES:
        path = _PKG_DIR / filename
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom):
                if stmt.module == "_responses" or (
                    stmt.level >= 1
                    and stmt.module is None
                    and any(a.name == "_responses" for a in stmt.names)
                ):
                    violations.append(
                        f"{filename}:{stmt.lineno} top-level import of _responses"
                    )
                for alias in stmt.names:
                    if (alias.asname or alias.name) in _RESPONSES_LATE_BOUND_SYMBOLS:
                        violations.append(
                            f"{filename}:{stmt.lineno} top-level import of late-bound symbol {alias.name!r}"
                        )
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if (alias.asname or alias.name) in _RESPONSES_LATE_BOUND_SYMBOLS:
                        violations.append(
                            f"{filename}:{stmt.lineno} top-level import {alias.name!r}"
                        )

        ann_ids = _annotation_node_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id in _RESPONSES_LATE_BOUND_SYMBOLS
                and id(node) not in ann_ids
            ):
                violations.append(
                    f"{filename}:{node.lineno} bare reference to patchable symbol {node.id!r}"
                )
    assert violations == [], "Late-binding contract violations:\n" + "\n".join(violations)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_external_turns_late_binding_sentinels(monkeypatch):
    fake_logger = MagicMock()
    monkeypatch.setattr(_responses, "logger", fake_logger)
    monkeypatch.setattr(_responses, "MAX_MULTIMODAL_TURN_IMAGES", 1)
    monkeypatch.setattr(_responses, "GEMINI_TURN_IMAGE_MIME", "image/x-sentinel")
    monkeypatch.setattr(
        _responses,
        "uuid",
        SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="deadbeef00112233")),
    )
    monkeypatch.setattr(_responses, "new_client_item_id", lambda kind="": "neko_sentinel_item")

    # _normalize_multimodal_turn_images reads MAX_MULTIMODAL_TURN_IMAGES and logger via facade
    staged, raw_bytes = OmniRealtimeClient._normalize_multimodal_turn_images(
        [_DUMMY_JPEG_B64, _DUMMY_JPEG_B64]
    )
    assert len(staged) == 1
    assert len(raw_bytes) == 1
    assert fake_logger.warning.called

    # _gemini_delivered_frames reads GEMINI_TURN_IMAGE_MIME via facade
    client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    encoded = client._gemini_delivered_frames((b"abc",))
    assert encoded == [("image/x-sentinel", base64.b64encode(b"abc").decode("ascii"))]

    # submit_external_text_turn reads uuid and new_client_item_id via facade
    captured_enqueue: dict[str, object] = {}

    async def _fake_enqueue(**kwargs):
        captured_enqueue.update(kwargs)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(None)
        return SimpleNamespace(sent=fut, done=fut)

    client._is_gemini = False
    client.note_user_turn_started = MagicMock()
    client._ensure_response_arbiter = lambda: SimpleNamespace(
        enqueue=_fake_enqueue,
        allow_ticket_while_paused=lambda _t: None,
        resume_dispatch=lambda: None,
        pause_dispatch=lambda _p=None: None,
        cancel_ticket=AsyncMock(),
    )
    await client.submit_external_text_turn("hello", turn_id="t-1")
    item_event = captured_enqueue["events_before_response"][0]
    assert item_event["event_id"] == "event_asr_item_deadbeef00112233"
    assert item_event["item"]["id"] == "neko_sentinel_item"
    assert (
        captured_enqueue["response_event"]["event_id"]
        == "event_asr_response_deadbeef00112233"
    )

    # submit_multimodal_turn (Gemini branch) reads fit_images_to_turn_budget via facade
    fit_called = []

    async def _sentinel_fit(images, budget):
        fit_called.append((len(images), budget))
        return images, None

    monkeypatch.setattr(_responses, "fit_images_to_turn_budget", _sentinel_fit)
    monkeypatch.setattr(_responses, "TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES", 4321)
    gemini_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    gemini_client._is_gemini = True
    gemini_client._realtime_protocol_capabilities = SimpleNamespace(
        multimodal_turn_delivery=_protocol_capabilities.MultimodalTurnDelivery.DIRECT_ATOMIC
    )
    gemini_client.get_host_turn_id = lambda: "speech-g"
    gemini_client._connection_generation = 1
    gemini_client._submit_external_gemini_turn = AsyncMock()
    await gemini_client.submit_multimodal_turn("look", _DUMMY_JPEG_B64, turn_id="t-g")
    assert fit_called == [(1, 4321)]
    assert gemini_client._submit_external_gemini_turn.await_args.kwargs["prepared_input"] == ("speech-g", 1)

    # submit_multimodal_turn (WS branch) reads OMNI_WS_FRAME_LIMIT_BYTES via facade
    monkeypatch.setattr(_responses, "OMNI_WS_FRAME_LIMIT_BYTES", 1)
    ws_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    ws_client._is_gemini = False
    ws_client.ws = object()
    ws_client._fatal_error_occurred = False
    ws_client._realtime_protocol_capabilities = SimpleNamespace(
        multimodal_turn_delivery=_protocol_capabilities.MultimodalTurnDelivery.DIRECT_ATOMIC
    )
    ws_client._try_shrink_image_payload = lambda *_a: None
    with pytest.raises(RealtimeImagePayloadTooLargeError):
        await ws_client.submit_multimodal_turn("look", _DUMMY_JPEG_B64, turn_id="t-ws")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_gemini_quarantine_late_binding_sentinels(monkeypatch):
    fake_logger = MagicMock()
    monkeypatch.setattr(_responses, "logger", fake_logger)
    monkeypatch.setattr(_responses, "time", SimpleNamespace(monotonic=lambda: 999.0))
    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL", "SENTINEL_CLOSE")
    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS", 0.005)

    client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    # _consume_cancelled_terminal reads time.monotonic and logger via facade
    client._gemini_cancelled_terminal_pending = True
    client._gemini_cancelled_terminal_deadline = 100.0
    client._gemini_cancelled_terminal_awaiting_delivery = False
    assert client._consume_cancelled_terminal() is False
    assert fake_logger.debug.called

    # _cancel_gemini_proactive_submit reads _GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL via facade
    cancel_reasons: list[object] = []

    async def _blocker():
        await asyncio.sleep(10.0)

    task = asyncio.create_task(_blocker())
    orig_cancel = task.cancel

    def _spy_cancel(msg=None):
        cancel_reasons.append(msg)
        return orig_cancel(msg)

    task.cancel = _spy_cancel  # type: ignore[method-assign]
    client._gemini_proactive_submit_task = task
    await client._cancel_gemini_proactive_submit(session_closing=True)
    assert cancel_reasons == ["SENTINEL_CLOSE"]

    # _settle_tools_before_gemini_proactive reads _GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS via facade
    pending_tool = asyncio.create_task(_blocker())
    client._tool_tasks = {pending_tool}
    client._TOOL_TASK_CANCEL_TIMEOUT_S = 0.01
    client._TOOL_BATCH_POLL_CEILING_S = 0.05
    client._retired_tool_tasks = set
    client._abandon_tool_calls_for_gemini_proactive = AsyncMock()
    try:
        settled = await client._settle_tools_before_gemini_proactive()
        assert settled is False
        client._abandon_tool_calls_for_gemini_proactive.assert_awaited_once()
        assert fake_logger.warning.called
    finally:
        pending_tool.cancel()
        await asyncio.gather(pending_tool, return_exceptions=True)

    # _interrupt_and_quarantine_gemini_proactive_outcome reads _GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS via facade
    sleep_args: list[float] = []
    real_sleep = asyncio.sleep

    async def _spy_sleep(delay, *args, **kwargs):
        sleep_args.append(delay)
        return await real_sleep(0, *args, **kwargs)

    monkeypatch.setattr(_responses.asyncio, "sleep", _spy_sleep)
    provider_session = SimpleNamespace(send_client_content=AsyncMock())
    client._connection_generation = 1
    client._gemini_session = provider_session
    client._tool_scope_generation = 7
    client._gemini_proactive_outcome = ("tok-1", MagicMock(), MagicMock())
    client._gemini_proactive_outcome_owner = (1, provider_session, "tok-1", None, 7)
    client._close_gemini = AsyncMock()
    await client._interrupt_and_quarantine_gemini_proactive_outcome("tok-1", error_msg="timeout")
    assert 0.005 in sleep_args


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_inject_late_binding_sentinels(monkeypatch):
    fake_logger = MagicMock()
    monkeypatch.setattr(_responses, "logger", fake_logger)
    monkeypatch.setattr(
        _responses,
        "uuid",
        SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="cafe1234")),
    )
    monkeypatch.setattr(_responses, "new_client_item_id", lambda kind="": "neko_inject_sentinel")
    monkeypatch.setattr(_responses, "_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL", "SENTINEL_GEMINI_CLOSE")

    # WebSocket path reads uuid and new_client_item_id via facade
    captured: dict[str, object] = {}

    async def _fake_enqueue(**kwargs):
        captured.update(kwargs)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(None)
        return SimpleNamespace(sent=fut, done=fut)

    ws_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    ws_client._fatal_error_occurred = False
    ws_client._is_gemini = False
    ws_client.ws = object()
    ws_client._inject_rejection_handlers = {}
    ws_client._read_host_turn_id = lambda: "speech-1"
    ws_client._fire_task = lambda coro: (coro.close(), None)[1]
    ws_client._ensure_response_arbiter = lambda: SimpleNamespace(
        enqueue=_fake_enqueue,
        cancel_ticket=AsyncMock(),
    )
    await ws_client.inject_text_and_request_response("proactive ping")
    item_event = captured["events_before_response"][0]
    assert item_event["event_id"] == "event_inject_item_cafe1234"
    assert item_event["item"]["id"] == "neko_inject_sentinel"
    assert captured["response_event"]["event_id"] == "event_inject_resp_cafe1234"

    # _route_inject_rejection logs through facade logger
    ws_client._inject_rejection_handlers = {
        "ev-1": MagicMock(side_effect=RuntimeError("boom"))
    }
    ws_client._route_inject_rejection("ev-1", "failed")
    assert fake_logger.warning.called

    # Gemini path honors patched _GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL without spawning quarantine
    gemini_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    gemini_client._fatal_error_occurred = False
    gemini_client._is_gemini = True
    gemini_client._gemini_session = object()
    gemini_client._gemini_context_manager = None
    gemini_client._connection_generation = 1
    gemini_client._tool_scope_generation = 0
    gemini_client._read_host_turn_id = lambda: "speech-2"
    gemini_client._settle_tools_before_gemini_proactive = AsyncMock(return_value=True)
    gemini_client._fire_task = MagicMock()

    async def _raise_close_cancel(*_args, **_kwargs):
        raise asyncio.CancelledError("SENTINEL_GEMINI_CLOSE")

    gemini_client._gemini_send_user_turn = _raise_close_cancel
    with pytest.raises(asyncio.CancelledError):
        await gemini_client.inject_text_and_request_response(
            "proactive ping",
            on_rejected=lambda _m: None,
        )
    gemini_client._fire_task.assert_not_called()
    assert gemini_client._gemini_proactive_outcome is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_ephemeral_late_binding_sentinels(monkeypatch):
    fake_logger = MagicMock()
    recorded_timeouts: list[float] = []
    prompt_calls: list[tuple[str, bool]] = []

    def _sentinel_instruction(language: str, *, has_vision: bool) -> str:
        prompt_calls.append((language, has_vision))
        return "SENTINEL_PROACTIVE_TEXT"

    async def _spy_wait_for(awaitable, timeout=None):
        recorded_timeouts.append(timeout)
        return await awaitable

    monkeypatch.setattr(_responses, "logger", fake_logger)
    monkeypatch.setattr(_responses, "time", SimpleNamespace(time=lambda: 1000.0))
    monkeypatch.setattr(_responses, "_proactive_text_instruction", _sentinel_instruction)
    monkeypatch.setattr(_responses, "_PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS", 1.234)
    monkeypatch.setattr(_responses.asyncio, "wait_for", _spy_wait_for)

    client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    client._fatal_error_occurred = False
    client._proactive_inject_awaiting_outcome = False
    client._is_gemini = False
    client.ws = object()
    client._ai_recent_activity_time = 0.0
    client._ai_recent_activity_window = 3.0
    client._user_recent_activity_time = 0.0
    client._user_recent_activity_window = 8.0
    client._has_server_vad = False
    client._rnnoise_vad_active = False
    client._latest_image_b64 = None
    client._proactive_image_consumed = True
    client._supports_native_image = True
    client._image_recognized_this_turn = False
    client._visual_delivery_mode = _shared.VisualDeliveryMode.NATIVE
    client._inject_rejection_handlers = {}
    client._tool_scope_generation = 0
    client.is_active_response = lambda: False

    injected_texts: list[str] = []

    async def _fake_inject(text, **kwargs):
        injected_texts.append(text)
        kwargs["on_completed"]()
        return None

    client.inject_text_and_request_response = _fake_inject

    delivered = await client.prompt_ephemeral("", language="en")
    assert delivered is True
    assert prompt_calls == [("en", False)]
    assert injected_texts == ["SENTINEL_PROACTIVE_TEXT"]
    assert recorded_timeouts == [1.234]
    assert fake_logger.info.called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_provider_dispatch_symmetry_between_websocket_and_gemini():
    ws_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    ws_client._is_gemini = False
    ws_client.submit_external_text_turn = AsyncMock()
    ws_client._submit_external_gemini_turn = AsyncMock()
    ws_client._cancel_response_websocket = AsyncMock()
    ws_client._cancel_response_gemini = AsyncMock()

    await ws_client.submit_external_voice_turn("hi", turn_id="t-ws")
    ws_client.submit_external_text_turn.assert_awaited_once_with("hi", turn_id="t-ws")
    ws_client._submit_external_gemini_turn.assert_not_awaited()

    await ws_client.cancel_response(wait=False, timeout=2.0)
    ws_client._cancel_response_websocket.assert_awaited_once()
    ws_client._cancel_response_gemini.assert_not_awaited()

    gemini_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    gemini_client._is_gemini = True
    gemini_client.submit_external_text_turn = AsyncMock()
    gemini_client._submit_external_gemini_turn = AsyncMock()
    gemini_client._cancel_response_websocket = AsyncMock()
    gemini_client._cancel_response_gemini = AsyncMock()

    await gemini_client.submit_external_voice_turn("hi", turn_id="t-gem")
    gemini_client._submit_external_gemini_turn.assert_awaited_once_with("hi")
    gemini_client.submit_external_text_turn.assert_not_awaited()

    await gemini_client.cancel_response(wait=False, timeout=2.0)
    gemini_client._cancel_response_gemini.assert_awaited_once()
    gemini_client._cancel_response_websocket.assert_not_awaited()
