"""Synthetic, local role admission and lifecycle tests. No running server needed."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from main_logic.role_runtime import composition, runtime, settings

pytestmark = pytest.mark.unit


def manager(name="A"):
    return SimpleNamespace(
        lanlan_name=name,
        character_basic_config={
            "A": {"_reserved": {"character_uid": "a" * 32}},
            "B": {"_reserved": {"character_uid": "b" * 32}},
        },
    )


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")


def test_default_installs_one_role_without_enabling_optional_models(monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    monkeypatch.setattr(settings, "_reasoner_factory", lambda: pytest.fail("unexpected model"))
    installed = []
    monkeypatch.setattr(composition, "install", installed.append)
    role = manager()
    runtime.interrupt(role)
    assert not installed
    owner = runtime.get_runtime(role)
    assert owner is not None and owner.current()
    assert runtime.get_runtime(role) is owner and installed == [owner]
    assert not settings.proposals_enabled() and settings.configured_reasoner() is None


def test_disabled_and_unrecognized_switches_do_not_install(monkeypatch):
    role = manager()
    monkeypatch.setattr(composition, "install", lambda _: pytest.fail("unexpected installation"))
    for value in ("", "0", "false", "unknown", "2"):
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", value)
        runtime.interrupt(role)
        assert runtime.get_runtime(role) is None
        assert not hasattr(role, "_role_runtime")
    for value in ("1", " on ", "TRUE", "Yes"):
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", value)
        assert settings.enabled()


def test_reasoning_switches_follow_parent_without_starting_a_model(monkeypatch):
    calls = []
    monkeypatch.setattr(settings, "_reasoner_factory", None)
    monkeypatch.delenv("NEKO_OFFLINE_REVIEW", raising=False)
    monkeypatch.setenv("NEKO_DELIBERATION_PROPOSALS", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "0")
    settings.configure_reasoner_factory(lambda: calls.append(True) or "synthetic")
    assert not settings.proposals_enabled() and settings.configured_reasoner() is None
    assert not calls
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    assert settings.proposals_enabled() and settings.configured_reasoner() == "synthetic"
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert not settings.proposals_enabled() and settings.configured_reasoner() is None
    assert calls == [True]


def test_requires_a_unique_existing_role_uid_and_ignores_the_default():
    role = manager("B")
    role.her_name = "A"
    profile = role.character_basic_config["B"]["_reserved"]
    for uid in (None, "", "B", "a" * 32):
        profile["character_uid"] = uid
        assert runtime.get_runtime(role) is None
        assert profile == {"character_uid": uid}
    profile["character_uid"] = "b" * 32
    owner = runtime.get_runtime(role)
    assert owner.kernel.role_id == "b" * 32
    profile["character_uid"] = "c" * 32
    assert not owner.current()
    assert runtime.get_runtime(role) is None
    assert owner.closed
    assert runtime.get_runtime(role) is None


def test_reconnecting_and_replacing_a_manager_are_different(monkeypatch):
    installed = []

    def install(owner):
        assert runtime.get_runtime(owner.manager) is owner
        assert owner.current() and owner.kernel.reader_info(owner.root)
        installed.append(owner)
        item = owner.attach("thing", object())
        assert owner.component("thing") is item
        with pytest.raises(ValueError):
            owner.attach("thing", object())
        with pytest.raises(ValueError):
            owner.attach("duplicate", item)

    monkeypatch.setattr(composition, "install", install)
    a, b = manager("A"), manager("B")
    first, second = runtime.get_runtime(a), runtime.get_runtime(b)
    assert first.kernel is not second.kernel
    assert first.component("thing") is not second.component("thing")
    a.session = object()
    a.her_name = "B"
    assert runtime.get_runtime(a) is first
    assert runtime.get_runtime(b) is second
    runtime.interrupt(a)
    assert (first.input_revision, second.input_revision) == (1, 0)
    runtime.retire(a)
    assert first.closed and first.component("thing") is None
    assert runtime.get_runtime(a) is None
    assert second.current() and runtime.get_runtime(b) is second
    replacement = runtime.get_runtime(manager("A"))
    assert replacement.kernel.role_id == first.kernel.role_id
    assert replacement.kernel is not first.kernel
    assert replacement.input_revision == 0
    assert installed == [first, second, replacement]
    asyncio.run(runtime.close_all([a, b, replacement.manager]))
    assert all(owner.closed for owner in installed)


def test_partial_installation_is_rolled_back_and_retry_installs_once(monkeypatch):
    async def example():
        calls = []
        role = manager()

        async def drain():
            calls.append("drain")

        def broken(owner):
            owner.attach("partial", SimpleNamespace(revoke=lambda: calls.append("revoke"), aclose=drain))
            raise ImportError("synthetic installation error")

        monkeypatch.setattr(composition, "install", broken)
        with pytest.raises(ImportError, match="synthetic installation"):
            runtime.get_runtime(role)
        assert not hasattr(role, "_role_runtime")
        assert calls == ["revoke"]
        monkeypatch.setattr(composition, "install", lambda owner: owner.attach("fresh", object()))
        owner = runtime.get_runtime(role)
        assert owner.current() and owner.component("partial") is None
        await runtime.close_all([role])
        assert calls == ["revoke", "drain"]

    asyncio.run(example())


@pytest.mark.parametrize("rebuild", [False, True])
def test_synchronous_install_failure_drains_after_retire_or_rebuild(monkeypatch, rebuild):
    role, revoked, drained = manager(), [], []

    def install(owner):
        label = len(revoked)

        async def drain():
            await asyncio.sleep(0)
            drained.append(label)

        owner.attach("part", SimpleNamespace(revoke=lambda: revoked.append(label), aclose=drain))
        if label < 2:
            raise RuntimeError("partial install")

    monkeypatch.setattr(composition, "install", install)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="partial install"):
            runtime.get_runtime(role)
        assert not hasattr(role, "_role_runtime")
    assert revoked == [0, 1] and drained == []
    if rebuild:
        assert runtime.get_runtime(role).current()
    runtime.retire(role)
    runtime.retire(role)
    expected = [0, 1, 2] if rebuild else [0, 1]
    assert revoked == expected and drained == []

    async def shutdown():
        await asyncio.gather(runtime.close_all([role]), runtime.close_all([role]))
        await runtime.close_all([role])

    asyncio.run(shutdown())
    assert sorted(drained) == expected
    assert revoked == expected
    assert not getattr(role, "_deferred_role_closes", None)


def test_repeated_shutdown_drains_components_once_in_reverse_order():
    async def example():
        a, b = manager(), manager("B")
        first, second = runtime.get_runtime(a), runtime.get_runtime(b)
        calls = []

        def attach(name):
            async def drain():
                await asyncio.sleep(0)
                calls.append(name + "-drain")

            first.attach(name, SimpleNamespace(
                interrupt=lambda: calls.append(name + "-input"),
                revoke=lambda: calls.append(name + "-stop"),
                aclose=drain,
            ))

        attach("base")
        attach("leaf")
        runtime.interrupt(a)
        runtime.retire(a)
        runtime.retire(a)
        assert calls == ["leaf-input", "base-input", "leaf-stop", "base-stop"]
        assert second.current()
        runtime.begin_shutdown([a, b])
        assert not first.current() and not second.current()
        await asyncio.gather(runtime.close_all([a, b]), first.aclose())
        assert calls[4:] == ["leaf-drain", "base-drain"]

    asyncio.run(example())


def test_manager_shutdown_retires_only_its_attached_role():
    from main_logic.core import LLMSessionManager

    role = LLMSessionManager.__new__(LLMSessionManager)
    role.__dict__.update(vars(manager()), _idle_session_reset_task=None)
    first, second = runtime.get_runtime(role), runtime.get_runtime(manager("B"))
    role.shutdown()
    role.shutdown()
    assert first.closed and runtime.get_runtime(role) is None
    assert second.current()
    asyncio.run(runtime.close_all([role, second.manager]))


@pytest.mark.parametrize("page", ["index", "chat", "character_card_manager"])
def test_window_binding_requires_server_opt_in(monkeypatch, page):
    from pathlib import Path

    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[2]))
    env.globals.update(vrm_defaults={}, react_chat_asset_version="synthetic")
    template = env.get_template(f"templates/{page}.html")
    marker = 'data-neko-role-runtime="1"'
    assert marker not in template.render()
    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    assert template.render(role_runtime_enabled=settings.enabled).count(marker) == 1
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert marker not in template.render(role_runtime_enabled=settings.enabled)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "yes")
    assert template.render(role_runtime_enabled=settings.enabled).count(marker) == 1
