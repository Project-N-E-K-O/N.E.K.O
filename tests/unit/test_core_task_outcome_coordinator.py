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
"""Unit and facade compatibility tests for composed TaskOutcomeCoordinator."""

from __future__ import annotations

import asyncio
import functools
import inspect
from types import SimpleNamespace
from typing import Any, Coroutine, Iterable

import pytest
from starlette.websockets import WebSocketState

import main_logic.core as core_facade
from main_logic.core.manager import LLMSessionManager
from main_logic.core.proactive import ProactiveMixin
from main_logic.core.task_outcome import (
    ManagerTaskOutcomeHost,
    TaskOutcomeCoordinator,
    TaskOutcomeHost,
)


class _FakeWS:
    """Minimal WebSocket test double with configurable state and capabilities."""

    def __init__(
        self,
        *,
        connected: bool = True,
        caps: str | None = "task_outcome,spoken_delta",
        fail: bool = False,
        on_send: Any = None,
    ) -> None:
        self.client_state = (
            WebSocketState.CONNECTED if connected else WebSocketState.DISCONNECTED
        )
        self.query_params = {"caps": caps} if caps else {}
        self.fail = fail
        self.on_send = on_send
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self.on_send is not None:
            res = self.on_send(payload)
            if inspect.isawaitable(res):
                await res
        if self.fail:
            raise RuntimeError("ws send failed")
        self.sent.append(payload)


class _RecordingTimerHandle:
    def __init__(self, delay: float, callback: Any, args: tuple[Any, ...]) -> None:
        self.delay = delay
        self.callback = callback
        self.args = args
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        if not self.cancelled:
            self.callback(*self.args)


