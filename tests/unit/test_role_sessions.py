"""Role-local session operations using only a synthetic clock and a temporary ledger."""

from types import SimpleNamespace

import pytest

from main_logic.role_runtime.partitions import Partition
from main_logic.role_runtime.session_store import CheckpointError
from main_logic.role_runtime.sessions import SessionError, SessionKernel

pytestmark = pytest.mark.unit
ROOT = frozenset({"fork", "publish", "share", "read"})
OUTPUT = frozenset({"publish", "share"})


def test_parent_reads_the_current_revision_without_sharing_mutable_context():
    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT, priority=100, max_bytes=8192)
    branch = kernel.fork(root, "game", permissions=OUTPUT, ttl=30)
    score = {"round": 1, "score": [3, 4]}
    first = kernel.publish(branch, score)
    score["score"][0] = 9
    view = kernel.read(root, branch, revision=first)
    assert view["score"] == [3, 4]
    view["score"].clear()
    assert kernel.read(root, branch, revision=first)["score"] == [3, 4]

    second = kernel.publish(branch, score, expected_revision=first)
    assert kernel.read(root, branch, revision=first) is None
    assert kernel.read(root, branch, revision=second) == score
    with pytest.raises(SessionError):
        kernel.publish(branch, {"round": 0}, expected_revision=first)
    assert kernel.read(root, branch, revision=second) == score
    kernel.destroy(root)
    assert kernel.list_sessions() == ()
    assert kernel.read(root, branch) is None


def test_oversized_update_keeps_the_last_good_projection():
    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT)
    task = kernel.fork(root, "thought", permissions=OUTPUT, max_bytes=30)
    revision = kernel.publish(task, {"n": 1})
    with pytest.raises(SessionError):
        kernel.publish(task, {"n": "猫" * 10}, expected_revision=revision)
    assert kernel.read(root, task, revision=revision) == {"n": 1}


def test_expiring_a_projection_does_not_end_the_game():
    now = 0
    kernel = SessionKernel("lan", clock=lambda: now)
    root = kernel.create("expression", permissions=ROOT)
    branch = kernel.fork(root, "game", permissions=OUTPUT, ttl=10)
    kernel.publish(branch, {"round": 1}, ttl=2)
    now = 2
    assert kernel.read(root, branch) is None
    assert kernel.query(branch).status == "active"
    revision = kernel.publish(branch, {"round": 2}, ttl=30)
    assert kernel.read(root, branch, revision=revision) == {"round": 2}
    now = 10
    assert kernel.read(root, branch, revision=revision) is None
    assert kernel.query(branch).status == "expired"


def test_each_role_owns_its_own_forks():
    a, b = SessionKernel("lan"), SessionKernel("lin")
    parent_a = a.create("expression", permissions=ROOT)
    parent_b = b.create("expression", permissions=ROOT)
    branch_a = a.fork(parent_a, "game", permissions=OUTPUT)
    branch_b = b.fork(parent_b, "game", permissions=OUTPUT)
    a.publish(branch_a, {"round": 1})
    b.publish(branch_b, {"round": 2})
    assert a.read(parent_a, branch_b) is None
    assert b.read(parent_b, branch_a) is None
    a.destroy(parent_a)
    assert b.read(parent_b, branch_b) == {"round": 2}


def test_partition_releases_its_slot_on_exit():
    kernel = SessionKernel("lan", max_active=3)
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=30, max_bytes=256)
    with partition.work(host) as branch:
        kernel.publish(branch, {"round": 1})
        assert kernel.read(root, branch) == {"round": 1}
        with pytest.raises(SessionError), partition.work(host):
            pytest.fail("only one game at a time")
    assert kernel.query(branch) is None
    with partition.work(host) as another:
        assert kernel.read(root, another) is None
    assert kernel.list_sessions() == (kernel.query(root),)


@pytest.mark.asyncio
async def test_checkpoint_recovers_progress_but_not_a_live_answer(tmp_path):
    path = tmp_path / "作品" / "sessions.sqlite"
    kernel = SessionKernel("lan")
    progress = ROOT | {"progress"}
    root = kernel.create("life", permissions=progress)
    note = {"stage": 2, "work": "封面🎵", "refs": ["e\u0301", "é"]}
    kernel.record_progress(root, note)
    kernel.publish(root, {"preview": "quick draft"})
    kernel.fork(root, "game", ttl=30)
    assert await kernel.save(path) == 1

    other = await SessionKernel.load(path, role_id="lin")
    assert not other.list_sessions()
    restored = await SessionKernel.load(path, role_id="lan")
    saved, game = restored.list_sessions()
    assert game.kind == "game" and game.status == "expired"
    assert saved.status == "paused" and saved.kind == "life"
    active = restored.resume(restored.recovery_handle(saved.session_id), permissions=progress)
    assert restored.progress(active) == note
    assert restored.read(active, active) is None
    assert await restored.save(path) == 2
    with pytest.raises(CheckpointError):
        await kernel.save(path)
