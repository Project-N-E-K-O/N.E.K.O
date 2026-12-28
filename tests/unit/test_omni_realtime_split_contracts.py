# -*- coding: utf-8 -*-
"""Facade, late-binding, and dual-transport contract tests for omni_realtime_client."""

from __future__ import annotations

import ast
import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import main_logic.omni_realtime_client as omni_pkg
from main_logic.omni_realtime_client._transport_contract import (
    GEMINI_LIVE_TRANSPORT_ADAPTER,
    GEMINI_LIVE_TRANSPORT_CAPABILITIES,
    WEBSOCKET_TRANSPORT_ADAPTER,
    WEBSOCKET_TRANSPORT_CAPABILITIES,
    RealtimeTransportAdapter,
    RealtimeTransportCapabilities,
    RealtimeTransportKind,
    resolve_realtime_transport_adapter,
)

from tests.support.cut_off_work import until_cut_off

OmniRealtimeClient = omni_pkg.OmniRealtimeClient
_arbiter_dispatch = omni_pkg._arbiter_dispatch
_arbiter_events = omni_pkg._arbiter_events
_arbiter_recovery = omni_pkg._arbiter_recovery
_arbiter_tracing = omni_pkg._arbiter_tracing
_arbiter_types = omni_pkg._arbiter_types
_response_arbiter = omni_pkg._response_arbiter

