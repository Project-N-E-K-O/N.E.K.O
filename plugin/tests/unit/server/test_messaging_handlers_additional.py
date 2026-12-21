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

    def _raise_delete(_: str) -> bool:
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
        lambda _: True,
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

    def _get_config(plugin_id: str) -> dict[str, object]:
        assert plugin_id == "p1"
        return {"config": {"k": 1}}

    monkeypatch.setattr(
        plugin_config_module,
        "load_plugin_config",
        _get_config,
    )
    await _invoke(plugin_config_module.handle_plugin_config_get, {'from_plugin': 'p1', 'request_id': 'r4'}, send)
    assert send.calls[-1][2] == {"config": {"k": 1}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_update_returns_memory_only_payload_before_persistence_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from plugin.server.application.config import command_service as command_service_mod
    from plugin.server.infrastructure.config_storage import ConfigCommitGuard

    send = _Recorder()
    started = threading.Event()
    release = threading.Event()
    done = threading.Event()

    def _stuck_update(
        plugin_id: str,
        updates: dict[str, object],
        *,
        commit_guard: ConfigCommitGuard | None = None,
    ) -> dict[str, object]:
        assert plugin_id == "p1"
        assert updates == {"feature": {"enabled": True}}
        assert commit_guard is not None
        started.set()
        try:
            release.wait(timeout=1.0)
            return commit_guard.commit(lambda: {"config": {"feature": {"enabled": True}}})
        finally:
            done.set()

    monkeypatch.setattr(
        command_service_mod,
        "infrastructure_update_plugin_config",
        _stuck_update,
    )

    try:
        await asyncio.wait_for(
            _invoke(plugin_config_module.handle_plugin_config_update, {'from_plugin': 'p1', 'request_id': 'r-timeout', 'updates': {'feature': {'enabled': True}}, 'timeout': 0.05}, send),
            timeout=0.5,
        )
    finally:
        release.set()
        await asyncio.to_thread(done.wait, 1.0)

    assert started.is_set()
    to_plugin, request_id, result, error, timeout = send.calls[-1]
    assert to_plugin == "p1"
    assert request_id == "r-timeout"
    assert result is None
    assert timeout == 0.05
    assert error == {
        "code": "PERSISTENCE_TIMEOUT",
        "message": "Config persistence timed out; update was not applied",
        "details": None,
    }


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_plugin_config_replace_uses_replace_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.config import command_service as command_service_mod

    send = _Recorder()

    def _replace(
        plugin_id: str,
        config: dict[str, object],
        *,
        commit_guard: object = None,
    ) -> dict[str, object]:
        assert plugin_id == "p1"
        assert config == {"replacement": {"enabled": True}}
        assert commit_guard is not None
        return {"config": config}

    monkeypatch.setattr(
        command_service_mod,
        "infrastructure_replace_plugin_config",
        _replace,
    )
    monkeypatch.setattr(
        plugin_config_module,
        "resolve_plugin_config",
        lambda _plugin_id, **_kwargs: {
            "effective_config": {"replacement": {"enabled": True}},
        },
    )

    await _invoke(plugin_config_module.handle_plugin_config_replace, {'from_plugin': 'p1', 'request_id': 'r-replace', 'config': {'replacement': {'enabled': True}}}, send)

    res = send.calls[-1][2]
    assert isinstance(res, dict)
    assert res["config"] == {"replacement": {"enabled": True}}
    assert res["full_config"] == {"replacement": {"enabled": True}}
    assert isinstance(res["config_fingerprint"], str) and res["config_fingerprint"].startswith("sha256:")
    assert res["fingerprint"] == res["config_fingerprint"]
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

    from plugin.server.application.config import command_service as command_service_mod

    def _upsert(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"upserted": {k: v for k, v in kwargs.items() if k != "commit_guard"}}

    def _delete(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"removed": True, "profile": kwargs["profile_name"]}

    def _activate(**kwargs: object) -> dict[str, object]:
        assert kwargs.get("commit_guard") is not None
        return {"config_profiles": {"active": kwargs["profile_name"]}}

    monkeypatch.setattr(command_service_mod, "infrastructure_upsert_profile_config", _upsert)
    monkeypatch.setattr(command_service_mod, "infrastructure_delete_profile_config", _delete)
    monkeypatch.setattr(command_service_mod, "infrastructure_set_active_profile", _activate)
    monkeypatch.setattr(
        plugin_config_module,
        "resolve_plugin_config",
        lambda _plugin_id, **_kwargs: {
            "effective_config": {"k": 1},
            "config_fingerprint": "sha256:resolved",
        },
    )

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
    assert send.calls[-1][2]["full_config"] == {"k": 1}
    assert send.calls[-1][2]["config_fingerprint"] == "sha256:resolved"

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
    assert send.calls[-1][2]["config_profiles"] == {"active": "home"}
    assert send.calls[-1][2]["full_config"] == {"k": 1}
    assert send.calls[-1][2]["config_fingerprint"] == "sha256:resolved"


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
    import threading
    import time
    from plugin.server.application.config import command_service as command_service_mod
    from plugin.server.infrastructure.config_storage import ConfigCommitGuard

    send = _Recorder()
    release = threading.Event()
    done = threading.Event()

    def _stuck_profile_op(**kwargs: object) -> dict[str, object]:
        commit_guard = kwargs["commit_guard"]
        assert isinstance(commit_guard, ConfigCommitGuard)
        try:
            release.wait(timeout=1.0)
            return commit_guard.commit(lambda: {})
        finally:
            done.set()

    monkeypatch.setattr(command_service_mod, "infrastructure_upsert_profile_config", _stuck_profile_op)
    monkeypatch.setattr(command_service_mod, "infrastructure_delete_profile_config", _stuck_profile_op)
    monkeypatch.setattr(command_service_mod, "infrastructure_set_active_profile", _stuck_profile_op)

    for req_id, handler, extra in (
        ("r-t1", plugin_config_module.handle_plugin_config_profile_upsert, {"config": {"k": 1}}),
        ("r-t2", plugin_config_module.handle_plugin_config_profile_delete, {}),
        ("r-t3", plugin_config_module.handle_plugin_config_profile_activate, {}),
    ):
        release.clear()
        done.clear()
        try:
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
        finally:
            release.set()
            await asyncio.to_thread(done.wait, 1.0)


# ---------------------------------------------------------------------------
# Merged from test_request_common.py
# ---------------------------------------------------------------------------

import math

import pytest

from plugin.server.messaging.handlers.common import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    coerce_timeout,
)


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (True, DEFAULT_TIMEOUT_SECONDS),
        (False, DEFAULT_TIMEOUT_SECONDS),
        (0, DEFAULT_TIMEOUT_SECONDS),
        (-1, DEFAULT_TIMEOUT_SECONDS),
        (1, 1.0),
        (10.5, 10.5),
        ("bad", DEFAULT_TIMEOUT_SECONDS),
    ],
)
def test_coerce_timeout_basic(raw: object, expected: float) -> None:
    assert coerce_timeout(raw) == expected


@pytest.mark.plugin_unit
def test_coerce_timeout_clamps_upper_bound() -> None:
    assert coerce_timeout(MAX_TIMEOUT_SECONDS + 1000) == MAX_TIMEOUT_SECONDS


@pytest.mark.plugin_unit
@pytest.mark.parametrize("raw", [math.inf, -math.inf, math.nan])
def test_coerce_timeout_rejects_non_finite(raw: float) -> None:
    assert coerce_timeout(raw) == DEFAULT_TIMEOUT_SECONDS
