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

"""Lifecycle, initialization, zero-await, fence symmetry, and _cb_budget contracts for ``task_agents``."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from nekopower.host.task_agents.lifecycle import (
    COMMISSION_CLEANUP_SPECS,
    ActiveSetFence,
    CleanupScope,
    RefCountFence,
    cleanup_commission_state,
)
from nekopower.host.task_agents.types import _Session
from tests.unit.nekopower.fakes import ScriptedLLM
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime

REPO_ROOT = Path(__file__).resolve().parents[3]
PKG_DIR = REPO_ROOT / "nekopower" / "host" / "task_agents"
TREE_WORK_PATH = REPO_ROOT / "nekopower" / "host" / "tree_work.py"


def _parse_file(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _find_method(path: Path, class_name: str, method_name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = _parse_file(path)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == method_name:
                    return member
    raise AssertionError(f"Method {class_name}.{method_name} not found in {path}")


def _find_manager_method(method_name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    matches: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for path in sorted(PKG_DIR.glob("*.py")):
        tree = _parse_file(path)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and (node.name == "TaskAgentManager" or node.name.endswith("Mixin")):
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == method_name:
                        matches.append((f"{path.name}:{node.name}.{member.name}", member))
    if not matches:
        raise AssertionError(f"Method TaskAgentManager.{method_name} not found across {PKG_DIR}")
    if len(matches) > 1:
        locations = ", ".join(loc for loc, _ in matches)
        raise AssertionError(
            f"Duplicate definitions for TaskAgentManager.{method_name} across {PKG_DIR}: {locations}"
        )
    return matches[0][1]


def test_find_manager_method_rejects_duplicate_definitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_find_manager_method`` fails loudly if two mixins define the same method name."""
    (tmp_path / "alpha.py").write_text(
        "class AlphaMixin:\n    def dup_probe(self):\n        return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "beta.py").write_text(
        "class BetaMixin:\n    def dup_probe(self):\n        return 2\n",
        encoding="utf-8",
    )
    monkeypatch.setitem(globals(), "PKG_DIR", tmp_path)
    with pytest.raises(AssertionError, match="Duplicate definitions for TaskAgentManager.dup_probe"):
        _find_manager_method("dup_probe")


def _iter_self_attr_targets(target: ast.AST) -> list[str]:
    """Recursively extract every ``self.<attr>`` name from simple or unpacked assignment targets."""
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
        return [target.attr]
    if isinstance(target, (ast.Tuple, ast.List)):
        found: list[str] = []
        for elt in target.elts:
            found.extend(_iter_self_attr_targets(elt))
        return found
    if isinstance(target, ast.Starred):
        return _iter_self_attr_targets(target.value)
    return []