_PKG_DIR = Path("main_logic/omni_realtime_client")
_ARBITER_MIXIN_FILES = (
    "_arbiter_tracing.py",
    "_arbiter_events.py",
    "_arbiter_recovery.py",
    "_arbiter_dispatch.py",
)
_ARBITER_LATE_BOUND_SYMBOLS = frozenset(
    {
        "asyncio",
        "logger",
        "time",
        "uuid",
        "_TRACE_CONTENT_KEY_LIMIT",
        "_ACKNOWLEDGED_ITEM_ID_LIMIT",
        "_SEEN_RESPONSE_ID_LIMIT",
        "_SERVER_RESPONSE_ID_LIMIT",
        "_SERVER_VAD_RESPONSE_STARTED_TIMEOUT",
        "_STUCK_RELEASE_NOTIFY_TIMEOUT",
        "_WAIT_MARGIN_REPORT_FRACTION",
        "_DISPATCH_WAIT_REPORT_SECONDS",
        "_ITEM_DELETE_CONFIRM_TIMEOUT",
    }
)
_ARBITER_FORBIDDEN_IMPORTS = frozenset(
    {
        "_shared",
        "_transport",
        "_transport_ingress",
        "_transport_media",
        "_transport_lifecycle",
        "_client",
        "websockets",
        "soxr",
        "numpy",
    }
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


@pytest.mark.unit
def test_package_and_arbiter_facade_identity_exports():
    client_mod = importlib.import_module("main_logic.omni_realtime_client._client")
    assert omni_pkg.OmniRealtimeClient is client_mod.OmniRealtimeClient
    assert omni_pkg.RealtimeTransportKind is RealtimeTransportKind
    assert omni_pkg.RealtimeTransportCapabilities is RealtimeTransportCapabilities

    for symbol in (
        "ResponseAdmissionRejected",
        "ResponseDispatchResult",
        "ResponseTicket",
        "_AdoptionEvidence",
        "_ItemDeleteWaiter",
        "_QueuedResponse",
        "_TurnPreparationToken",
        "_retrieve_exception",
    ):
        assert getattr(_response_arbiter, symbol) is getattr(_arbiter_types, symbol), (
            f"Facade re-export drift for {symbol}"
        )


@pytest.mark.unit
def test_arbiter_mixins_have_disjoint_methods_and_stay_isolated():
    classes = (
        _arbiter_tracing._ArbiterTracingMixin,
        _arbiter_events._ArbiterEventMixin,
        _arbiter_recovery._ArbiterRecoveryMixin,
        _arbiter_dispatch._ArbiterDispatchMixin,
        _response_arbiter.RealtimeResponseArbiter,
    )
    owners: dict[str, str] = {}
    duplicates: list[str] = []
    for cls in classes:
        for name, value in cls.__dict__.items():
            if name.startswith("__") and name.endswith("__") and name != "__init__":
                continue
            if callable(value) or isinstance(value, (property, staticmethod, classmethod)):
                if name in owners:
                    duplicates.append(f"{name} ({owners[name]} vs {cls.__name__})")
                else:
                    owners[name] = cls.__name__
    assert duplicates == [], f"Duplicate arbiter method definitions across mixins: {duplicates}"

    arbiter_files = [
        _PKG_DIR / "_response_arbiter.py",
        *sorted(_PKG_DIR.glob("_arbiter_*.py")),
    ]
    assert len(arbiter_files) == 6
    for path in arbiter_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in _ARBITER_FORBIDDEN_IMPORTS, (
                        f"{path.name} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
                assert root not in _ARBITER_FORBIDDEN_IMPORTS, (
                    f"{path.name} must not import from {node.module}"
                )
                for alias in node.names:
                    assert alias.name not in _ARBITER_FORBIDDEN_IMPORTS, (
                        f"{path.name} must not import {alias.name}"
                    )


@pytest.mark.unit
def test_arbiter_mixins_read_patchable_symbols_only_via_facade():
    violations: list[str] = []
    for filename in _ARBITER_MIXIN_FILES:
        path = _PKG_DIR / filename
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # Module top-level must not bind symbols from _response_arbiter.
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == "_response_arbiter":
                violations.append(f"{filename}:{stmt.lineno} top-level import from _response_arbiter")
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    if alias.name in _ARBITER_LATE_BOUND_SYMBOLS:
                        violations.append(f"{filename}:{stmt.lineno} top-level import {alias.name}")

        ann_ids = _annotation_node_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id in _ARBITER_LATE_BOUND_SYMBOLS
                and id(node) not in ann_ids
            ):
                violations.append(
                    f"{filename}:{node.lineno} bare reference to patchable symbol {node.id!r}"
                )
    assert violations == [], f"Late-binding contract violations:\n" + "\n".join(violations)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arbiter_late_binding_server_vad_timeout_and_logger_sentinels(monkeypatch):
    fake_logger = MagicMock()
    monkeypatch.setattr(_response_arbiter, "logger", fake_logger)
    monkeypatch.setattr(_response_arbiter, "_SERVER_VAD_RESPONSE_STARTED_TIMEOUT", 0.01)

    arbiter = _response_arbiter.RealtimeResponseArbiter(
        AsyncMock(),
        trace=True,
    )
    arbiter.notify_server_vad_response_pending()
    arbiter.arm_server_vad_response_pending_timeout()
    assert arbiter.server_vad_response_pending is True

    await asyncio.sleep(0.05)

    assert arbiter.server_vad_response_pending is False
    # Event expiry warning goes through _arbiter_facade.logger on _arbiter_events.py.
    assert fake_logger.warning.called
    # Tracing helper goes through _arbiter_facade.logger on _arbiter_tracing.py.
    arbiter._trace_decision("probe", {"ok": True})
    assert fake_logger.info.called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arbiter_late_binding_stuck_release_timeout_and_wait_for(monkeypatch):
    recorded_timeouts: list[float | None] = []
    real_wait_for = asyncio.wait_for

    async def _spy_wait_for(awaitable, timeout):
        recorded_timeouts.append(timeout)
        return await real_wait_for(awaitable, timeout)

    fake_logger = MagicMock()
    monkeypatch.setattr(_response_arbiter, "logger", fake_logger)
    monkeypatch.setattr(_response_arbiter, "_STUCK_RELEASE_NOTIFY_TIMEOUT", 0.02)
    monkeypatch.setattr(_response_arbiter.asyncio, "wait_for", _spy_wait_for)

    release_started = asyncio.Event()

    async def _slow_release(_reason: str, _response_id: str | None) -> None:
        release_started.set()
        await until_cut_off()

    arbiter = _response_arbiter.RealtimeResponseArbiter(
        AsyncMock(),
        fail_open=True,
        on_stuck_release=_slow_release,
    )
    loop = asyncio.get_running_loop()
    ticket = _arbiter_types.ResponseTicket(
        sent=loop.create_future(),
        started=loop.create_future(),
        done=loop.create_future(),
    )
    owner = _arbiter_types._QueuedResponse(
        priority=0,
        sequence=1,
        source="external_asr",
        events_before_response=(),
        response_event={"type": "response.create"},
        event_sender=None,
        ack_expected=False,
        expected_item_id=None,
        expected_item_role=None,
        item_ack_timeout=1.0,
        response_started_timeout=1.0,
        response_done_timeout=1.0,
        cancel_timeout=1.0,
        ticket=ticket,
    )
    arbiter._response_owner = owner
    await arbiter._release_stuck_lifecycle("sentinel-stuck")

    assert release_started.is_set()
    assert 0.02 in recorded_timeouts
    assert fake_logger.warning.called


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arbiter_late_binding_item_delete_confirm_timeout(monkeypatch):
    recorded_wait_timeouts: list[float | None] = []
    real_wait = asyncio.wait

    async def _spy_wait(fs, *, timeout=None, **kwargs):
        recorded_wait_timeouts.append(timeout)
        return await real_wait(fs, timeout=timeout, **kwargs)

    # Use >= 0.08s so Windows 15.6ms timer granularity cannot exhaust the budget before asyncio.wait.
    monkeypatch.setattr(_response_arbiter, "_ITEM_DELETE_CONFIRM_TIMEOUT", 0.08)
    monkeypatch.setattr(_response_arbiter.asyncio, "wait", _spy_wait)

    arbiter = _response_arbiter.RealtimeResponseArbiter(AsyncMock())
    loop = asyncio.get_running_loop()
    ticket = _arbiter_types.ResponseTicket(
        sent=loop.create_future(),
        started=loop.create_future(),
        done=loop.create_future(),
    )
    owner = _arbiter_types._QueuedResponse(
        priority=0,
        sequence=1,
        source="external_asr",
        events_before_response=(),
        response_event={"type": "response.create"},
        event_sender=None,
        ack_expected=False,
        expected_item_id="item-sentinel",
        expected_item_role="user",
        item_ack_timeout=1.0,
        response_started_timeout=1.0,
        response_done_timeout=1.0,
        cancel_timeout=1.0,
        ticket=ticket,
        item_committed=True,
        committed_item_ids=["item-sentinel"],
    )
    with pytest.raises(RuntimeError, match="confirmation timed out"):
        await arbiter._delete_committed_item(owner)

    assert len(recorded_wait_timeouts) == 1
    assert recorded_wait_timeouts[0] is not None
    assert 0.0 < recorded_wait_timeouts[0] <= 0.08 + 1e-6


@pytest.mark.unit
def test_arbiter_late_binding_trace_facade_bindings(monkeypatch):
    import json

    recorded: list[tuple[str, str, str]] = []
    fake_logger = SimpleNamespace(
        info=lambda fmt, prefix, payload: recorded.append((fmt, prefix, payload))
    )
    monkeypatch.setattr(_response_arbiter, "logger", fake_logger)
    monkeypatch.setattr(_response_arbiter, "trace_now", lambda: 123.456)
    monkeypatch.setattr(_response_arbiter, "ARBITER_TRACE_PREFIX", "[custom-trace] ")
    monkeypatch.setattr(
        _response_arbiter,
        "trace_json",
        lambda rec: json.dumps(rec, sort_keys=True),
    )

    arbiter = _response_arbiter.RealtimeResponseArbiter(AsyncMock(), trace=True)
    arbiter._trace_decision("probe", {"k": "v"})

    assert len(recorded) == 1
    fmt, prefix, payload = recorded[0]
    assert fmt == "%s%s"
    assert prefix == "[custom-trace] "
    parsed = json.loads(payload)
    assert parsed["t"] == 123.456
    assert parsed["decision"] == "probe"
    assert parsed["k"] == "v"


@pytest.mark.unit
def test_dual_transport_adapters_satisfy_protocol_and_dynamic_capabilities():
    assert isinstance(WEBSOCKET_TRANSPORT_ADAPTER, RealtimeTransportAdapter)
    assert isinstance(GEMINI_LIVE_TRANSPORT_ADAPTER, RealtimeTransportAdapter)
    assert WEBSOCKET_TRANSPORT_ADAPTER.kind is RealtimeTransportKind.WEBSOCKET
    assert GEMINI_LIVE_TRANSPORT_ADAPTER.kind is RealtimeTransportKind.GEMINI_LIVE
    assert WEBSOCKET_TRANSPORT_ADAPTER.capabilities == WEBSOCKET_TRANSPORT_CAPABILITIES
    assert GEMINI_LIVE_TRANSPORT_ADAPTER.capabilities == GEMINI_LIVE_TRANSPORT_CAPABILITIES

    # Bare __new__ double without __init__ resolves cleanly and tracks live _is_gemini toggles.
    client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    client._is_gemini = False
    client._response_arbiter = object()

    assert resolve_realtime_transport_adapter(client) is WEBSOCKET_TRANSPORT_ADAPTER
    assert client._realtime_transport() is WEBSOCKET_TRANSPORT_ADAPTER
    assert client.supports_separate_passive_swap_prime() is True
    assert client.supports_async_native_image_rejection() is True
    assert client.uses_response_arbiter() is True

    client._is_gemini = True
    assert resolve_realtime_transport_adapter(client) is GEMINI_LIVE_TRANSPORT_ADAPTER
    assert client._realtime_transport() is GEMINI_LIVE_TRANSPORT_ADAPTER
    assert client.supports_separate_passive_swap_prime() is False
    assert client.supports_async_native_image_rejection() is False
    assert client.uses_response_arbiter() is False


@pytest.mark.unit
def test_dual_transport_handles_and_teardown_seizure_symmetry():
    ws_handle = object()
    gemini_session = object()
    gemini_ctx = object()

    ws_client = SimpleNamespace(
        _is_gemini=False,
        ws=ws_handle,
        _gemini_session=gemini_session,
        _gemini_context_manager=gemini_ctx,
    )
    ws_adapter = resolve_realtime_transport_adapter(ws_client)
    assert ws_adapter.live_handle(ws_client) is ws_handle
    assert ws_adapter.is_connected(ws_client) is True
    seized_ws, seized_ctx = ws_adapter.seize_teardown_handles(ws_client)
    assert seized_ws is ws_handle
    assert seized_ctx is None
    assert ws_client.ws is None
    assert ws_adapter.is_connected(ws_client) is False

    gemini_client = SimpleNamespace(
        _is_gemini=True,
        ws=ws_handle,
        _gemini_session=gemini_session,
        _gemini_context_manager=gemini_ctx,
    )
    gemini_adapter = resolve_realtime_transport_adapter(gemini_client)
    assert gemini_adapter.live_handle(gemini_client) is gemini_session
    assert gemini_adapter.is_connected(gemini_client) is True
    seized_ws, seized_ctx = gemini_adapter.seize_teardown_handles(gemini_client)
    assert seized_ws is ws_handle
    assert seized_ctx is gemini_ctx
    assert gemini_client.ws is None
    gemini_client._gemini_session = None
    assert gemini_adapter.is_connected(gemini_client) is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_dual_transport_clear_audio_cancel_response_and_tools_dispatch():
    # WebSocket path
    ws_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    ws_client._is_gemini = False
    ws_client.ws = object()
    ws_client._gemini_session = None
    ws_client._input_route_identity = ("g", "s", "r")
    ws_client._input_route_identity_captured = True
    ws_client._input_route_identity_stream_armed = True
    ws_client._input_route_identity_stream_owner = ("g", "s", "r")
    ws_client.send_event = AsyncMock(return_value=True)
    ws_client._clear_uplink_resampler = MagicMock()
    ws_client.update_session = AsyncMock()
    ws_client._tool_definitions = []
    ws_client.on_tool_call = None
    ws_client._realtime_dialect = "gpt"

    await ws_client.clear_audio_buffer()
    ws_client.send_event.assert_awaited_once_with({"type": "input_audio_buffer.clear"})
    ws_client._clear_uplink_resampler.assert_called_once()

    ws_client.send_event.reset_mock()
    guard = MagicMock(return_value=True)
    await ws_client.cancel_response(send_guard=guard)
    ws_client.send_event.assert_awaited_once_with(
        {"type": "response.cancel"},
        send_guard=guard,
    )

    await ws_client.apply_tools_to_session()
    ws_client.update_session.assert_awaited_once_with({"tools": []})

    # Gemini Live path
    gemini_session = SimpleNamespace(send_client_content=AsyncMock())
    gemini_client = OmniRealtimeClient.__new__(OmniRealtimeClient)
    gemini_client._is_gemini = True
    gemini_client.ws = None
    gemini_client._gemini_session = gemini_session
    gemini_client._input_route_identity = ("g", "s", "r")
    gemini_client._input_route_identity_captured = True
    gemini_client._input_route_identity_stream_armed = True
    gemini_client._input_route_identity_stream_owner = ("g", "s", "r")
    gemini_client.send_event = AsyncMock(return_value=True)
    gemini_client._clear_uplink_resampler = MagicMock()
    gemini_client.update_session = AsyncMock()

    await gemini_client.clear_audio_buffer()
    gemini_client.send_event.assert_not_awaited()
    gemini_client._clear_uplink_resampler.assert_not_called()

    await gemini_client.cancel_response(send_guard=lambda: False)
    gemini_session.send_client_content.assert_not_awaited()
    await gemini_client.cancel_response(send_guard=lambda: True)
    gemini_session.send_client_content.assert_awaited_once_with(
        turns=None,
        turn_complete=False,
    )

    await gemini_client.apply_tools_to_session()
    gemini_client.update_session.assert_not_awaited()
