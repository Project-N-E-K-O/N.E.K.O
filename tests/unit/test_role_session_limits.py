"""Local scheduling and expiry regressions for the opt-in session kernel."""

import pytest

from main_logic.role_runtime.sessions import SessionBusy, SessionError, SessionKernel

pytestmark = pytest.mark.unit
ROOT = frozenset({"fork", "read", "publish", "share"})
OUTPUT = frozenset({"publish", "share"})


def test_preemption_preserves_promises_and_progress_and_breaks_ties_by_age():
    kernel = SessionKernel("A", max_active=6)
    root = kernel.create("expression", permissions=ROOT, priority=100)
    work = kernel.create("life", permissions=frozenset({"progress"}), priority=10)
    kernel.record_progress(work, {"stage": 2})
    promised = kernel.fork(root, "report", permissions=OUTPUT, priority=80)
    kernel.publish(promised, {"row": "1"})
    draft = kernel.fork(root, "draft", permissions=OUTPUT, priority=40, preemptible=True)
    older, newer = [
        kernel.fork(root, "fragment", permissions=OUTPUT, priority=35, preemptible=True)
        for _ in range(2)
    ]
    kernel.publish(older, {"line": "temporary"})

    for priority in (34, 35):
        with pytest.raises(SessionBusy):
            kernel.fork(root, "incoming", priority=priority)
    with pytest.raises(SessionBusy):
        kernel.fork(root, "another_draft", priority=45, preemptible=True)
    assert kernel.read(root, older) == {"line": "temporary"}

    for priority, victim in ((60, older), (80, newer), (99, draft)):
        assert kernel.query(victim).status == "active"
        kernel.fork(root, "important", priority=priority)
        assert kernel.query(victim).status == "cancelled"
        assert kernel.read(root, victim) is None
        with pytest.raises(SessionError):
            kernel.publish(victim, {"late": True})
    with pytest.raises(SessionBusy):
        kernel.fork(root, "another", priority=99)
    assert kernel.progress(work) == {"stage": 2}
    assert kernel.read(root, promised) == {"row": "1"}
    assert kernel.query(root).status == "active"


@pytest.mark.parametrize("invalid", [
    {"priority": 100}, {"ttl": 0}, {"max_bytes": 2049}, {"preemptible": "yes"}, {"kind": ""},
])
def test_rejected_branch_never_cancels_an_existing_leaf(invalid):
    kernel = SessionKernel("A", max_active=2)
    root = kernel.create("expression", permissions=ROOT, priority=100, max_bytes=2048)
    keep = kernel.fork(root, "draft", permissions=OUTPUT, priority=35, preemptible=True)
    kernel.publish(keep, {"status": "kept"})
    with pytest.raises(SessionError):
        kernel.fork(root, **({"kind": "incoming", "priority": 60} | invalid))
    assert kernel.read(root, keep) == {"status": "kept"}


def test_background_capacity_and_registry_capacity_are_separate():
    kernel = SessionKernel("A", max_sessions=3, max_active=3)
    parent = kernel.create("desk", permissions=ROOT, priority=60)
    draft = kernel.fork(parent, "draft", priority=35, preemptible=True)
    kernel.fork(parent, "important", priority=55)
    assert kernel.query(draft).status == "cancelled"
    # Cancellation makes room to run, but only destruction frees the registration.
    with pytest.raises(SessionBusy, match="registry full"):
        kernel.create("expression", priority=100)
    kernel.destroy(draft)
    with pytest.raises(SessionBusy):
        kernel.create("background")
    kernel.create("expression", priority=100)
    assert len(kernel.list_sessions()) == 3


def test_destroy_returns_the_full_byte_allowance():
    kernel = SessionKernel("A", max_active=100)
    tasks = [kernel.create("task", max_bytes=65536) for _ in range(64)]
    with pytest.raises(SessionBusy, match="byte budget"):
        kernel.create("task", max_bytes=2)
    kernel.destroy(tasks[0])
    kernel.create("task", max_bytes=65536)


def test_parent_deadline_also_expires_a_paused_child_once():
    now = 0
    kernel = SessionKernel("A", clock=lambda: now)
    parent = kernel.create("main", permissions=ROOT, ttl=2)
    child = kernel.fork(parent, "game", ttl=5)
    assert kernel.query(child).deadline == 2
    kernel.pause(child)
    now = 2
    assert kernel.expire() == 2
    assert kernel.expire() == 0
    assert kernel.query(child).status == "expired"
    with pytest.raises(SessionError):
        kernel.resume(child, permissions=frozenset())


def test_republishing_can_extend_or_shorten_the_result_without_moving_session_deadlines():
    now = 0
    kernel = SessionKernel("A", clock=lambda: now)
    parent = kernel.create("main", permissions=ROOT, ttl=100)
    kernel.publish(parent, {"n": 1}, ttl=5)
    kernel.publish(parent, {"n": 2}, ttl=30)
    child = kernel.fork(parent, "child", ttl=10)
    now = 5
    assert kernel.read(parent, parent) == {"n": 2}
    now = 10
    assert kernel.query(child).status == "expired"
    now = 30
    assert kernel.read(parent, parent) is None
    kernel.publish(parent, {"n": 3}, ttl=35)
    kernel.publish(parent, {"n": 4}, ttl=2)
    now = 31
    assert kernel.read(parent, parent) == {"n": 4}
    now = 32
    assert kernel.read(parent, parent) is None
    now = 100
    assert kernel.query(parent).status == "expired"
