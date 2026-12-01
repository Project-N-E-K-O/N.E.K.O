from __future__ import annotations

import asyncio

import pytest

from plugin.server.application.bus import subscription_service as bus_subscription_service_module
from plugin.server.domain.errors import ServerDomainError
from plugin.server.messaging.handlers import bus_delete as bus_delete_module
from plugin.server.messaging.handlers import bus_subscribe as bus_subscribe_module
from plugin.server.messaging.handlers import plugin_config as plugin_config_module
from tests.plugin_handler_rpc import invoke_handler as _invoke


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object, object, float]] = []

    def __call__(
        self,
        to_plugin: str,
        request_id: str,
        result: object,
        error: object,
        timeout: float = 10.0,
    ) -> None:
        self.calls.append((to_plugin, request_id, result, error, timeout))


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_bus_subscribe_and_unsubscribe_error_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()
    subscribe_calls: list[dict[str, object]] = []

    def _subscribe(**kwargs: object) -> dict[str, object]:
        subscribe_calls.append(dict(kwargs))
        return {"ok": True, "sub_id": "s1"}

    monkeypatch.setattr(
        bus_subscribe_module.bus_subscription_service,
        "subscribe",
        _subscribe,
    )
    await _invoke(bus_subscribe_module.handle_bus_subscribe, {'from_plugin': 'p1', 'request_id': 'r1', 'bus': 'events', 'plan': {'kind': 'get'}}, send)
    assert send.calls[-1][2] == {"ok": True, "sub_id": "s1"}
    assert "plan" not in subscribe_calls[-1]

    def _raise_subscribe(**_: object) -> object:
        raise ServerDomainError(code="E", message="subscribe failed", status_code=400, details={})

    monkeypatch.setattr(
        bus_subscribe_module.bus_subscription_service,
        "subscribe",
        _raise_subscribe,
    )
    await _invoke(bus_subscribe_module.handle_bus_subscribe, {'from_plugin': 'p1', 'request_id': 'r2', 'bus': 'events'}, send)
    assert send.calls[-1][3]["message"] == "subscribe failed"

    monkeypatch.setattr(
        bus_subscribe_module.bus_subscription_service,
        "unsubscribe",
        lambda **_: {"ok": True},
    )
    await _invoke(bus_subscribe_module.handle_bus_unsubscribe, {'from_plugin': 'p1', 'request_id': 'r3', 'bus': 'events', 'sub_id': 's1'}, send)
    assert send.calls[-1][2] == {"ok": True}


