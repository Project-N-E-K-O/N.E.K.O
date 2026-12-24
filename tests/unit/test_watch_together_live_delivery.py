"""Check cue acknowledgement at the actual live endpoint."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main_logic.role_runtime import resources
from main_logic.watch_together import live
from main_logic.watch_together.live import compose
from main_routers import watch_together_router as router
from . import test_watch_together_live as helpers

scene = helpers.scene
model = helpers.model


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_fails", [False, True])
async def test_input_during_live_context_read_prevents_generation(scene, model, monkeypatch, lookup_fails):
    from main_logic.role_runtime import runtime

    manager = scene.manager
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    owner = runtime.get_runtime(manager)
    monkeypatch.setattr(live, "compose", compose)
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda: object())
    monkeypatch.setattr(router, "count", Mock())
    model.reply["value"] = {"line": "hi"}
    cue = helpers._cue("gift")
    scene.inbox.accept(cue)
    loop = asyncio.get_running_loop()

    def lookup(*_):
        # Queue input on the owning loop before this worker returns the context.
        loop.call_soon_threadsafe(runtime.interrupt, manager)
        if lookup_fails:
            raise OSError
        return {"events": []}

    monkeypatch.setattr(live, "video_context", lookup)
    request = helpers._request(action="interject", position=10, gap=5)
    if lookup_fails:
        with pytest.raises(router.HTTPException) as error:
            await router.live(request)
        assert error.value.status_code == 404
        assert scene.inbox.pending == 1 and helpers._ack(cue) is None
    else:
        result = await router.live(request)
        assert (bool(model.captured), result["lines"], helpers._ack(cue)) == (False, [], False)
        assert scene.inbox.pending == 0
    owner.revoke()
    scene.speak.assert_not_awaited()
    router.count.assert_not_called()
    assert not scene.state[router._LIVE_BUSY_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("change, delivered", [
    ("none", True), ("input", False), ("retract", False), ("other_live_cue", True),
    ("disabled", True), ("intermission", True), ("at_return", False),
])
async def test_live_rechecks_the_same_window_after_speech(scene, model, monkeypatch, change, delivered):
    from main_logic.role_runtime import runtime

    manager = scene.manager
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    owner = runtime.get_runtime(manager)
    if change == "disabled":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    monkeypatch.setattr(live, "compose", compose)
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda: object())
    monkeypatch.setattr(router, "count", Mock())
    action = "intermission" if change == "intermission" else "interject"
    model.reply["value"] = {"summary": "hi", "replies": []} if action == "intermission" else {"line": "hi"}
    cue = helpers._cue("gift")
    scene.inbox.accept(cue)
    checked = cue
    if change == "other_live_cue":
        checked = helpers._cue("second")
        scene.inbox.accept(checked)

    async def synthesize(*_):
        if change in {"input", "intermission"}:
            runtime.interrupt(manager)
        elif change == "at_return":
            # Run between the producer completing and the waiter settling the cues.
            asyncio.get_running_loop().call_soon(runtime.interrupt, manager)
        elif change in {"retract", "other_live_cue", "disabled"}:
            cue[live.DELIVERY_RETRACTED_KEY] = True
        return scene.speak.return_value

    scene.speak.side_effect = synthesize
    result = await router.live(helpers._request(action=action, position=10, gap=5))
    owner.revoke()
    scene.speak.assert_awaited_once()
    assert not scene.state[router._LIVE_BUSY_KEY]
    assert result == {"lines": scene.speak.return_value if delivered else []}
    assert helpers._ack(checked) is delivered
    assert router.count.call_count == int(delivered)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["busy", "interrupted", "empty", "spoken"])
async def test_live_acknowledges_only_completed_requests(scene, monkeypatch, outcome):
    cue = helpers._cue("gift")
    scene.inbox.accept(cue)
    settle = Mock(wraps=live.settle)
    monkeypatch.setattr(live, "settle", settle)
    monkeypatch.setattr(router, "count", Mock())
    skipped = outcome in {"busy", "interrupted"}
    if skipped:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
        monkeypatch.setattr(live, "compose", compose)
        scene.manager._role_runtime = SimpleNamespace(
            manager=scene.manager, kernel=SimpleNamespace(role_id="Lan"),
            current=lambda: outcome != "interrupted", input_revision=0, reload_generation=0,
        )
    elif outcome == "empty":
        scene.compose.return_value = []
    if outcome != "spoken":
        scene.speak.return_value = []

    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)
    with pool.attempt("other", "proactive") as active:
        assert active
        result = await router.live(helpers._request(action="interject", position=10, gap=5))

    assert result == {"lines": scene.speak.return_value}
    assert scene.inbox.pending == 0 and not scene.state[router._LIVE_BUSY_KEY]
    settle.assert_called_once_with([cue], not skipped)
    assert helpers._ack(cue) is (not skipped)
    assert pool.snapshot()["watch_live"]["busy"] == int(outcome == "busy")
    assert scene.speak.await_count == int(not skipped)
    assert router.count.call_count == int(outcome == "spoken")


@pytest.mark.asyncio
async def test_optional_viewing_startup_error_still_writes_history(scene, monkeypatch):
    from main_logic.role_runtime import runtime

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    scene.manager.lanlan_name = "Lan"
    find_runtime = Mock(side_effect=ValueError("role not ready"))
    monkeypatch.setattr(runtime, "get_runtime", find_runtime)
    library = Mock(return_value="watch")
    monkeypatch.setattr(router, "_library_call", library)

    assert await router.watch(helpers._request(action="start")) == {"id": "watch"}
    library.assert_called_once_with("start_watch", "job", "v", "Lan")
    event = {"type": "progress", "cue": ""}
    assert await router.watch(helpers._request(id="watch", position=15, event=event)) == {"ok": True}
    library.assert_called_with("record_watch", "watch", 15, event)
    assert find_runtime.call_count == 2