class _FakeLoopProxy:
    def __init__(self, real_loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._real_loop = real_loop
        self.timers: list[_RecordingTimerHandle] = []

    def call_later(
        self, delay: float, callback: Any, *args: Any
    ) -> _RecordingTimerHandle:
        handle = _RecordingTimerHandle(delay, callback, args)
        self.timers.append(handle)
        return handle

    def create_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        assert self._real_loop is not None
        return self._real_loop.create_task(coro)


class _PureFakeHost:
    """Standalone TaskOutcomeHost implementation with zero LLMSessionManager coupling."""

    def __init__(
        self,
        ws: Any = None,
        *,
        lanlan_name: str = "Mikan",
        can_fire: bool = True,
        voice_attach_wait_s: float = 0.25,
        loop_provider: Any = None,
    ) -> None:
        self.ws = ws
        self.lanlan_name = lanlan_name
        self.can_fire = can_fire
        self.voice_attach_wait_s = voice_attach_wait_s
        self.loop_provider = loop_provider
        self.queued_callbacks: list[dict[str, Any]] = []
        self.pending_extra_replies: list[dict[str, Any]] = []
        self.tasks: set[asyncio.Task[Any]] = set()

    def get_websocket(self) -> Any:
        return self.ws

    def get_lanlan_name(self) -> str:
        return self.lanlan_name

    def can_fire_task(self) -> bool:
        return self.can_fire

    def fire_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def iter_queued_callbacks(self) -> Iterable[dict[str, Any]]:
        return list(self.queued_callbacks)

    def iter_pending_extra_replies(self) -> Iterable[dict[str, Any]]:
        return list(self.pending_extra_replies)

    def get_running_loop(self) -> asyncio.AbstractEventLoop:
        if self.loop_provider is not None:
            return self.loop_provider()
        return asyncio.get_running_loop()

    def get_voice_attach_wait_s(self) -> float:
        return self.voice_attach_wait_s

    async def drain_tasks(self) -> None:
        while self.tasks:
            batch = list(self.tasks)
            await asyncio.gather(*batch, return_exceptions=True)


def _outcome_block(cid: str = "comm-1") -> dict[str, Any]:
    return {
        "type": "task_outcome",
        "commissionId": cid,
        "status": "completed",
        "title": f"Task {cid}",
    }


def _outcome_cb(
    delivery_id: str,
    *,
    task_id: str = "comm-1",
    staged: bool = False,
    committed: bool = False,
    generation: int | None = None,
    output_hint: str | None = None,
    card_hint: str | None = None,
    origin: str = "task_result",
) -> dict[str, Any]:
    cb: dict[str, Any] = {
        "_callback_delivery_id": delivery_id,
        "task_id": task_id,
        "origin": origin,
        "_task_outcome_block": _outcome_block(task_id),
        "_task_outcome_staged": staged,
        "_task_outcome_committed": committed,
    }
    if generation is not None:
        cb["_task_outcome_generation"] = generation
    if output_hint is not None:
        cb["output_hint"] = output_hint
    if card_hint is not None:
        cb["_task_outcome_output_hint"] = card_hint
    return cb


class _BareProactiveHost(ProactiveMixin):
    """Minimal ProactiveMixin subclass simulating tests that skip LLMSessionManager.__init__."""

    def __init__(self, ws: Any = None) -> None:
        self.lanlan_name = "Neko"
        self.websocket = ws
        self.pending_agent_callbacks: list[dict[str, Any]] = []
        self.pending_extra_replies: list[dict[str, Any]] = []
        self.proactive_manager = SimpleNamespace(_queue=[])
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    def _fire_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def drain_tasks(self) -> None:
        while self._bg_tasks:
            batch = list(self._bg_tasks)
            await asyncio.gather(*batch, return_exceptions=True)


@pytest.mark.unit
def test_core_facade_exports_task_outcome_collaborator_symbols() -> None:
    assert core_facade.TaskOutcomeCoordinator is TaskOutcomeCoordinator
    assert core_facade.TaskOutcomeHost is TaskOutcomeHost
    assert core_facade.ManagerTaskOutcomeHost is ManagerTaskOutcomeHost


@pytest.mark.unit
def test_coordinator_validation_and_bounded_tables() -> None:
    host = _PureFakeHost()
    coord = TaskOutcomeCoordinator(host)

    valid_cb = _outcome_cb("del-1", task_id="comm-1")
    same_cb = _outcome_cb("del-2", task_id="comm-1")
    other_cb = _outcome_cb("del-3", task_id="comm-2")

    assert coord.callback_has_task_outcome(valid_cb) is True
    assert coord.callback_has_task_outcome({"_callback_delivery_id": "del-x"}) is False
    assert coord.callback_has_task_outcome({"_task_outcome_block": _outcome_block()}) is False
    assert coord.is_same_commission_card_replacement(valid_cb, same_cb) is True
    assert coord.is_same_commission_card_replacement(valid_cb, other_cb) is False

    # Bound tracked_callbacks to 64 and pending_commits to 32 (FIFO eviction).
    for idx in range(70):
        coord.track_callback(_outcome_cb(f"tr-{idx}", task_id=f"c-{idx}"))
    assert len(coord.tracked_callbacks) == 64
    assert "tr-0" not in coord.tracked_callbacks
    assert "tr-69" in coord.tracked_callbacks

    for idx in range(40):
        coord.remember_pending_commit(f"pm-{idx}", _outcome_block(f"c-{idx}"))
    assert len(coord.pending_commits) == 32
    assert "pm-0" not in coord.pending_commits
    assert "pm-39" in coord.pending_commits

    coord.untrack_delivery("tr-69")
    coord.untrack_delivery("pm-39")
    assert "tr-69" not in coord.tracked_callbacks
    assert "pm-39" not in coord.pending_commits


@pytest.mark.unit
@pytest.mark.asyncio
async def test_coordinator_stage_commit_and_order_preserving_flush() -> None:
    ws = _FakeWS()
    host = _PureFakeHost(ws=ws)
    coord = TaskOutcomeCoordinator(host)

    # Buffer an offline card first, then stage a new card -> pending A flushes before B stages.
    coord.remember_pending_commit("del-a", _outcome_block("comm-a"), generation=0)
    assert await coord.stage_task_outcome("del-b", _outcome_block("comm-b"), expected_generation=0) is True

    assert [(f["type"], f["delivery_id"]) for f in ws.sent] == [
        ("task_outcome_commit", "del-a"),
        ("task_outcome_stage", "del-b"),
    ]
    assert coord.pending_commits == {}

    # Attach with empty turn_id degrades cleanly to standalone when block is provided.
    ws.sent.clear()
    assert (
        await coord.commit_task_outcome(
            "del-b",
            mode="attach",
            turn_id="   ",
            block=_outcome_block("comm-b"),
            expected_generation=0,
        )
        is True
    )
    assert ws.sent == [
        {
            "type": "task_outcome_commit",
            "delivery_id": "del-b",
            "mode": "standalone",
            "block": _outcome_block("comm-b"),
        }
    ]

    # Legacy WS lacking task_outcome capability rejects stage and commit.
    host.ws = _FakeWS(caps=None)
    assert await coord.stage_task_outcome("del-c", _outcome_block("comm-c")) is False
    assert (
        await coord.commit_task_outcome("del-c", mode="standalone", block=_outcome_block("comm-c"))
        is False
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_coordinator_single_flight_reflush_and_fallback_task_without_spawner() -> None:
    gate = asyncio.Event()
    entered = asyncio.Event()
    sent_ids: list[str] = []

    async def _slow_first(payload: dict[str, Any]) -> None:
        sent_ids.append(payload["delivery_id"])
        if payload["delivery_id"] == "del-1":
            entered.set()
            await gate.wait()

    ws = _FakeWS(on_send=_slow_first)
    # can_fire=False exercises fallback loop.create_task retention path.
    host = _PureFakeHost(ws=ws, can_fire=False)
    coord = TaskOutcomeCoordinator(host)
    coord.remember_pending_commit("del-1", _outcome_block("c-1"))

    assert coord.schedule_flush_pending_commits() is True
    await entered.wait()

    # Second item arrives mid-flush: second schedule call coalesces via reflush_requested.
    coord.remember_pending_commit("del-2", _outcome_block("c-2"))
    assert coord.schedule_flush_pending_commits() is False
    assert coord.reflush_requested is True

    gate.set()
    # Wait for both initial flush and re-scheduled follow-up flush tasks to complete.
    for _ in range(10):
        if not coord.pending_commits and not coord._fallback_tasks and coord.flush_task is None:
            break
        await asyncio.sleep(0.01)

    assert sent_ids == ["del-1", "del-2"]
    assert coord.pending_commits == {}
    assert coord.reflush_requested is False
    assert coord.flush_task is None
    assert coord._fallback_tasks == set()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_coordinator_commit_callback_cancellation_and_batch_tail_preservation() -> None:
    started = asyncio.Event()
    hang = asyncio.Event()

    async def _block_first(payload: dict[str, Any]) -> None:
        if payload["delivery_id"] == "del-head":
            started.set()
            await hang.wait()

    ws = _FakeWS(on_send=_block_first)
    host = _PureFakeHost(ws=ws)
    coord = TaskOutcomeCoordinator(host)

    cb_head = _outcome_cb("del-head", task_id="c-head", staged=True, generation=0)
    cb_tail = _outcome_cb("del-tail", task_id="c-tail", staged=True, generation=0)
    cb_superseded = _outcome_cb("del-sup", task_id="c-sup", staged=True, generation=0)
    cb_superseded["_task_outcome_superseded"] = True

    task = asyncio.create_task(
        coord.commit_callbacks([cb_head, cb_tail, cb_superseded], mode="auto", expected_generation=0)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Head and non-withdraw tail are preserved for reconnect; superseded withdraw is NOT buffered.
    assert "del-head" in coord.pending_commits
    assert "del-tail" in coord.pending_commits
    assert "del-sup" not in coord.pending_commits
    assert cb_head.get("_task_outcome_committing") is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_coordinator_deferred_voice_attach_emitted_interrupted_and_timeout() -> None:
    ws = _FakeWS()
    real_loop = asyncio.get_running_loop()
    fake_loop = _FakeLoopProxy(real_loop)
    host = _PureFakeHost(ws=ws, voice_attach_wait_s=0.42, loop_provider=lambda: fake_loop)
    coord = TaskOutcomeCoordinator(host)

    # 1. Emitted AI reply turn id cancels timer and attaches under that turn_id.
    cb1 = _outcome_cb("del-v1", task_id="c-v1", staged=True, generation=0)
    coord.defer_voice_attach([cb1], generation=0)
    assert len(fake_loop.timers) == 1
    assert fake_loop.timers[0].delay == pytest.approx(0.42)

    coord.note_voice_reply_turn_emitted("turn-voice-7")
    assert fake_loop.timers[0].cancelled is True
    await host.drain_tasks()
    assert ws.sent[-1]["mode"] == "attach"
    assert ws.sent[-1]["turn_id"] == "turn-voice-7"
    assert coord.voice_reply_turn_seq == 1
    assert coord.last_voice_reply_turn_id == "turn-voice-7"

    # 2. User interruption degrades pending voice attach to standalone.
    ws.sent.clear()
    cb2 = _outcome_cb("del-v2", task_id="c-v2", staged=True, generation=0)
    coord.defer_voice_attach([cb2], generation=0)
    coord.note_voice_user_input_interrupted()
    await host.drain_tasks()
    assert coord.voice_user_input_seq == 1
    assert ws.sent == [
        {
            "type": "task_outcome_commit",
            "delivery_id": "del-v2",
            "mode": "standalone",
            "block": _outcome_block("c-v2"),
        }
    ]

    # 3. Timer firing without reply degrades to standalone; stale generation is dropped.
    ws.sent.clear()
    cb3 = _outcome_cb("del-v3", task_id="c-v3", staged=True, generation=0)
    coord.defer_voice_attach([cb3], generation=0)
    fake_loop.timers[-1].fire()
    await host.drain_tasks()
    assert ws.sent[-1]["delivery_id"] == "del-v3"
    assert ws.sent[-1]["mode"] == "standalone"

    ws.sent.clear()
    cb4 = _outcome_cb("del-v4", task_id="c-v4", staged=True, generation=0)
    coord.defer_voice_attach([cb4], generation=0)
    coord.bump_generation()
    fake_loop.timers[-1].fire()
    await host.drain_tasks()
    assert ws.sent == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_coordinator_reset_invalidation_and_bounded_withdraw() -> None:
    ws = _FakeWS()
    host = _PureFakeHost(ws=ws)
    coord = TaskOutcomeCoordinator(host)

    cb_queued = _outcome_cb(
        "del-queued",
        task_id="c-q",
        staged=True,
        generation=0,
        output_hint="Card placed",
        card_hint="Card placed",
    )
    cb_custom_hint = _outcome_cb(
        "del-custom",
        task_id="c-c",
        staged=True,
        generation=0,
        output_hint="Keep custom hint",
        card_hint="Different card hint",
    )
    cb_inflight = _outcome_cb("del-inflight", task_id="c-i", staged=True, generation=0)

    host.queued_callbacks.extend([cb_queued, cb_custom_hint])
    host.pending_extra_replies.append(
        {"_callback_delivery_id": "del-queued", "output_hint": "Card placed"}
    )
    coord.track_callback(cb_queued)
    coord.track_callback(cb_custom_hint)
    coord.track_callback(cb_inflight)
    coord.remember_pending_commit("del-old-pending", _outcome_block("c-old"))

    count = coord.schedule_withdraw_after_reset(timeout_s=0.5)
    assert count == 3
    assert coord.generation == 1
    assert coord.pending_commits == {}
    # Queued callbacks re-stamped to generation 1 and un-staged.
    assert cb_queued["_task_outcome_generation"] == 1
    assert cb_queued["_task_outcome_staged"] is False
    assert "output_hint" not in cb_queued
    assert "output_hint" not in host.pending_extra_replies[0]
    # Non-card-bound output_hint is preserved.
    assert cb_custom_hint["output_hint"] == "Keep custom hint"
    # In-flight dequeued callback is permanently retired.
    assert cb_inflight["_task_outcome_committed"] is True
    assert "del-inflight" not in coord.tracked_callbacks

    await host.drain_tasks()
    withdrawn_ids = [f["delivery_id"] for f in ws.sent if f["mode"] == "withdraw"]
    assert withdrawn_ids == ["del-queued", "del-custom", "del-inflight"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_mixin_facade_compat_bare_new_and_legacy_properties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLMSessionManager.__new__ and ProactiveMixin subclasses transparently share coordinator state."""
    from main_logic.core import proactive as proactive_mod
    from tests.fake_clock import patch_module_asyncio

    # 1. Signature preservation required by app/main_server/character_runtime.py.
    stage_sig = inspect.signature(ProactiveMixin.stage_task_outcome)
    commit_sig = inspect.signature(ProactiveMixin.commit_task_outcome)
    assert "expected_generation" in stage_sig.parameters
    assert "expected_generation" in commit_sig.parameters

    # 2. Bare LLMSessionManager.__new__ works with zero __init__ and keeps properties synced.
    bare = LLMSessionManager.__new__(LLMSessionManager)
    assert "_task_outcome" not in bare.__dict__
    # Setting websocket before any pending commits must not eagerly fail or allocate.
    bare.websocket = _FakeWS()
    assert "_task_outcome" not in bare.__dict__

    bare._task_outcome_generation = 4
    assert bare.task_outcome_coordinator.generation == 4
    assert bare._get_task_outcome_generation() == 4
    assert bare._bump_task_outcome_generation() == 5
    assert bare._task_outcome_generation == 5

    bare._remember_pending_task_outcome_commit("del-bare", _outcome_block("c-bare"))
    assert "del-bare" in bare._pending_task_outcome_commits
    assert bare._pending_task_outcome_commits is bare.task_outcome_coordinator.pending_commits

    # 3. Late-binding module patches on main_logic.core.proactive reach the composed coordinator.
    ws = _FakeWS()
    mgr = _BareProactiveHost(ws=ws)
    real_loop = asyncio.get_running_loop()
    fake_loop = _FakeLoopProxy(real_loop)
    patch_module_asyncio(monkeypatch, proactive_mod, get_running_loop=lambda: fake_loop)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_OUTCOME_ATTACH_WAIT_S", 0.37)

    cb = _outcome_cb("del-patch", task_id="c-patch", staged=True, generation=0)
    mgr._defer_voice_outcome_attach([cb], generation=0)
    assert len(fake_loop.timers) == 1
    assert fake_loop.timers[0].delay == pytest.approx(0.37)

    fake_loop.timers[0].fire()
    await mgr.drain_tasks()
    assert ws.sent[-1]["delivery_id"] == "del-patch"
    assert ws.sent[-1]["mode"] == "standalone"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_mixin_respects_instance_method_overrides_and_simple_namespace() -> None:
    """Instance overrides wrapping orig methods do not recurse; unbound SimpleNamespace works."""
    ws = _FakeWS()
    mgr = _BareProactiveHost(ws=ws)

    # Wrap stage_task_outcome and commit_task_outcome on the instance.
    stage_calls: list[str] = []
    commit_calls: list[tuple[str, str]] = []
    orig_stage = mgr.stage_task_outcome
    orig_commit = mgr.commit_task_outcome

    async def _wrapped_stage(delivery_id: str, block: dict[str, Any], **kwargs: Any) -> bool:
        stage_calls.append(delivery_id)
        return await orig_stage(delivery_id, block, **kwargs)

    async def _wrapped_commit(delivery_id: str, *, mode: str, **kwargs: Any) -> bool:
        commit_calls.append((delivery_id, mode))
        return await orig_commit(delivery_id, mode=mode, **kwargs)

    mgr.stage_task_outcome = _wrapped_stage  # type: ignore[method-assign]
    mgr.commit_task_outcome = _wrapped_commit  # type: ignore[method-assign]

    cb = _outcome_cb("del-ovr", task_id="c-ovr", staged=False, generation=0)
    assert await mgr._acommit_callback_task_outcome(cb, mode="attach", turn_id="t-1") is True
    assert stage_calls == ["del-ovr"]
    assert commit_calls == [("del-ovr", "attach")]

    # Unbound SimpleNamespace carrying pre-populated legacy pending commits.
    ns_ws = _FakeWS()
    legacy_pending = {
        "del-ns": {
            "delivery_id": "del-ns",
            "block": _outcome_block("c-ns"),
            "cb": None,
            "generation": 0,
        }
    }
    ns = SimpleNamespace(
        lanlan_name="Stub",
        websocket=ns_ws,
        _pending_task_outcome_commits=legacy_pending,
    )
    flushed = await ProactiveMixin.flush_pending_task_outcome_commits(ns)
    assert flushed == 1
    assert ns._pending_task_outcome_commits == {}
    assert ns_ws.sent[0]["delivery_id"] == "del-ns"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_proactive_mixin_respects_class_level_monkeypatch_and_wraps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Class-level monkeypatch on ProactiveMixin (including @functools.wraps) is honored."""
    ws = _FakeWS()
    mgr = _BareProactiveHost(ws=ws)
    seen: list[tuple[str, str]] = []
    orig_commit = ProactiveMixin.commit_task_outcome

    @functools.wraps(orig_commit)
    async def _wrapped_commit(
        self: Any,
        delivery_id: str,
        *,
        mode: str,
        **kwargs: Any,
    ) -> bool:
        seen.append((delivery_id, mode))
        return await orig_commit(self, delivery_id, mode=mode, **kwargs)

    monkeypatch.setattr(ProactiveMixin, "commit_task_outcome", _wrapped_commit)
    cb = _outcome_cb("del-cls-wrap", task_id="c-cls", staged=True, generation=0)
    assert await mgr._acommit_callback_task_outcome(cb, mode="attach", turn_id="t-cls") is True
    assert seen == [("del-cls-wrap", "attach")]
    assert ws.sent[-1]["delivery_id"] == "del-cls-wrap"
    assert ws.sent[-1]["mode"] == "attach"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_websocket_setter_triggers_reconnect_flush_for_pending_commits() -> None:
    """Attaching a task_outcome-capable WebSocket automatically flushes buffered commits."""
    mgr = _BareProactiveHost(ws=None)
    mgr._remember_pending_task_outcome_commit("del-reconn", _outcome_block("c-reconn"))
    assert "del-reconn" in mgr._pending_task_outcome_commits

    ws_new = _FakeWS()
    mgr.websocket = ws_new
    await mgr.drain_tasks()

    assert mgr._pending_task_outcome_commits == {}
    assert ws_new.sent == [
        {
            "type": "task_outcome_commit",
            "delivery_id": "del-reconn",
            "mode": "standalone",
            "block": _outcome_block("c-reconn"),
        }
    ]


@pytest.mark.unit
def test_task_outcome_registered_as_session_collaborator_in_core_contracts(
    tmp_path,
) -> None:
    """scripts/check_core_contracts.py guards task_outcome for facade patch routing."""
    import importlib.util
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "check_core_contracts_task_outcome_test",
        repo_root / "scripts" / "check_core_contracts.py",
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)

    assert "task_outcome" in checker.OWNER_SUBMODULES
    assert "task_outcome" in checker.SESSION_COLLABORATOR_OWNER_SUBMODULES

    # Verify a snapshot from-import of a facade-patched symbol in task_outcome.py
    # is caught by CORE_PATCH_ROUTING.
    core_dir = tmp_path / "main_logic" / "core"
    tests_dir = tmp_path / "tests"
    core_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    (core_dir / "__init__.py").write_text(
        '"""facade."""\n'
        "from main_logic.other import patched_helper\n"
        "from .manager import LLMSessionManager\n",
        encoding="utf-8",
    )
    (core_dir / "manager.py").write_text(
        '"""manager."""\n'
        "import asyncio\n"
        "from .probe import ProbeMixin\n"
        "class LLMSessionManager(ProbeMixin):\n"
        '    """m."""\n'
        "    def __init__(self):\n"
        "        self.lock = asyncio.Lock()\n",
        encoding="utf-8",
    )
    (core_dir / "probe.py").write_text(
        '"""probe."""\n'
        "class ProbeMixin:\n"
        '    """p."""\n'
        "    async def touch(self):\n"
        "        async with self.lock:\n"
        "            return 1\n",
        encoding="utf-8",
    )
    (core_dir / "task_outcome.py").write_text(
        '"""bad collaborator."""\n'
        "from main_logic.other import patched_helper\n",
        encoding="utf-8",
    )
    (tests_dir / "test_patch.py").write_text(
        "def test_p(monkeypatch):\n"
        "    monkeypatch.setattr('main_logic.core.patched_helper', lambda: 1)\n",
        encoding="utf-8",
    )

    violations = [
        v
        for v in checker.run(tmp_path)
        if v.path == core_dir / "task_outcome.py" and v.code == "CORE_PATCH_ROUTING"
    ]
    assert violations, "Expected CORE_PATCH_ROUTING violation for task_outcome.py"
