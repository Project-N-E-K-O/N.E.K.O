import asyncio

import pytest
from starlette.websockets import WebSocketState

from main_logic.plugin_cards import _active_views, _card_locks, _targets, _view_targets, deliver_plugin_card


class Socket:
    client_state = WebSocketState.CONNECTED

    def __init__(self):
        self.frames = []

    async def send_json(self, frame):
        self.frames.append(frame)


class Manager:
    def __init__(self):
        self.websocket = Socket()

    async def render_chat_blocks(self, *args, **kwargs):
        pytest.fail("AgentHUD content must not enter chat history")


@pytest.fixture(autouse=True)
def clear_targets():
    _targets.clear()
    _view_targets.clear()
    _active_views.clear()
    yield
    _targets.clear()
    _view_targets.clear()
    _active_views.clear()


def event(operation, **fields):
    return {"plugin_id": "demo", "card": {"type": "html_card", "presentation": "agent",
            "card_id": "one", "operation": operation, **fields}}


def test_view_create_update_close_are_display_only_and_keep_first_character():
    alice, bob = Manager(), Manager()
    managers = {"Alice": alice, "Bob": bob}

    async def run():
        assert await deliver_plugin_card(event("create", title="Job", html="Ready"), managers, "Alice")
        update = event("update", title="Working", actions={})
        update["lanlan_name"] = "Bob"
        assert await deliver_plugin_card(update, managers, "Bob")
        assert await deliver_plugin_card(event("close"), managers, "Bob")
        assert not await deliver_plugin_card(event("update", html="Late"), {"Bob": bob}, "Bob")

    asyncio.run(run())
    assert not bob.websocket.frames
    frames = alice.websocket.frames
    assert [frame["type"] for frame in frames] == ["plugin_view"] * 3
    assert frames[0]["view"]["summary"] == "Job"
    assert frames[1]["view"] == {"type": "html_card", "presentation": "agent", "operation": "update",
                                 "cardId": "one", "pluginId": "demo", "targetLanlan": "Alice",
                                 "title": "Working", "actions": {}}
    assert frames[2]["view"] == {"type": "html_card", "presentation": "agent", "operation": "close",
                                 "cardId": "one", "pluginId": "demo", "targetLanlan": "Alice"}


@pytest.mark.parametrize("operation", ["update", "close"])
def test_unknown_view_operations_do_not_choose_a_new_default(operation):
    bob = Manager()
    assert not asyncio.run(deliver_plugin_card(event(operation), {"Bob": bob}, "Bob"))
    assert not bob.websocket.frames


def test_view_routing_is_scoped_by_plugin_and_does_not_fallback_offline():
    alice, bob = Manager(), Manager()
    first = event("create", title="Job", html="Ready", summary="")
    first["lanlan_name"] = "Alice"
    assert not asyncio.run(deliver_plugin_card(first, {"Bob": bob}, "Bob"))
    assert asyncio.run(deliver_plugin_card(first, {"Alice": alice, "Bob": bob}, "Bob"))
    second = event("create", title="Other job", html="Other")
    second["plugin_id"] = "other"
    assert asyncio.run(deliver_plugin_card(second, {"Alice": alice, "Bob": bob}, "Bob"))
    assert alice.websocket.frames[0]["view"]["summary"] == ""
    assert bob.websocket.frames[0]["view"]["pluginId"] == "other"


@pytest.mark.parametrize("fields", [
    {"presentation": "unknown"}, {"title": 123}, {"html": []},
    {"actions": {"go": {}}}, {"operation": "show"},
    {"presentation": "chat", "operation": "close"},
])
def test_invalid_view_payloads_do_not_reach_frontend(fields):
    alice = Manager()
    payload = event("create", title="Job", html="Ready")
    payload["card"].update(fields)
    assert not asyncio.run(deliver_plugin_card(payload, {"Alice": alice}, "Alice"))
    assert not alice.websocket.frames