@pytest.mark.asyncio
async def test_all_manager_attributes_initialized_in_init(tmp_path: Path) -> None:
    """Every ``self.<attr>`` assigned across ``TaskAgentManager``, its mixins, and ``TreeWork`` is initialized upfront."""
    files = sorted(PKG_DIR.glob("*.py")) + [TREE_WORK_PATH]
    init_attrs: set[str] = set()
    assigned_elsewhere: dict[str, set[str]] = {}

    for path in files:
        tree = _parse_file(path)
        for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            if cls.name not in ("TaskAgentManager", "TreeWork") and not cls.name.endswith("Mixin"):
                continue
            for member in cls.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    is_init = member.name in ("__init__", "_init_tree_work")
                    for sub in ast.walk(member):
                        targets: list[ast.AST] = []
                        if isinstance(sub, ast.Assign):
                            targets = list(sub.targets)
                        elif isinstance(sub, ast.AnnAssign):
                            targets = [sub.target]
                        elif isinstance(sub, ast.AugAssign):
                            targets = [sub.target]
                        for target in targets:
                            for attr_name in _iter_self_attr_targets(target):
                                if is_init:
                                    init_attrs.add(attr_name)
                                else:
                                    assigned_elsewhere.setdefault(attr_name, set()).add(
                                        f"{path.name}:{member.name}:{sub.lineno}"
                                    )
                elif isinstance(member, ast.Assign):
                    for target in member.targets:
                        if isinstance(target, ast.Name):
                            init_attrs.add(target.id)
                elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
                    init_attrs.add(member.target.id)

    uninitialized = sorted(set(assigned_elsewhere) - init_attrs)
    assert uninitialized == [], (
        "Attributes assigned outside __init__/_init_tree_work without upfront initialization: "
        + ", ".join(f"{name} ({sorted(assigned_elsewhere[name])})" for name in uninitialized)
    )
    assert "_quota_deny_epoch" in init_attrs

    host = make_host(
        tmp_path,
        runtime_factory=scripted_runtime(lambda _spec: ScriptedLLM([])),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    try:
        assert host.task_agents._quota_deny_epoch == 0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_commission_cleanup_specs_match_init_and_scopes(tmp_path: Path) -> None:
    """Declarative ``COMMISSION_CLEANUP_SPECS`` matches real manager containers and scopes cleanly."""
    seen_attrs: set[str] = set()
    for spec in COMMISSION_CLEANUP_SPECS:
        assert spec.attr not in seen_attrs, f"Duplicate cleanup spec for {spec.attr!r}"
        seen_attrs.add(spec.attr)
        assert spec.scopes, f"Cleanup spec for {spec.attr!r} must declare at least one CleanupScope"
        assert spec.reason.strip(), f"Cleanup spec for {spec.attr!r} must document a non-empty reason"

    host = make_host(
        tmp_path,
        runtime_factory=scripted_runtime(lambda _spec: ScriptedLLM([])),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    try:
        mgr = host.task_agents
        for spec in COMMISSION_CLEANUP_SPECS:
            assert hasattr(mgr, spec.attr), f"TaskAgentManager.__init__ missing {spec.attr!r}"
            container = getattr(mgr, spec.attr)
            expected_type = dict if spec.kind == "dict" else set
            assert isinstance(container, expected_type), (
                f"{spec.attr!r} expected {expected_type.__name__}, got {type(container).__name__}"
            )

        def _populate(cid: str) -> None:
            for spec in COMMISSION_CLEANUP_SPECS:
                container = getattr(mgr, spec.attr)
                if spec.kind == "dict":
                    container[cid] = f"val-{cid}"
                else:
                    container.add(cid)

        # 1. SLOT_EPHEMERAL drops only slot-scoped keys and preserves round/terminal keys + other commissions.
        _populate("c1")
        _populate("c2")
        cleanup_commission_state(mgr, "c1", CleanupScope.SLOT_EPHEMERAL)
        for spec in COMMISSION_CLEANUP_SPECS:
            container = getattr(mgr, spec.attr)
            assert "c2" in container, f"Cleanup of c1 must never touch c2 in {spec.attr}"
            if CleanupScope.SLOT_EPHEMERAL in spec.scopes:
                assert "c1" not in container, f"SLOT_EPHEMERAL did not clear {spec.attr}"
            else:
                assert "c1" in container, f"SLOT_EPHEMERAL unexpectedly cleared {spec.attr}"

        # 2. SLOT_EPHEMERAL + ROUND_EPHEMERAL (_discard) preserves terminal-only markers.
        _populate("c1")
        cleanup_commission_state(mgr, "c1", CleanupScope.SLOT_EPHEMERAL, CleanupScope.ROUND_EPHEMERAL)
        for spec in COMMISSION_CLEANUP_SPECS:
            container = getattr(mgr, spec.attr)
            assert "c2" in container
            if spec.scopes & {CleanupScope.SLOT_EPHEMERAL, CleanupScope.ROUND_EPHEMERAL}:
                assert "c1" not in container, f"_discard scopes did not clear {spec.attr}"
            else:
                assert "c1" in container, f"_discard scopes unexpectedly cleared terminal-only {spec.attr}"

        # 3. COMMISSION_TERMINAL (_on_commission_change done/cancelled) drops terminal keys cleanly.
        _populate("c1")
        cleanup_commission_state(mgr, "c1", CleanupScope.COMMISSION_TERMINAL)
        for spec in COMMISSION_CLEANUP_SPECS:
            container = getattr(mgr, spec.attr)
            assert "c2" in container
            if CleanupScope.COMMISSION_TERMINAL in spec.scopes:
                assert "c1" not in container, f"COMMISSION_TERMINAL did not clear {spec.attr}"

        # 4. Independent end-to-end boundary assertions (NOT derived from spec.scopes):
        #    exercising real _release(requeue), _discard, and terminal ledger transition -> _on_commission_change.
        sess_row = await host.ledger.create_session(
            name="Boundary", lanlan_name="Lan", kind="single", runtime="builtin", workdir=str(tmp_path)
        )
        comm_row, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="boundary",
            dispatch_text="boundary",
            user_text="boundary",
            source="dispatch",
            route="task_agent",
            status="working",
            session_id=sess_row.id,
        )
        cid = comm_row.id
        sid = sess_row.id
        mgr._sessions[cid] = _Session(commission_id=cid, session_id=sid)
        mgr._pending_compaction_fp[cid] = ("ack", sid, None, ())
        mgr._held_by[sid] = cid
        mgr._session_of[cid] = sid
        mgr._queue.append(cid)
        mgr._starting_workdirs[cid] = ("/tmp/work",)
        mgr._queued_ready[cid] = lambda: True
        mgr._candidates[cid] = ("p1",)
        mgr._deferred_queued.add(cid)
        mgr._voice_dispatched.add(cid)
        mgr._tainted_commissions.add(cid)
        mgr._ask_dialogue_fork_max_requests[cid] = 7

        await mgr._release(cid)
        # Requeue release clears slot-ephemeral buffers, drops _held_by because _deferred_queued was
        # preserved across cleanup, and retains queue/round/terminal state for the next attempt.
        assert cid not in mgr._sessions
        assert cid not in mgr._starting_workdirs
        assert cid not in mgr._pending_compaction_fp
        assert sid not in mgr._held_by
        assert cid in mgr._deferred_queued
        assert cid in mgr._queued_ready
        assert cid in mgr._candidates
        assert cid in mgr._voice_dispatched
        assert cid in mgr._tainted_commissions
        assert cid in mgr._ask_dialogue_fork_max_requests

        # Full _discard clears both slot-ephemeral and round-ephemeral state (including _deferred_queued
        # and _queued_ready), while keeping terminal-only markers intact.
        mgr._queue.remove(cid)
        mgr._pending_compaction_fp[cid] = ("ack", sid, None, ())
        mgr._discard(cid)
        assert cid not in mgr._pending_compaction_fp
        assert cid not in mgr._deferred_queued
        assert cid not in mgr._queued_ready
        assert cid not in mgr._candidates
        assert cid in mgr._voice_dispatched
        assert cid in mgr._tainted_commissions
        assert cid in mgr._ask_dialogue_fork_max_requests

        # Terminal ledger transition invokes _on_commission_change and drops terminal-only markers.
        moved = await host.ledger.transition(cid, "done", reason="boundary test complete")
        assert moved.applied
        assert cid not in mgr._voice_dispatched
        assert cid not in mgr._tainted_commissions
        assert cid not in mgr._ask_dialogue_fork_max_requests
    finally:
        await host.shutdown()

    # AST guard: _discard, _release, and _on_commission_change must delegate to cleanup_commission_state.
    expected_calls = {
        "_discard": {"SLOT_EPHEMERAL", "ROUND_EPHEMERAL"},
        "_release": {"SLOT_EPHEMERAL"},
        "_on_commission_change": {"COMMISSION_TERMINAL"},
    }
    for method_name, required_scopes in expected_calls.items():
        fn = _find_manager_method(method_name)
        found_scopes: set[str] = set()
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "cleanup_commission_state"
            ):
                for arg in node.args[2:]:
                    if isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name) and arg.value.id == "CleanupScope":
                        found_scopes.add(arg.attr)
        assert found_scopes == required_scopes, (
            f"TaskAgentManager.{method_name} cleanup_commission_state scopes mismatch: "
            f"expected {required_scopes}, got {found_scopes}"
        )


