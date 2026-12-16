"""Check cue acknowledgement at the actual live endpoint."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main_logic.role_runtime import resources
from main_logic.watch_together import live
from main_logic.watch_together.live import compose
from main_routers import watch_together_router as router
from . import test_watch_together_live as helpers

scene = helpers.scene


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