def test_view_delivery_is_best_effort_without_a_connected_socket():
    alice = Manager()
    alice.websocket.client_state = WebSocketState.DISCONNECTED
    assert not asyncio.run(deliver_plugin_card(event("create", title="Job", html="Ready"), {"Alice": alice}, "Alice"))
    assert not alice.websocket.frames

    async def fail_send(frame):
        raise RuntimeError("socket closed during send")

    alice.websocket.client_state = WebSocketState.CONNECTED
    alice.websocket.send_json = fail_send
    assert not asyncio.run(deliver_plugin_card(event("close"), {"Alice": alice}, "Alice"))


def test_chat_churn_cannot_evict_a_live_untargeted_view():
    alice, bob = Manager(), Manager()

    async def accept_chat(*args, **kwargs):
        return True

    bob.render_chat_blocks = accept_chat
    managers = {"Alice": alice, "Bob": bob}

    async def run():
        assert await deliver_plugin_card(event("create", title="Long job", html="Ready"), managers, "Alice")
        for index in range(1024):
            assert await deliver_plugin_card({"plugin_id": "chat-producer", "card": {
                "card_id": str(index), "operation": "create", "html": "Message", "summary": "Message",
            }}, managers, "Bob")
        assert len(_targets) == 512
        assert len(_view_targets) == len(_active_views) == 1
        assert await deliver_plugin_card(event("update", html="Still working"), managers, "Bob")
        assert await deliver_plugin_card(event("close"), managers, "Bob")
        assert not _view_targets and not _active_views
        assert not await deliver_plugin_card(event("update", html="Late result"), managers, "Bob")

    asyncio.run(run())
    assert len(alice.websocket.frames) == 3
    assert not bob.websocket.frames
    assert all(frame["view"]["targetLanlan"] == "Alice" for frame in alice.websocket.frames)


def test_view_replacement_reclaims_routes_and_stale_handles_do_not_regrow_them():
    alice, bob = Manager(), Manager()
    managers = {"Alice": alice, "Bob": bob}

    async def run():
        other = event("create", title="Other role", html="Ready")
        other["card"]["card_id"] = "bob-view"
        assert await deliver_plugin_card(other, managers, "Bob")
        for index in range(1024):
            created = event("create", title="Replacement", html="Ready")
            created["card"]["card_id"] = str(index)
            assert await deliver_plugin_card(created, managers, "Alice")
        assert len(_view_targets) == len(_active_views) == 2
        assert not _targets, "Agent routing must not consume chat cache entries"
        for operation in ("update", "close"):
            stale = event(operation, html="Old completion")
            stale["card"]["card_id"] = "0"
            assert not await deliver_plugin_card(stale, managers, "Bob")
            # Recovered handles with an explicit target may still send, but the
            # frontend ignores stale IDs and routing must not retain them again.
            stale["lanlan_name"] = "Alice"
            assert await deliver_plugin_card(stale, managers, "Bob")
        assert len(_view_targets) == len(_active_views) == 2
        latest = event("close")
        latest["card"]["card_id"] = "1023"
        assert await deliver_plugin_card(latest, managers, "Bob")
        assert _view_targets == {("demo", "bob-view"): "Bob"}
        assert _active_views == {("demo", "Bob"): "bob-view"}

    asyncio.run(run())


def test_untargeted_update_and_close_wait_for_an_in_flight_create():
    # The event bus schedules each message as its own task; operations that
    # follow a create must not read routing before its send has finished.
    alice = Manager()
    managers = {"Alice": alice}

    async def run():
        release = asyncio.Event()
        send = alice.websocket.send_json

        async def slow_send(frame):
            await release.wait()
            await send(frame)

        alice.websocket.send_json = slow_send
        tasks = [asyncio.create_task(deliver_plugin_card(payload, managers, "Alice")) for payload in (
            event("create", title="Job", html="Ready"), event("update", html="Done"), event("close"))]
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.gather(*tasks) == [True, True, True]

    asyncio.run(run())
    assert [frame["view"]["operation"] for frame in alice.websocket.frames] == ["create", "update", "close"]
    assert not _view_targets and not _active_views and not _card_locks


