"""Role-local session operations using only a synthetic clock and a temporary ledger."""

from types import SimpleNamespace

import pytest

from main_logic.role_runtime.partitions import Partition
from main_logic.role_runtime.session_store import CheckpointError
from main_logic.role_runtime.sessions import Leaf, SessionBusy, SessionError, SessionKernel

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


@pytest.mark.asyncio
@pytest.mark.parametrize("published", [False, True])
async def test_matching_partition_revision_can_complete_a_read(published):
    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=30, max_bytes=256)

    async def request(live):
        assert live()
        return "ready"

    with partition.work(host) as branch:
        revision = kernel.publish(branch, {"round": 1}) if published else 0
        assert await partition.wait_read(
            host, branch, request, current=host.current, revision=revision
        ) == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["expired", "cancelled", "replaced", "preempted"])
async def test_unavailable_partition_does_not_start_a_stale_read(state):
    now = 0
    kernel = SessionKernel("lan", max_active=2, clock=lambda: now)
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=3, max_bytes=256)

    async def unexpected_request(_live):
        pytest.fail("unavailable reads must not start the request")

    with partition.work(host, preemptible=True) as branch:
        if state == "expired":
            now = 3
        elif state == "cancelled":
            kernel.cancel(branch)
        elif state == "replaced":
            kernel.publish(branch, {"round": 2})
        else:
            kernel.fork(root, "urgent", priority=60, max_bytes=256)
        assert await partition.wait_read(host, branch, unexpected_request, current=host.current) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [0, 1])
async def test_deadline_between_query_and_subscription_is_an_unavailable_read(monkeypatch, revision):
    now = 0
    kernel = SessionKernel("lan", clock=lambda: now)
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=3, max_bytes=256)

    async def unexpected_request(_live):
        pytest.fail("expired reads must not start the request")

    with partition.work(host) as branch:
        if revision:
            kernel.publish(branch, {"round": 1})
        method = "watch_projection" if revision else "watch_revision"
        subscribe = getattr(kernel, method)

        def expire_then_subscribe(*args):
            nonlocal now
            now = 3
            return subscribe(*args)

        monkeypatch.setattr(kernel, method, expire_then_subscribe)
        assert await partition.wait_read(
            host, branch, unexpected_request, current=host.current, revision=revision
        ) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["discard", "commit", "full"])
async def test_prepared_watchers_follow_the_registration_outcome(outcome):
    kernel = SessionKernel("lan", max_sessions=3)
    root = kernel.create("expression", permissions=ROOT, priority=100)
    group = kernel.fork_group(
        root, (Leaf("facts", 30, 256, {"round": 1}), Leaf("thought", 30, 256)),
        permissions=OUTPUT, ttl=30, prepare_only=True,
    )
    first, second = group.watch(0), group.watch(1)
    if outcome == "commit":
        facts, thought = kernel.commit_group(group)
        group.discard()
        assert not first.done() and not second.done()
        kernel.cancel(facts)
        assert first.done() and not second.done()
        kernel.destroy(thought)
    elif outcome == "full":
        kernel.fork(root, "other", priority=30)
        with pytest.raises(SessionBusy):
            kernel.commit_group(group)
    else:
        group.discard()
        group.discard()
    assert first.done() and second.done()
    with pytest.raises(SessionError):
        group.watch(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["revision", "projection", "prepared"])
async def test_cancelling_one_waiter_keeps_the_other_listeners_current(kind):
    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT, priority=100)
    if kind == "prepared":
        group = kernel.fork_group(
            root, (Leaf("facts", 30, 256, {"round": 1}),),
            permissions=OUTPUT, ttl=30, prepare_only=True,
        )

        def watch():
            return group.watch(0)

        invalidate = group.discard
    else:
        branch = kernel.fork(root, "game", permissions=OUTPUT)
        revision = kernel.publish(branch, {"round": 1}) if kind == "projection" else 0

        def watch():
            if revision:
                return kernel.watch_projection(branch, revision)[0]
            return kernel.watch_revision(branch, revision)

        def invalidate():
            kernel.cancel(branch)

    cancelled, other = watch(), watch()
    cancelled.cancel()
    later = watch()
    assert not other.done() and not later.done()
    invalidate()
    assert cancelled.cancelled()
    assert other.done() and later.done()
    assert other.result() is None and later.result() is None


def test_partition_cleanup_follows_a_resumed_registration():
    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=30, max_bytes=256)
    with partition.work(host) as branch:
        kernel.pause(branch)
        resumed = kernel.resume(branch, permissions=OUTPUT)
        assert kernel.query(resumed).status == "active"
    assert kernel.list_sessions() == (kernel.query(root),)
    with partition.work(host) as replacement:
        assert replacement.session_id != resumed.session_id
        kernel.destroy(replacement)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["invalid", "other_table"])
async def test_unrecognised_checkpoint_has_a_stable_error_and_preserves_the_file(tmp_path, kind):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "original.sqlite"
    if kind == "invalid":
        path.write_bytes(b"this is unrelated text")
    else:
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
            db.commit()
    before = path.read_bytes()
    with pytest.raises(CheckpointError):
        await SessionKernel.load(path, role_id="lan")
    with pytest.raises(CheckpointError):
        await SessionKernel("lan").save(path)
    assert path.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["deadline", "request", "revision", "cancel"])
async def test_local_read_observes_completion_while_a_callback_is_suspended(finish):
    import asyncio

    kernel = SessionKernel("lan")
    root = kernel.create("expression", permissions=ROOT, priority=100)
    host = SimpleNamespace(kernel=kernel, root=root, current=lambda: True)
    partition = Partition("game", priority=30, ttl=0.15 if finish == "deadline" else 10, max_bytes=256)
    started, checked = asyncio.Event(), asyncio.Event()
    closed, drained = asyncio.Event(), asyncio.Event()
    never = asyncio.Event()
    first = True

    async def delayed():
        nonlocal first
        if first and finish != "deadline":
            first = False
            return False
        checked.set()
        try:
            await never.wait()
        finally:
            closed.set()

    async def request(live):
        started.set()
        try:
            if finish == "request":
                await checked.wait()
                return "ready"
            await never.wait()
        finally:
            drained.set()

    with partition.work(host) as branch:
        async with asyncio.timeout(2):
            reading = asyncio.create_task(partition.wait_read(
                host, branch, request, current=host.current, disconnected=delayed, poll=0.01,
            ))
            try:
                await checked.wait()
                if finish == "revision":
                    await started.wait()
                    kernel.cancel(branch)
                if finish == "cancel":
                    await started.wait()
                    reading.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await reading
                else:
                    assert await reading == ("ready" if finish == "request" else None)
                assert closed.is_set()
                assert started.is_set() == drained.is_set() == (finish != "deadline")
            finally:
                reading.cancel()
                await asyncio.gather(reading, return_exceptions=True)
    assert kernel.list_sessions() == (kernel.query(root),)