def test_taking_a_place_and_queueing_have_zero_await() -> None:
    """``_take_place``, ``_session_free_for`` and ``_queue_as_filed`` must stay synchronous with zero await suspension points."""
    for method_name in ("_take_place", "_session_free_for", "_queue_as_filed"):
        fn = _find_manager_method(method_name)
        assert isinstance(fn, ast.FunctionDef), f"{method_name} must be a synchronous def (not async def)"
        async_nodes = [
            node for node in ast.walk(fn) if isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith))
        ]
        assert async_nodes == [], f"{method_name} must not suspend across await points: {async_nodes}"


def test_active_set_fence_and_ref_count_fence_symmetry() -> None:
    """``ActiveSetFence`` and ``RefCountFence`` preserve container identity and enforce one-shot symmetric release."""
    # 1. ActiveSetFence: hold(), exception safety, try_claim(), and one-shot stale-release safety.
    backing_set: set[str] = set()
    set_fence = ActiveSetFence(backing_set)
    assert set_fence.backing is backing_set

    with set_fence.hold("c1"):
        assert "c1" in backing_set
        assert set_fence.try_claim("c1") is None
        with pytest.raises(RuntimeError, match="already held"):
            set_fence.claim("c1")
        with pytest.raises(RuntimeError, match="already held"):
            with set_fence.hold("c1"):
                pass
        # Failed overlapping attempts must leave the original holder's key intact.
        assert "c1" in backing_set
    assert "c1" not in backing_set

    def _fail_in_set_hold() -> None:
        with set_fence.hold("c2"):
            assert "c2" in backing_set
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _fail_in_set_hold()
    assert "c2" not in backing_set

    # Stale callback after normal release must NOT wipe a subsequent caller's claim.
    first_release = set_fence.try_claim("c3")
    assert first_release is not None and "c3" in backing_set
    first_release()
    assert "c3" not in backing_set
    second_release = set_fence.try_claim("c3")
    assert second_release is not None and "c3" in backing_set
    first_release("late-done-task")  # idempotent no-op
    assert "c3" in backing_set
    second_release()
    assert "c3" not in backing_set

    # 2. RefCountFence: nested holds, zero removal, on_zero callback, and one-shot double-release guard.
    backing_counts: dict[str, int] = {}
    ref_fence = RefCountFence(backing_counts)
    assert ref_fence.backing is backing_counts

    zero_hits: list[str] = []
    rel_a = ref_fence.acquire("s1", on_zero=lambda: zero_hits.append("a"))
    rel_b = ref_fence.acquire("s1", on_zero=lambda: zero_hits.append("b"))
    assert backing_counts == {"s1": 2}
    rel_a()
    assert backing_counts == {"s1": 1}
    assert zero_hits == []
    # Double-releasing rel_a must be a no-op and leave rel_b's count intact.
    rel_a("duplicate-callback")
    assert backing_counts == {"s1": 1}
    assert zero_hits == []
    rel_b()
    assert backing_counts == {}
    assert zero_hits == ["b"]

    def _fail_in_ref_hold() -> None:
        with ref_fence.hold("s2", on_zero=lambda: zero_hits.append("s2")):
            assert backing_counts == {"s2": 1}
            raise ValueError("inner")

    with pytest.raises(ValueError, match="inner"):
        _fail_in_ref_hold()
    assert backing_counts == {}
    assert zero_hits == ["b", "s2"]