def test_concurrent_replacements_keep_the_latest_view_active():
    # Different card IDs share one AgentHUD slot, so a replacement that arrives
    # while the previous create is still sending must not be overwritten by it.
    alice = Manager()
    managers = {"Alice": alice}

    async def run():
        release = asyncio.Event()
        send = alice.websocket.send_json

        async def gated_send(frame):
            if frame["view"]["cardId"] == "old":
                await release.wait()
            await send(frame)

        alice.websocket.send_json = gated_send
        payloads = []
        for card_id in ("old", "new"):
            payload = event("create", title=card_id, html="Ready")
            payload["card"]["card_id"] = card_id
            payloads.append(payload)
        tasks = [asyncio.create_task(deliver_plugin_card(payload, managers, "Alice")) for payload in payloads]
        for _ in range(5):
            await asyncio.sleep(0)
        release.set()
        assert await asyncio.gather(*tasks) == [True, True]

    asyncio.run(run())
    assert [frame["view"]["cardId"] for frame in alice.websocket.frames] == ["old", "new"]
    assert _active_views == {("demo", "Alice"): "new"}
    assert _view_targets == {("demo", "new"): "Alice"}
    assert not _card_locks


def test_failed_replacement_and_close_preserve_the_previous_route_for_retry():
    alice = Manager()
    managers = {"Alice": alice}

    async def run():
        assert await deliver_plugin_card(event("create", title="Job", html="Ready"), managers, "Alice")
        send = alice.websocket.send_json

        async def fail_send(frame):
            raise RuntimeError("socket unavailable")

        alice.websocket.send_json = fail_send
        replacement = event("create", title="Replacement", html="New")
        replacement["card"]["card_id"] = "replacement"
        assert not await deliver_plugin_card(replacement, managers, "Alice")
        assert not await deliver_plugin_card(event("close"), managers, None)
        assert _view_targets == {("demo", "one"): "Alice"}
        assert _active_views == {("demo", "Alice"): "one"}
        alice.websocket.send_json = send
        assert await deliver_plugin_card(event("update", html="Retry"), managers, None)
        assert await deliver_plugin_card(event("close"), managers, None)
        assert not _view_targets and not _active_views

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Merged from test_chat_card_delivery.py
# ---------------------------------------------------------------------------

import asyncio

from main_logic.plugin_cards import _targets, deliver_plugin_card


class _ChatCardManager:
    def __init__(self):
        self.frames = []

    async def render_chat_blocks(self, blocks, **kwargs):
        self.frames.append((blocks, kwargs))
        return True


def test_untargeted_updates_remain_with_original_character():
    _targets.clear()
    alice, bob = _ChatCardManager(), _ChatCardManager()
    managers = {"Alice": alice, "Bob": bob}
    event = {"plugin_id": "demo", "card": {"type": "html_card", "card_id": "one",
             "operation": "create", "html": "Hello", "summary": "Hello"}}
    assert asyncio.run(deliver_plugin_card(event, managers, "Alice"))
    event["card"] = {"card_id": "one", "operation": "update", "html": "Updated"}
    assert asyncio.run(deliver_plugin_card(event, managers, "Bob"))
    assert len(alice.frames) == 2 and not bob.frames
    assert alice.frames[1][0][0]["targetLanlan"] == "Alice"
    assert "summary" not in alice.frames[1][0][0]
    # Missing original character must not cause a cross-character fallback.
    assert not asyncio.run(deliver_plugin_card(event, {"Bob": bob}, "Bob"))
    _targets.clear()


def test_targeted_create_and_unknown_update_do_not_fallback():
    _targets.clear()
    bob = _ChatCardManager()
    event = {"plugin_id": "demo", "lanlan_name": "Alice", "card": {
        "card_id": "two", "operation": "create", "html": "Hi", "summary": "Hi"}}
    assert not asyncio.run(deliver_plugin_card(event, {"Bob": bob}, "Bob"))
    event.pop("lanlan_name")
    event["card"]["operation"] = "update"
    assert not asyncio.run(deliver_plugin_card(event, {"Bob": bob}, "Bob"))
