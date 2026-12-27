from __future__ import annotations

from collections import UserDict
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock

import pytest

from plugin.core.communication import PluginCommunicationResourceManager
from plugin.core.host import _resolve_cancel_run_id, _resolve_trigger_task_key

pytestmark = pytest.mark.plugin_unit


@pytest.mark.parametrize(
    "bad_run_id",
    [[1], {"a": 1}, 123, True, False, None, "", "   ", "\t\n"],
)
def test_resolve_trigger_task_key_falls_back_on_invalid_run_id(bad_run_id: Any) -> None:
    msg = {
        "type": "TRIGGER",
        "req_id": "req-42",
        "args": {"_ctx": {"run_id": bad_run_id}},
    }
    key = _resolve_trigger_task_key(msg)
    assert key == "trigger:req-42"
    assert isinstance(hash(key), int)


@pytest.mark.parametrize(
    "bad_run_id",
    [[1], {"a": 1}, 123, True, False, None, "", "   ", "\t\n"],
)
def test_resolve_cancel_run_id_rejects_invalid_values(bad_run_id: Any) -> None:
    assert _resolve_cancel_run_id({"type": "CANCEL_RUN", "run_id": bad_run_id}) is None


def test_resolve_trigger_and_cancel_preserve_valid_string_run_id() -> None:
    trigger_msg = {
        "type": "TRIGGER",
        "req_id": "req-99",
        "args": {"_ctx": {"run_id": "  run-abc-123  "}},
    }
    cancel_msg = {"type": "CANCEL_RUN", "run_id": "  run-abc-123  "}
    assert _resolve_trigger_task_key(trigger_msg) == "run-abc-123"
    assert _resolve_cancel_run_id(cancel_msg) == "run-abc-123"


def test_resolve_trigger_task_key_handles_non_dict_args_and_ctx() -> None:
    assert _resolve_trigger_task_key({"req_id": "r1", "args": None}) == "trigger:r1"
    assert _resolve_trigger_task_key({"req_id": "r2", "args": {"_ctx": ["bad"]}}) == "trigger:r2"


@pytest.mark.asyncio
async def test_cancel_rpc_request_ignores_invalid_run_id() -> None:
    mgr = PluginCommunicationResourceManager.__new__(PluginCommunicationResourceManager)
    send_mock = AsyncMock()
    mgr.transport = type("T", (), {"send_command": send_mock})()

    await mgr._cancel_rpc_request(
        {
            "type": "TRIGGER",
            "request_id": "req-7",
            "args": {"_ctx": {"run_id": [1, 2]}},
        }
    )
    send_mock.assert_awaited_once_with({"type": "CANCEL_RUN", "run_id": "trigger:req-7"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args_wrapper", "ctx_wrapper"),
    [
        (UserDict, UserDict),
        (MappingProxyType, MappingProxyType),
    ],
)
async def test_cancel_rpc_request_matches_host_mapping_run_id(args_wrapper, ctx_wrapper) -> None:
    mgr = PluginCommunicationResourceManager.__new__(PluginCommunicationResourceManager)
    send_mock = AsyncMock()
    mgr.transport = type("T", (), {"send_command": send_mock})()

    args = args_wrapper({"_ctx": ctx_wrapper({"run_id": "  run-mapping-1  "})})
    expected_key = _resolve_trigger_task_key({"type": "TRIGGER", "req_id": "req-8", "args": args})
    assert expected_key == "run-mapping-1"

    await mgr._cancel_rpc_request(
        {
            "type": "TRIGGER",
            "request_id": "req-8",
            "args": args,
        }
    )
    send_mock.assert_awaited_once_with({"type": "CANCEL_RUN", "run_id": expected_key})


# ---------------------------------------------------------------------------
# Merged from test_host_trigger_logging.py
# ---------------------------------------------------------------------------

from plugin.core.host import PluginHost


class _RecordingLogger:
    def __init__(self) -> None:
        self.debug_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def debug(self, *args: object, **kwargs: object) -> None:
        self.debug_calls.append((args, kwargs))


class _CommunicationManager:
    def __init__(self) -> None:
        self.received: tuple[str, dict[str, object], float | None] | None = None

    async def trigger(
        self, entry_id: str, args: dict[str, object], timeout: float | None
    ) -> dict[str, bool]:
        self.received = (entry_id, args, timeout)
        return {"ok": True}


async def test_plugin_host_trigger_does_not_log_argument_values() -> None:
    host = PluginHost.__new__(PluginHost)
    host.plugin_id = "study_companion"
    host.logger = _RecordingLogger()
    host.comm_manager = _CommunicationManager()
    args = {
        "document_name": "chapter.md",
        "document_text": "private document sentinel",
    }

    result = await host.trigger("study_document_analyze_start", args, timeout=3.0)

    assert result == {"ok": True}
    assert host.comm_manager.received == (
        "study_document_analyze_start",
        args,
        3.0,
    )
    assert "private document sentinel" not in repr(host.logger.debug_calls)
    assert "document_text" in repr(host.logger.debug_calls)