@pytest.mark.plugin_unit
def test_bus_subscription_service_does_not_store_replay_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def _capture(bus: str, sub_id: str, info: dict[str, object]) -> None:
        captured.update(bus=bus, sub_id=sub_id, info=info)

    monkeypatch.setattr(bus_subscription_service_module, "new_sub_id", lambda: "s1")
    monkeypatch.setattr(bus_subscription_service_module.state, "add_bus_subscription", _capture)
    monkeypatch.setattr(bus_subscription_service_module.state, "get_bus_rev", lambda _bus: 7)

    result = bus_subscription_service_module.BusSubscriptionService().subscribe(
        from_plugin="p1",
        bus="events",
        deliver="delta",
        rules=["add", "change"],
        debounce_ms=25,
        timeout=2.0,
    )

    assert result == {"ok": True, "sub_id": "s1", "bus": "events", "rev": 7}
    assert captured["info"] == {
        "from_plugin": "p1",
        "bus": "events",
        "rules": ["add", "change"],
        "deliver": "delta",
        "debounce_ms": 25,
        "timeout": 2.0,
    }


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_bus_delete_validation_and_domain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    await _invoke(bus_delete_module.handle_message_del, {'from_plugin': 'p1', 'request_id': 'r1'}, send)
    assert send.calls[-1][3]["message"] == "message_id is required"

    def _raise_delete(_: str, *, from_plugin: str | None = None) -> bool:
        raise ServerDomainError(code="E", message="delete failed", status_code=500, details={})

    monkeypatch.setattr(
        bus_delete_module.bus_mutation_service,
        "delete_event",
        _raise_delete,
    )
    await _invoke(bus_delete_module.handle_event_del, {'from_plugin': 'p1', 'request_id': 'r2', 'event_id': 'e1'}, send)
    assert send.calls[-1][3]["message"] == "delete failed"

    monkeypatch.setattr(
        bus_delete_module.bus_mutation_service,
        "delete_lifecycle",
        lambda _, **_kw: True,
    )
    await _invoke(bus_delete_module.handle_lifecycle_del, {'from_plugin': 'p1', 'request_id': 'r3', 'lifecycle_id': 'l1'}, send)
    assert send.calls[-1][2] == {"deleted": True, "lifecycle_id": "l1"}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_scope_and_payload_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    send = _Recorder()

    await _invoke(plugin_config_module.handle_plugin_config_get, {'from_plugin': 'p1', 'request_id': 'r1', 'plugin_id': 'p2'}, send)
    assert send.calls[-1][3]["message"] == "Permission denied: can only access own config"

    await _invoke(plugin_config_module.handle_plugin_config_update, {'from_plugin': 'p1', 'request_id': 'r2', 'updates': 'bad'}, send)
    assert send.calls[-1][3]["message"] == "Invalid updates: must be a dict"

    await _invoke(plugin_config_module.handle_plugin_config_effective_get, {'from_plugin': 'p1', 'request_id': 'r3', 'profile_name': ' '}, send)
    assert send.calls[-1][3]["message"] == "Invalid profile_name"

    async def _get_config(*, plugin_id: str) -> dict[str, object]:
        assert plugin_id == "p1"
        return {"config": {"k": 1}}

    monkeypatch.setattr(
        plugin_config_module.config_query_service,
        "get_plugin_config",
        _get_config,
    )
    await _invoke(plugin_config_module.handle_plugin_config_get, {'from_plugin': 'p1', 'request_id': 'r4'}, send)
    assert send.calls[-1][2] == {"config": {"k": 1}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_update_returns_memory_only_payload_before_persistence_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _Recorder()
    started = asyncio.Event()

    async def _stuck_update(
        *,
        plugin_id: str,
        updates: object,
        commit_guard: object,
    ) -> dict[str, object]:
        assert plugin_id == "p1"
        assert updates == {"feature": {"enabled": True}}
        assert commit_guard is not None
        started.set()
        await asyncio.sleep(10)
        return {"config": {"feature": {"enabled": True}}}

    monkeypatch.setattr(
        plugin_config_module.config_command_service,
        "update_plugin_config",
        _stuck_update,
    )

    await asyncio.wait_for(
        _invoke(plugin_config_module.handle_plugin_config_update, {'from_plugin': 'p1', 'request_id': 'r-timeout', 'updates': {'feature': {'enabled': True}}, 'timeout': 0.05}, send),
        timeout=0.5,
    )

    assert started.is_set()
    to_plugin, request_id, result, error, timeout = send.calls[-1]
    assert to_plugin == "p1"
    assert request_id == "r-timeout"
    assert error is None
    assert timeout == 0.05
    assert result == {
        "success": False,
        "plugin_id": "p1",
        "config": {"feature": {"enabled": True}},
        "requires_reload": False,
        "persisted": False,
        "message": "Config persistence timed out; update is applied in plugin memory only",
    }


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_replace_uses_replace_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _Recorder()

    async def _replace(
        *,
        plugin_id: str,
        config: object,
        commit_guard: object,
    ) -> dict[str, object]:
        assert plugin_id == "p1"
        assert config == {"replacement": {"enabled": True}}
        assert commit_guard is not None
        return {"config": config}

    monkeypatch.setattr(
        plugin_config_module.config_command_service,
        "replace_plugin_config",
        _replace,
    )

    await _invoke(plugin_config_module.handle_plugin_config_replace, {'from_plugin': 'p1', 'request_id': 'r-replace', 'config': {'replacement': {'enabled': True}}}, send)

    assert send.calls[-1][2] == {"config": {"replacement": {"enabled": True}}}
    assert send.calls[-1][3] is None


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_profile_write_handlers_enforce_scope_and_delegate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _Recorder()

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_upsert,
        {"from_plugin": "p1", "request_id": "r1", "plugin_id": "p2", "profile_name": "work", "config": {}},
        send,
    )
    assert send.calls[-1][3]["code"] == "PERMISSION_DENIED"

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_delete,
        {"from_plugin": "p1", "request_id": "r2", "plugin_id": "p2", "profile_name": "work"},
        send,
    )
    assert send.calls[-1][3]["code"] == "PERMISSION_DENIED"

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_activate,
        {"from_plugin": "p1", "request_id": "r3", "plugin_id": "p2", "profile_name": "work"},
        send,
    )
    assert send.calls[-1][3]["code"] == "PERMISSION_DENIED"

    async def _upsert(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"upserted": {k: v for k, v in kwargs.items() if k != "commit_guard"}}

    async def _delete(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"removed": True, "profile": kwargs["profile_name"]}

    async def _activate(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"config_profiles": {"active": kwargs["profile_name"]}}

    monkeypatch.setattr(plugin_config_module.config_command_service, "upsert_plugin_profile_config", _upsert)
    monkeypatch.setattr(plugin_config_module.config_command_service, "delete_plugin_profile_config", _delete)
    monkeypatch.setattr(plugin_config_module.config_command_service, "set_plugin_active_profile", _activate)

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_upsert,
        {"from_plugin": "p1", "request_id": "r4", "profile_name": "work", "config": {"k": 1}, "make_active": True},
        send,
    )
    assert send.calls[-1][2]["upserted"] == {
        "plugin_id": "p1",
        "profile_name": "work",
        "config": {"k": 1},
        "make_active": True,
    }

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_delete,
        {"from_plugin": "p1", "request_id": "r5", "profile_name": "work"},
        send,
    )
    assert send.calls[-1][2] == {"removed": True, "profile": "work"}

    await _invoke(
        plugin_config_module.handle_plugin_config_profile_activate,
        {"from_plugin": "p1", "request_id": "r6", "profile_name": "home"},
        send,
    )
    assert send.calls[-1][2] == {"config_profiles": {"active": "home"}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize("bad_name", ["../plugin", "..\\plugin", "nested/name", ".", ".."])
async def test_plugin_config_profile_handlers_reject_path_traversal_names(
    bad_name: str,
) -> None:
    send = _Recorder()
    await _invoke(
        plugin_config_module.handle_plugin_config_profile_upsert,
        {
            "from_plugin": "p1",
            "request_id": "r-bad-name",
            "profile_name": bad_name,
            "config": {"k": 1},
        },
        send,
    )
    err = send.calls[-1][3]
    assert err is not None
    assert err["code"] == "INVALID_ARGUMENT"


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_profile_handlers_cancel_on_deadline_and_return_persistence_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    send = _Recorder()

    async def _stuck_profile_op(**kwargs: object) -> dict[str, object]:
        commit_guard = kwargs["commit_guard"]
        assert commit_guard is not None
        await asyncio.sleep(10)
        return {}

    monkeypatch.setattr(plugin_config_module.config_command_service, "upsert_plugin_profile_config", _stuck_profile_op)
    monkeypatch.setattr(plugin_config_module.config_command_service, "delete_plugin_profile_config", _stuck_profile_op)
    monkeypatch.setattr(plugin_config_module.config_command_service, "set_plugin_active_profile", _stuck_profile_op)

    for req_id, handler, extra in (
        ("r-t1", plugin_config_module.handle_plugin_config_profile_upsert, {"config": {"k": 1}}),
        ("r-t2", plugin_config_module.handle_plugin_config_profile_delete, {}),
        ("r-t3", plugin_config_module.handle_plugin_config_profile_activate, {}),
    ):
        await _invoke(
            handler,
            {
                "from_plugin": "p1",
                "request_id": req_id,
                "profile_name": "work",
                "_request_deadline_monotonic": time.monotonic() + 0.05,
                **extra,
            },
            send,
        )
        assert send.calls[-1][3]["code"] == "PERSISTENCE_TIMEOUT"


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_bus_delete_enforces_ownership_without_tombstone_poisoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import deque
    from plugin.core.state import GlobalState
    from plugin.server.application.bus import mutation_service as mutation_module

    isolated_state = GlobalState()
    isolated_state._message_store = deque([
        {"message_id": "m-victim", "plugin_id": "victim"},
        {"message_id": "m-own", "plugin_id": "attacker"},
    ])
    isolated_state._event_store = deque([
        {"event_id": "e-victim", "plugin_id": "victim"},
        {"event_id": "e-own", "plugin_id": "attacker"},
    ])
    isolated_state._lifecycle_store = deque([
        {"lifecycle_id": "l-victim", "plugin_id": "victim"},
        {"lifecycle_id": "l-own", "plugin_id": "attacker"},
    ])
    monkeypatch.setattr(mutation_module, "state", isolated_state)

    send = _Recorder()
    for handler, field, val in (
        (bus_delete_module.handle_message_del, "message_id", "m-victim"),
        (bus_delete_module.handle_event_del, "event_id", "e-victim"),
        (bus_delete_module.handle_lifecycle_del, "lifecycle_id", "l-victim"),
    ):
        await _invoke(handler, {"from_plugin": "attacker", "request_id": "r1", field: val}, send)
        assert send.calls[-1][2] is None
        assert send.calls[-1][3]["code"] == "PERMISSION_DENIED"

    # Non-existent IDs must return deleted=False without poisoning tombstones.
    for handler, field, val in (
        (bus_delete_module.handle_message_del, "message_id", "m-ghost"),
        (bus_delete_module.handle_event_del, "event_id", "e-ghost"),
        (bus_delete_module.handle_lifecycle_del, "lifecycle_id", "l-ghost"),
    ):
        await _invoke(handler, {"from_plugin": "attacker", "request_id": "r2", field: val}, send)
        assert send.calls[-1][3] is None
        assert send.calls[-1][2] == {"deleted": False, field: val}

    assert "m-victim" not in isolated_state._deleted_message_ids
    assert "m-ghost" not in isolated_state._deleted_message_ids
    assert "e-victim" not in isolated_state._deleted_event_ids
    assert "e-ghost" not in isolated_state._deleted_event_ids
    assert "l-victim" not in isolated_state._deleted_lifecycle_ids
    assert "l-ghost" not in isolated_state._deleted_lifecycle_ids

    # Owner deletion succeeds.
    for handler, field, val in (
        (bus_delete_module.handle_message_del, "message_id", "m-own"),
        (bus_delete_module.handle_event_del, "event_id", "e-own"),
        (bus_delete_module.handle_lifecycle_del, "lifecycle_id", "l-own"),
    ):
        await _invoke(handler, {"from_plugin": "attacker", "request_id": "r3", field: val}, send)
        assert send.calls[-1][3] is None
        assert send.calls[-1][2] == {"deleted": True, field: val}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_bus_delete_handles_topic_store_envelopes_ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import deque
    from plugin.core.state import GlobalState
    from plugin.server.application.bus import mutation_service as mutation_module

    isolated_state = GlobalState()
    isolated_state._message_store = deque([
        {
            "payload": {"message_id": "m-env-victim", "plugin_id": "victim"},
            "index": {"id": "m-env-victim", "plugin_id": "victim"},
        },
        {
            "payload": {"message_id": "m-env-own", "plugin_id": "attacker"},
            "index": {"id": "m-env-own", "plugin_id": "attacker"},
        },
        {
            "index": {"id": "m-idx-own", "plugin_id": "attacker"},
        },
    ])
    monkeypatch.setattr(mutation_module, "state", isolated_state)

    send = _Recorder()
    await _invoke(
        bus_delete_module.handle_message_del,
        {"from_plugin": "attacker", "request_id": "r-env-1", "message_id": "m-env-victim"},
        send,
    )
    assert send.calls[-1][2] is None
    assert send.calls[-1][3]["code"] == "PERMISSION_DENIED"
    assert "m-env-victim" not in isolated_state._deleted_message_ids
    assert len(isolated_state._message_store) == 3

    for req_id, msg_id in (("r-env-2", "m-env-own"), ("r-env-3", "m-idx-own")):
        await _invoke(
            bus_delete_module.handle_message_del,
            {"from_plugin": "attacker", "request_id": req_id, "message_id": msg_id},
            send,
        )
        assert send.calls[-1][3] is None
        assert send.calls[-1][2] == {"deleted": True, "message_id": msg_id}

    remaining_ids = [GlobalState._extract_message_id(r) for r in isolated_state.list_message_records()]
    assert remaining_ids == ["m-env-victim"]


@pytest.mark.plugin_unit
@pytest.mark.parametrize("bus_name", ["messages", "events", "lifecycle", "runs", "export"])
def test_bus_unsubscribe_enforces_from_plugin_across_all_buses(
    monkeypatch: pytest.MonkeyPatch,
    bus_name: str,
) -> None:
    from plugin.core.state import GlobalState

    isolated_state = GlobalState()
    monkeypatch.setattr(bus_subscription_service_module, "state", isolated_state)

    svc = bus_subscription_service_module.BusSubscriptionService()
    sub = svc.subscribe(
        from_plugin="victim",
        bus=bus_name,
        deliver="delta",
        rules=[],
        debounce_ms=25,
        timeout=2.0,
    )
    sub_id = str(sub["sub_id"])

    # Attacker cannot remove victim's subscription.
    denied = svc.unsubscribe(from_plugin="attacker", bus=bus_name, sub_id=sub_id)
    assert denied["ok"] is False
    assert sub_id in isolated_state.get_bus_subscriptions(bus_name)

    # Owner can remove its own subscription.
    removed = svc.unsubscribe(from_plugin="victim", bus=bus_name, sub_id=sub_id)
    assert removed["ok"] is True
    assert sub_id not in isolated_state.get_bus_subscriptions(bus_name)


@pytest.mark.plugin_unit
def test_state_bus_delete_checks_ownership_atomically_without_poisoning_tombstones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core.state import GlobalState
    from plugin.server.application.bus import mutation_service as mutation_module
    from plugin.server.domain.errors import ServerDomainError

    isolated_state = GlobalState()
    monkeypatch.setattr(mutation_module, "state", isolated_state)
    svc = mutation_module.BusMutationService()

    # Mixed ownership records sharing the same ID must be rejected without
    # modifying the store or poisoning tombstones for subsequent writes.
    isolated_state.append_message_record({"message_id": "shared-m", "plugin_id": "caller", "content": "a"})
    isolated_state.append_message_record({"message_id": "shared-m", "plugin_id": "victim", "content": "b"})
    isolated_state.append_event_record({"event_id": "shared-e", "plugin_id": "caller", "type": "custom"})
    isolated_state.append_event_record({"event_id": "shared-e", "plugin_id": "victim", "type": "custom"})
    isolated_state.append_lifecycle_record({"lifecycle_id": "shared-l", "plugin_id": "caller", "type": "start"})
    isolated_state.append_lifecycle_record({"lifecycle_id": "shared-l", "plugin_id": "victim", "type": "start"})

    with pytest.raises(ServerDomainError) as msg_err:
        svc.delete_message("shared-m", from_plugin="caller")
    assert msg_err.value.code == "PERMISSION_DENIED"
    assert len(isolated_state.list_message_records()) == 2
    assert "shared-m" not in isolated_state._deleted_message_ids

    with pytest.raises(ServerDomainError) as ev_err:
        svc.delete_event("shared-e", from_plugin="caller")
    assert ev_err.value.code == "PERMISSION_DENIED"
    assert len(isolated_state.list_event_records()) == 2
    assert "shared-e" not in isolated_state._deleted_event_ids

    with pytest.raises(ServerDomainError) as lc_err:
        svc.delete_lifecycle("shared-l", from_plugin="caller")
    assert lc_err.value.code == "PERMISSION_DENIED"
    assert len(isolated_state.list_lifecycle_records()) == 2
    assert "shared-l" not in isolated_state._deleted_lifecycle_ids

    # Subsequent legitimate appends with the same IDs must not be silently dropped.
    isolated_state.append_message_record({"message_id": "shared-m", "plugin_id": "victim", "content": "c"})
    isolated_state.append_event_record({"event_id": "shared-e", "plugin_id": "victim", "type": "custom2"})
    isolated_state.append_lifecycle_record({"lifecycle_id": "shared-l", "plugin_id": "victim", "type": "stop"})
    assert len(isolated_state.list_message_records()) == 3
    assert len(isolated_state.list_event_records()) == 3
    assert len(isolated_state.list_lifecycle_records()) == 3

    # Non-existent ID with from_plugin must return False without recording a tombstone.
    assert svc.delete_message("missing-m", from_plugin="caller") is False
    assert "missing-m" not in isolated_state._deleted_message_ids
    assert svc.delete_event("missing-e", from_plugin="caller") is False
    assert "missing-e" not in isolated_state._deleted_event_ids
    assert svc.delete_lifecycle("missing-l", from_plugin="caller") is False
    assert "missing-l" not in isolated_state._deleted_lifecycle_ids


@pytest.mark.plugin_unit
def test_bus_mutation_service_maps_os_permission_error_to_delete_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain OS PermissionError must map to 500 *_DELETE_FAILED, not PERMISSION_DENIED."""
    from types import SimpleNamespace

    from plugin.server.application.bus import mutation_service as mutation_module

    def _raise_os_perm(*_args: object, **_kwargs: object) -> bool:
        raise PermissionError("disk permission denied")

    stub_state = SimpleNamespace(
        delete_message=_raise_os_perm,
        delete_event=_raise_os_perm,
        delete_lifecycle=_raise_os_perm,
    )
    monkeypatch.setattr(mutation_module, "state", stub_state)
    svc = mutation_module.BusMutationService()

    for method_name, expected_code in (
        ("delete_message", "MESSAGE_DELETE_FAILED"),
        ("delete_event", "EVENT_DELETE_FAILED"),
        ("delete_lifecycle", "LIFECYCLE_DELETE_FAILED"),
    ):
        with pytest.raises(ServerDomainError) as err:
            getattr(svc, method_name)("rec-1", from_plugin="caller")
        assert err.value.code == expected_code
        assert err.value.status_code == 500