def test_cb_budget_is_decomposed_and_is_live_session_guards_slots() -> None:
    """``_cb_budget`` stays decomposed into cohesive helpers and ``_is_live_session`` validates active slots."""
    billing_path = PKG_DIR / "billing_usage.py"
    cb_budget_fn = _find_method(billing_path, "BillingUsageMixin", "_cb_budget")
    span = (cb_budget_fn.end_lineno or cb_budget_fn.lineno) - cb_budget_fn.lineno + 1
    assert span <= 160, f"_cb_budget grew back to {span} lines; keep budget phases decomposed into helpers"

    expected_helpers = {
        "_is_live_session",
        "_has_free_quota_tracking",
        "_merge_fallback_policy",
        "_cb_budget_service",
        "_cb_budget_dialogue",
        "_cb_budget_free_quota",
        "_cb_budget_graceful_wind_up",
        "_hydrate_wind_up_left",
        "_usage_standing_over",
        "_recheck_free_quota_after_wait",
        "_resolve_usage_over_limit",
    }
    for helper_name in expected_helpers:
        _find_method(billing_path, "BillingUsageMixin", helper_name)

    from nekopower.host.task_agents.manager import TaskAgentManager

    stub = object.__new__(TaskAgentManager)
    live = _Session(commission_id="c1", session_id="s1")
    other = _Session(commission_id="c1", session_id="s2")
    stub._sessions = {"c1": live}

    assert stub._is_live_session("c1", live) is True
    assert stub._is_live_session(None, live) is False
    assert stub._is_live_session("c1", None) is False
    assert stub._is_live_session("missing", live) is False
    assert stub._is_live_session("c1", other) is False
    live.closing = True
    assert stub._is_live_session("c1", live) is False
