from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from plugin.config.schema import PluginModelRequirementSchema
from plugin.server.application.model_config_service import (
    ModelConfigService,
    host_slot_seed_id,
    load_model_requirements,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.model_config import SECRET_MASK, ModelSlot
from plugin.server.infrastructure.model_config_store import (
    CONFIG_FILENAME,
    ModelConfigStore,
)
from utils.file_utils import atomic_write_json


pytestmark = pytest.mark.plugin_unit


class TempConfigManager:
    def __init__(self, root):
        self.config_dir = root / "config"
        self.transactions = []

    def get_runtime_config_path(self, filename):
        return self.config_dir / filename

    def save_json_config(self, filename, data):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.get_runtime_config_path(filename), data)


@pytest.fixture
def host_api_unconfigured(monkeypatch):
    """Keep host_status resolution deterministic without touching real config."""
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())


@pytest.fixture
def config_env(tmp_path, monkeypatch, host_api_unconfigured):
    import utils.cloudsave_runtime as cloudsave

    cm = TempConfigManager(tmp_path)

    @contextmanager
    def writable_transaction(manager, **kwargs):
        assert manager is cm
        cm.transactions.append(kwargs)
        yield

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", writable_transaction)
    declarations = {
        "alpha": {"analysis": PluginModelRequirementSchema(label="Analysis", capabilities=["image_input"])},
        "beta": {"analysis": PluginModelRequirementSchema(label="Analysis")},
        "legacy": {},
    }

    def requirements(plugin_id):
        if plugin_id not in declarations:
            raise ServerDomainError("PLUGIN_NOT_FOUND", "Plugin not found", 404)
        return declarations[plugin_id]

    service = ModelConfigService(ModelConfigStore(cm), requirements)
    return cm, service, declarations


def slot_payload(**updates):
    return {
        "name": "Shared model",
        "protocol": "openai_chat",
        "base_url": "https://models.example/v1/",
        "model": "example-model",
        "api_key": "test-secret-key",
        "capabilities": ["text", "image_input", "streaming"],
        **updates,
    }


def test_first_list_seeds_default_host_slots_and_read_stays_read(config_env):
    cm, service, _ = config_env
    listed = service.list_slots()
    assert listed["schema_version"] == 1
    seeded = {slot["id"]: slot for slot in listed["slots"]}
    assert set(seeded) == {host_slot_seed_id("agent")}
    for slot in seeded.values():
        assert slot["source"] == "host_follow"
        assert slot["base_url"] == slot["model"] == slot["api_key"] == ""
        assert slot["host_status"]["configured"] is False
        assert slot["host_status"]["error_code"] == "host_api_not_configured"
    assert seeded[host_slot_seed_id("agent")]["host_api"] == "agent"
    # Plugins and task agents share this slot; it declares what the familiar
    # tier is configured for (tools and screenshots).
    assert seeded[host_slot_seed_id("agent")]["capabilities"] == ["text", "streaming", "tool_calling", "image_input"]
    assert cm.get_runtime_config_path(CONFIG_FILENAME).exists()
    # Seeding is a one-time write; later lists never touch the store again.
    writes = len(cm.transactions)
    assert service.list_slots() == listed
    assert len(cm.transactions) == writes
    assert service.get_bindings("legacy")["ready"] is True


def test_shared_slot_rename_and_secret_roundtrip_leave_core_config_untouched(config_env):
    cm, service, _ = config_env
    cm.config_dir.mkdir(parents=True)
    core_path = cm.config_dir / "core_config.json"
    original_core = b'{"coreApi":"free","agentModelId":"existing"}'
    core_path.write_bytes(original_core)

    created = service.create_slot(slot_payload())
    slot_id = created["id"]
    assert created["base_url"] == "https://models.example/v1"
    assert created["api_key"] == SECRET_MASK
    for plugin_id in ("alpha", "beta"):
        service.set_binding(plugin_id, "analysis", slot_id, 0)
    renamed = service.update_slot(slot_id, {"name": "Renamed"})
    assert renamed["id"] == slot_id
    assert len(renamed["bound_by"]) == 2
    assert service.get_bindings("alpha")["requirements"]["analysis"]["status"] == "bound"
    assert service.get_bindings("beta")["bindings"] == {"analysis": slot_id}
    assert "test-secret-key" not in json.dumps(service.list_slots())
    persisted = json.loads(cm.get_runtime_config_path(CONFIG_FILENAME).read_text())
    assert persisted["slots"][slot_id]["api_key"] == "test-secret-key"
    assert core_path.read_bytes() == original_core
    assert all(tx == {"operation": "save", "target": CONFIG_FILENAME} for tx in cm.transactions)


@pytest.mark.parametrize("key", [SECRET_MASK, "********", "******", "abcdef......wxyz", "prefix......suffix-extra"])
def test_opaque_keys_can_be_created_replaced_and_cleared(config_env, key):
    _, service, _ = config_env
    slot_id = service.create_slot(slot_payload(api_key=key))["id"]
    assert service.store.read().slots[slot_id].api_key == key
    assert service.get_slot(slot_id)["api_key_preview"] != key
    service.update_slot(slot_id, {"api_key": "old-key"})
    service.update_slot(slot_id, {"api_key": key})
    assert service.store.read().slots[slot_id].api_key == key
    service.update_slot(slot_id, {"name": "Renamed"})
    assert service.store.read().slots[slot_id].api_key == key
    service.update_slot(slot_id, {"api_key": ""})
    assert service.store.read().slots[slot_id].api_key == ""


@pytest.mark.parametrize("change", [
    {"base_url": "https://another.example/v1"},
    {"protocol": "anthropic_messages"},
])
def test_endpoint_change_does_not_reuse_previous_credential(config_env, change):
    _, service, _ = config_env
    slot_id = service.create_slot(slot_payload())["id"]
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(slot_id, change)
    assert error.value.code == "MODEL_CREDENTIAL_UPDATE_REQUIRED"
    assert service.store.read().slots[slot_id].api_key == "test-secret-key"
    service.update_slot(slot_id, {**change, "api_key": "new-test-key"})
    assert service.store.read().slots[slot_id].api_key == "new-test-key"


def test_partial_defaults_update_preserves_omitted_fields(config_env):
    _, service, _ = config_env
    slot_id = service.create_slot(slot_payload(defaults={"max_output_tokens": 8192}))["id"]
    service.update_slot(slot_id, {"name": "Renamed"})
    assert service.store.read().slots[slot_id].defaults.max_output_tokens == 8192
    service.update_slot(slot_id, {"defaults": {"max_output_tokens": None}})
    assert service.store.read().slots[slot_id].defaults.max_output_tokens is None


def test_binding_must_be_declared_and_meet_capabilities(config_env):
    cm, service, _ = config_env
    slot_id = service.create_slot(slot_payload(capabilities=["text"]))["id"]
    for plugin_id, usage_id, code in [
        ("alpha", "analysis", "MODEL_CAPABILITY_MISMATCH"),
        ("beta", "arbitrary", "MODEL_USAGE_NOT_DECLARED"),
        ("legacy", "analysis", "MODEL_USAGE_NOT_DECLARED"),
        ("missing", "analysis", "PLUGIN_NOT_FOUND"),
    ]:
        with pytest.raises(ServerDomainError) as error:
            service.set_binding(plugin_id, usage_id, slot_id, 0)
        assert error.value.code == code
    assert service.store.read().bindings == {}
    assert service.get_bindings("alpha")["ready"] is False


def test_capability_edit_cannot_break_existing_binding(config_env):
    _, service, declarations = config_env
    slot_id = service.create_slot(slot_payload())["id"]
    service.set_binding("alpha", "analysis", slot_id, 0)
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(slot_id, {"capabilities": ["text"]})
    assert error.value.code == "MODEL_CAPABILITY_MISMATCH"
    assert "image_input" in service.store.read().slots[slot_id].capabilities
    declarations["alpha"]["analysis"] = PluginModelRequirementSchema(label="New requirement", capabilities=["tool_calling"])
    assert service.get_bindings("alpha")["requirements"]["analysis"]["status"] == "incompatible"


def test_delete_requires_explicit_unbind_and_stale_binding_can_be_cleaned(config_env):
    _, service, declarations = config_env
    slot_id = service.create_slot(slot_payload())["id"]
    service.set_binding("alpha", "analysis", slot_id, 0)
    del declarations["alpha"]
    assert service.get_slot(slot_id)["bound_by"] == [{"plugin_id": "alpha", "usage_id": "analysis", "version": 1}]
    with pytest.raises(ServerDomainError) as error:
        service.delete_slot(slot_id)
    assert error.value.code == "MODEL_SLOT_IN_USE"
    service.delete_binding("alpha", "analysis", 1)
    service.delete_slot(slot_id)
    assert service.store.read().bindings == {}
    assert {slot["id"] for slot in service.list_slots()["slots"]} == {host_slot_seed_id("agent")}


def test_fallback_references_cannot_dangle_cycle_or_lose_capabilities(config_env):
    _, service, _ = config_env
    first = service.create_slot(slot_payload())["id"]
    second = service.create_slot(slot_payload(fallback_slot_id=first))["id"]
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(first, {"fallback_slot_id": second})
    assert error.value.code == "MODEL_FALLBACK_CYCLE"
    with pytest.raises(ServerDomainError, match="fallback"):
        service.delete_slot(first)
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(first, {"capabilities": ["text"]})
    assert error.value.code == "MODEL_CAPABILITY_MISMATCH"
    with pytest.raises(ServerDomainError) as error:
        service.create_slot(slot_payload(fallback_slot_id="slot_" + "0" * 32))
    assert error.value.code == "MODEL_SLOT_NOT_FOUND"


@pytest.mark.parametrize("raw", [
    "{invalid json with secret-key",
    '{"schema_version":2,"slots":{},"bindings":{}}',
    '{"schema_version":true,"slots":{},"bindings":{}}',
    '{"schema_version":1,"slots":[],"bindings":{}}',
    '{"schema_version":1,"slots":{},"bindings":{"alpha":{"analysis":"slot_00000000000000000000000000000000"}}}',
])
def test_invalid_storage_is_reported_without_overwrite_or_secret_leak(config_env, raw):
    cm, service, _ = config_env
    path = cm.get_runtime_config_path(CONFIG_FILENAME)
    path.parent.mkdir(parents=True)
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ServerDomainError) as error:
        service.create_slot(slot_payload())
    assert "secret-key" not in str(error.value)
    assert path.read_text(encoding="utf-8") == raw


def test_concurrent_services_do_not_lose_updates(config_env):
    cm, _, _ = config_env

    def create(index):
        service = ModelConfigService(ModelConfigStore(cm))
        return service.create_slot(slot_payload(name=f"model-{index}"))["id"]

    with ThreadPoolExecutor(max_workers=6) as executor:
        ids = list(executor.map(create, range(18)))
    assert set(ModelConfigStore(cm).read().slots) == set(ids)


def test_write_fence_rejection_does_not_create_config(config_env, monkeypatch):
    import utils.cloudsave_runtime as cloudsave

    cm, service, _ = config_env

    @contextmanager
    def blocked(*args, **kwargs):
        raise cloudsave.MaintenanceModeError("maintenance_readonly")
        yield  # pragma: no cover

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", blocked)
    with pytest.raises(cloudsave.MaintenanceModeError):
        service.create_slot(slot_payload())
    assert not cm.get_runtime_config_path(CONFIG_FILENAME).exists()


@pytest.mark.parametrize("updates", [
    {"base_url": "ftp://models.example/v1"},
    {"base_url": "https://user:secret@models.example/v1"},
    {"base_url": "https://models.example/v1?api_key=secret"},
    {"base_url": "https://models.example:bad/v1"},
    {"model": "  "},
    {"protocol": "realtime"},
    {"api_key": "abc\r\ndef"},
    {"api_key": "••••••"},
    {"api_key": "sk-密钥"},
    {"timeout_seconds": float("inf")},
    {"timeout_seconds": True},
    {"defaults": {"max_output_tokens": True}},
    {"capabilities": ["audio_input"]},
])
def test_invalid_slot_configuration_is_rejected(config_env, updates):
    _, service, _ = config_env
    with pytest.raises(ServerDomainError) as error:
        service.create_slot(slot_payload(**updates))
    assert error.value.code == "MODEL_SLOT_INVALID"


def test_manifest_is_read_directly_without_runtime_overrides(tmp_path, monkeypatch):
    from plugin.server.application import model_config_service as module

    manifest = tmp_path / "plugin.toml"
    manifest.write_text('[plugin]\nid="alpha"\n[plugin.models.analysis]\nlabel="Analysis"\ncapabilities=["image_input"]\n')
    monkeypatch.setattr(module, "get_plugin_manifest_path", lambda plugin_id: manifest)
    assert load_model_requirements("alpha")["analysis"].capabilities == ["image_input"]
    manifest.write_text('[plugin]\nid="alpha"\n')
    assert load_model_requirements("alpha") == {}
    with pytest.raises(ServerDomainError):
        load_model_requirements("other")


def test_key_not_in_model_repr():
    slot = ModelSlot.model_validate(slot_payload())
    assert "test-secret-key" not in repr(slot)


def test_store_with_real_config_manager_and_write_transaction(tmp_path, monkeypatch):
    from utils.config_manager import ConfigManager

    # Keep both migration candidates and the selected root inside the fixture.
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path / "runtime"))
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: tmp_path)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda self: [tmp_path])
    monkeypatch.setattr(ConfigManager, "get_legacy_app_root_candidates", lambda self: [])
    monkeypatch.setattr(ConfigManager, "_get_project_config_directory", lambda self: tmp_path / "project_config")
    cm = ConfigManager("N.E.K.O")
    service = ModelConfigService(ModelConfigStore(cm))
    created = service.create_slot(slot_payload())
    slot_id = created["id"]
    service.update_slot(slot_id, {"name": "Saved through real transaction"})
    fresh = ModelConfigService(ModelConfigStore(cm))
    assert fresh.get_slot(slot_id)["name"] == "Saved through real transaction"
    with pytest.raises(ServerDomainError) as error:
        fresh.delete_slot("not-a-slot")
    assert error.value.code == "MODEL_SLOT_NOT_FOUND"
    fresh.delete_slot(slot_id)
    assert {slot["id"] for slot in fresh.list_slots()["slots"]} == {host_slot_seed_id("agent")}


@pytest.mark.parametrize("key,preview", [
    ("sk-abcdef-secret-middle-1234", "sk-abc......1234"),
    ("1234567890", "******"),
    ("short", "******"),
    ("", ""),
])
def test_slot_returns_only_masked_preview(config_env, key, preview, host_api_unconfigured):
    _, service, _ = config_env
    created = service.create_slot(slot_payload(api_key=key))
    assert created["api_key_preview"] == preview
    assert created["api_key"] == (SECRET_MASK if key else "")
    assert service.get_slot(created["id"])["api_key_preview"] == preview
    listed = next(slot for slot in service.list_slots()["slots"] if slot["id"] == created["id"])
    assert listed["api_key_preview"] == preview
    if key:
        service.update_slot(created["id"], {"name": "Renamed"})
        assert service.store.read().slots[created["id"]].api_key == key
    assert "api_key_preview" not in service.store.read().slots[created["id"]].model_dump()


def test_output_default_limit_is_validated_before_saving(config_env):
    from plugin.server.domain.model_config import MAX_OUTPUT_TOKENS
    from plugin.server.model_gateway.request import prepare_chat_request

    _, service, _ = config_env
    with pytest.raises(ServerDomainError) as error:
        service.create_slot(slot_payload(defaults={"max_output_tokens": MAX_OUTPUT_TOKENS + 1}))
    assert error.value.code == "MODEL_SLOT_INVALID"
    assert all(slot["source"] == "host_follow" for slot in service.list_slots()["slots"])
    created = service.create_slot(slot_payload(defaults={"max_output_tokens": MAX_OUTPUT_TOKENS}))
    with pytest.raises(ServerDomainError):
        service.update_slot(created["id"], {"defaults": {"max_output_tokens": MAX_OUTPUT_TOKENS + 1}})
    slot = service.store.read().slots[created["id"]]
    prepared = prepare_chat_request(slot, {"model": "analysis", "messages": [{"role": "user", "content": "Hi"}]})
    assert prepared["max_completion_tokens"] == MAX_OUTPUT_TOKENS


def host_payload(**updates):
    return {"name": "Host assist", "source": "host_follow", "host_api": "agent", **updates}


def test_host_follow_slot_stores_no_credentials(config_env, monkeypatch):
    import utils.config_manager as config_manager

    class Manager:
        def get_model_api_config(self, model_type):
            return {"model": "host-model", "base_url": "https://host.test/v1", "api_key": "sk-host"}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: Manager())
    _, service, _ = config_env
    created = service.create_slot(host_payload())
    assert created["source"] == "host_follow"
    assert created["api_key"] == ""
    assert created["host_status"] == {"configured": True, "model": "host-model", "protocol": "openai_chat", "free": False}
    stored = service.store.read().slots[created["id"]]
    assert stored.base_url == stored.model == stored.api_key == ""
    assert "sk-host" not in json.dumps(service.list_slots())


def test_host_follow_slot_rejects_stored_endpoint_or_key(config_env):
    _, service, _ = config_env
    for updates in ({"base_url": "https://x.test/v1"}, {"model": "m"}, {"api_key": "k"}, {"host_api": None}):
        with pytest.raises(ServerDomainError) as error:
            service.create_slot(host_payload(**updates))
        assert error.value.code == "MODEL_SLOT_INVALID"
    with pytest.raises(ServerDomainError):
        service.create_slot(slot_payload(host_api="agent"))


def test_switching_sources_clears_inapplicable_fields(config_env):
    _, service, _ = config_env
    manual_id = service.create_slot(slot_payload())["id"]
    switched = service.update_slot(manual_id, {"source": "host_follow", "host_api": "agent"})
    assert switched["base_url"] == switched["model"] == ""
    assert switched["api_key"] == ""
    back = service.update_slot(manual_id, {
        "source": "manual", "protocol": "openai_chat",
        "base_url": "https://new.test/v1", "model": "new-model", "api_key": "new-key",
    })
    assert back["host_api"] is None
    assert back["model"] == "new-model"
    with pytest.raises(ServerDomainError):
        service.update_slot(manual_id, {"source": "manual", "base_url": "", "model": ""})


def test_manual_endpoint_change_still_requires_key_update(config_env):
    _, service, _ = config_env
    slot_id = service.create_slot(slot_payload())["id"]
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(slot_id, {"base_url": "https://other.test/v1"})
    assert error.value.code == "MODEL_CREDENTIAL_UPDATE_REQUIRED"


def test_ensure_host_follow_binding_creates_shared_slot_and_binds_compatible_usages(config_env):
    cm, service, declarations = config_env
    declarations["beta"]["vision"] = PluginModelRequirementSchema(label="Vision", capabilities=["image_input"])
    first = service.ensure_host_follow_binding("beta")
    # The familiar slot declares tools and image input, so both usages bind.
    assert first["bound"] == ["analysis", "vision"]
    slot_id = first["slot_id"]
    assert slot_id == host_slot_seed_id("agent")
    assert service.get_bindings("beta")["bindings"] == {"analysis": slot_id, "vision": slot_id}
    # A second plugin reuses the same shared slot; existing bindings are untouched.
    service.set_binding("beta", "analysis", service.create_slot(slot_payload())["id"], 1)
    second = service.ensure_host_follow_binding("alpha")
    assert second == {"bound": ["analysis"], "slot_id": slot_id}
    assert service.get_bindings("beta")["bindings"]["analysis"] != slot_id
    # The seeded default plus the manual slot beta was rebound to.
    assert len(service.list_slots()["slots"]) == 2


def test_auto_bind_leaves_usages_the_shared_slot_cannot_serve(config_env):
    _, service, declarations = config_env
    service.list_slots()
    # The user narrowed the shared slot before installing.
    service.update_slot(host_slot_seed_id("agent"), {"capabilities": ["text", "streaming"]})
    declarations["beta"]["vision"] = PluginModelRequirementSchema(label="Vision", capabilities=["image_input"])
    result = service.ensure_host_follow_binding("beta")
    assert result == {"bound": ["analysis"], "slot_id": host_slot_seed_id("agent")}
    assert service.get_bindings("beta")["requirements"]["vision"]["status"] == "unbound"


def test_ensure_host_follow_binding_is_idempotent_and_skips_undeclared_plugins(config_env):
    _, service, _ = config_env
    assert service.ensure_host_follow_binding("legacy") == {"bound": [], "slot_id": None}
    assert {slot["id"] for slot in service.list_slots()["slots"]} == {host_slot_seed_id("agent")}
    first = service.ensure_host_follow_binding("beta")
    again = service.ensure_host_follow_binding("beta")
    assert again == {"bound": [], "slot_id": first["slot_id"]}
    assert len(service.list_slots()["slots"]) == 1
    version = service.get_bindings("beta")["requirements"]["analysis"]["version"]
    assert version == 1


def test_deleted_default_slots_are_not_resurrected(config_env):
    _, service, _ = config_env
    service.list_slots()
    service.delete_slot(host_slot_seed_id("agent"))
    remaining = {slot["id"] for slot in service.list_slots()["slots"]}
    assert remaining == set()
    # A later install must not resurrect the deleted default either.
    service.ensure_host_follow_binding("beta")
    assert {slot["id"] for slot in service.list_slots()["slots"]} == remaining


def test_install_before_first_list_seeds_defaults_and_binds_shared_familiar(config_env):
    _, service, _ = config_env
    result = service.ensure_host_follow_binding("beta")
    assert result["slot_id"] == host_slot_seed_id("agent")
    assert result["bound"] == ["analysis"]
    assert {slot["id"] for slot in service.list_slots()["slots"]} == {host_slot_seed_id("agent")}
    assert service.get_bindings("beta")["bindings"] == {"analysis": host_slot_seed_id("agent")}


def test_existing_familiar_slot_is_reused_without_duplicate_seed(config_env):
    _, service, _ = config_env
    manual_assist = service.create_slot(host_payload(name="My own familiar"))["id"]
    result = service.ensure_host_follow_binding("beta")
    assert result["slot_id"] == manual_assist
    slots = {slot["id"]: slot for slot in service.list_slots()["slots"]}
    assert host_slot_seed_id("agent") not in slots  # no duplicate familiar slot
    assert service.get_bindings("beta")["bindings"] == {"analysis": manual_assist}


def test_ensure_default_slots_is_idempotent_and_never_raises(config_env, monkeypatch):
    cm, service, _ = config_env
    assert service.ensure_default_slots() == {"seeded": True}
    assert service.ensure_default_slots() == {"seeded": False}
    assert {slot["id"] for slot in service.list_slots()["slots"]} == {host_slot_seed_id("agent")}
    # A read-only storage window must degrade to lazy seeding, not raise.
    import utils.cloudsave_runtime as cloudsave

    fresh = ModelConfigService(ModelConfigStore(TempConfigManager(cm.config_dir.parent / "other")))

    @contextmanager
    def blocked(*args, **kwargs):
        raise cloudsave.MaintenanceModeError("maintenance_readonly")
        yield  # pragma: no cover

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", blocked)
    assert fresh.ensure_default_slots() == {"seeded": False}


def test_concurrent_first_lists_seed_exactly_once(config_env):
    cm, _, _ = config_env

    def list_slots(_index):
        return ModelConfigService(ModelConfigStore(cm)).list_slots()

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(list_slots, range(12)))
    expected = {host_slot_seed_id("agent")}
    for result in results:
        assert {slot["id"] for slot in result["slots"]} == expected
    assert set(ModelConfigStore(cm).read().slots) == expected


def test_concurrent_first_lists_and_ensure_default_slots_persist_only_once(config_env, monkeypatch):
    """Concurrent first-open seeders must write the seeded config file only once."""
    import threading

    cm, _, _ = config_env
    saves = 0
    saves_lock = threading.Lock()
    real_save = cm.save_json_config
    barrier = threading.Barrier(6)
    real_read = ModelConfigStore.read

    def counting_save(filename, data):
        nonlocal saves
        with saves_lock:
            saves += 1
        return real_save(filename, data)

    def synced_initial_read(self):
        cfg = real_read(self)
        if cfg.seed_version == 0:
            barrier.wait(timeout=5)
        return cfg

    monkeypatch.setattr(cm, "save_json_config", counting_save)
    monkeypatch.setattr(ModelConfigStore, "read", synced_initial_read)

    def list_slots(_index):
        return ModelConfigService(ModelConfigStore(cm)).list_slots()

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(list_slots, range(6)))

    expected = {host_slot_seed_id("agent")}
    for result in results:
        assert {slot["id"] for slot in result["slots"]} == expected
    assert saves == 1

    # Fresh config root: concurrent ensure_default_slots() writes once and reports seeded=True once.
    cm2 = TempConfigManager(cm.config_dir.parent / "ensure_once")
    saves2 = 0
    real_save2 = cm2.save_json_config
    barrier2 = threading.Barrier(6)

    def counting_save2(filename, data):
        nonlocal saves2
        with saves_lock:
            saves2 += 1
        return real_save2(filename, data)

    def synced_initial_read2(self):
        cfg = real_read(self)
        if cfg.seed_version == 0:
            barrier2.wait(timeout=5)
        return cfg

    import utils.cloudsave_runtime as cloudsave

    @contextmanager
    def writable_any(manager, **kwargs):
        yield

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", writable_any)
    monkeypatch.setattr(cm2, "save_json_config", counting_save2)
    monkeypatch.setattr(ModelConfigStore, "read", synced_initial_read2)

    def ensure(_index):
        return ModelConfigService(ModelConfigStore(cm2)).ensure_default_slots()

    with ThreadPoolExecutor(max_workers=6) as executor:
        ensure_results = list(executor.map(ensure, range(6)))

    assert saves2 == 1
    assert [item["seeded"] for item in ensure_results].count(True) == 1
    assert set(ModelConfigStore(cm2).read().slots) == expected


@pytest.mark.skipif(
    os.name != "nt",
    reason="Requires Windows CRT open() sharing-violation semantics",
)
def test_list_slots_recovers_from_real_windows_sharing_conflict(config_env, monkeypatch):
    """ModelConfigService.list_slots() must ride out Windows CRT EACCES (winerror=None)."""
    import ctypes
    from ctypes import wintypes
    import time as time_mod
    from utils import file_utils

    cm, service, _ = config_env
    service.list_slots()
    path = cm.get_runtime_config_path(CONFIG_FILENAME)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateFileW(str(path), 0xC0000000, 0, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())

    closed = False
    delays: list[float] = []

    class _ReleaseOnBackoff:
        def __getattr__(self, name):
            return getattr(time_mod, name)

        def sleep(self, delay: float) -> None:
            nonlocal closed
            delays.append(delay)
            if not closed:
                kernel32.CloseHandle(handle)
                closed = True

    monkeypatch.setattr(file_utils, "time", _ReleaseOnBackoff())
    try:
        listed = ModelConfigService(ModelConfigStore(cm)).list_slots()
    finally:
        if not closed:
            kernel32.CloseHandle(handle)

    assert {slot["id"] for slot in listed["slots"]} == {host_slot_seed_id("agent")}
    assert delays == [file_utils._REPLACE_RETRY_BACKOFF_S[0]]


def test_server_domain_error_survives_contextmanager_unwinding():
    """Generator-based @contextmanager unwinding must preserve ServerDomainError, not raise TypeError."""
    @contextmanager
    def passthrough():
        yield

    original = ServerDomainError("MODEL_CONFIG_READ_FAILED", "Plugin model configuration could not be read", 500)
    with pytest.raises(ServerDomainError) as excinfo:
        with passthrough():
            raise original
    assert excinfo.value is original
    assert excinfo.value.code == "MODEL_CONFIG_READ_FAILED"
    assert excinfo.value.__traceback__ is not None


def test_deleted_familiar_default_is_not_recreated_by_later_install(config_env):
    _, service, _ = config_env
    service.list_slots()
    service.delete_slot(host_slot_seed_id("agent"))
    result = service.ensure_host_follow_binding("beta")
    assert result == {"bound": [], "slot_id": None}
    assert {slot["id"] for slot in service.list_slots()["slots"]} == set()
    assert service.get_bindings("beta")["bindings"] == {}


def test_list_slots_during_maintenance_serves_existing_document(config_env, monkeypatch):
    import utils.cloudsave_runtime as cloudsave

    cm, service, _ = config_env
    # An older document with a manual slot but no seed generation recorded.
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(cm.get_runtime_config_path(CONFIG_FILENAME), {
        "schema_version": 1,
        "slots": {"slot_" + "d" * 32: {
            "name": "Legacy manual", "protocol": "openai_chat",
            "base_url": "https://legacy.test/v1", "model": "legacy-model", "api_key": "legacy-key",
        }},
        "bindings": {}, "binding_versions": {},
    })

    @contextmanager
    def writable(manager, **kwargs):
        yield

    @contextmanager
    def blocked(*args, **kwargs):
        raise cloudsave.MaintenanceModeError("maintenance_readonly")
        yield  # pragma: no cover

    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", blocked)
    listed = service.list_slots()
    assert [slot["name"] for slot in listed["slots"]] == ["Legacy manual"]
    # Seeding retries once writes are possible again.
    monkeypatch.setattr(cloudsave, "cloudsave_writable_transaction", writable)
    assert {slot["name"] for slot in service.list_slots()["slots"]} == {
        "Legacy manual", "Familiar model",
    }


@pytest.mark.parametrize("failure", [OSError("disk full"), PermissionError("read-only")])
def test_list_slots_serves_existing_document_when_seeding_cannot_write(config_env, monkeypatch, failure):
    cm, service, _ = config_env
    # A readable older document whose directory cannot be written.
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(cm.get_runtime_config_path(CONFIG_FILENAME), {
        "schema_version": 1,
        "slots": {"slot_" + "d" * 32: {
            "name": "Legacy manual", "protocol": "openai_chat",
            "base_url": "https://legacy.test/v1", "model": "legacy-model", "api_key": "legacy-key",
        }},
        "bindings": {}, "binding_versions": {},
    })

    def failing_save(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(cm, "save_json_config", failing_save)
    # The store reports MODEL_CONFIG_WRITE_FAILED; listing must stay readable.
    listed = service.list_slots()
    assert [slot["name"] for slot in listed["slots"]] == ["Legacy manual"]
    assert listed["slots"][0]["api_key"] != "legacy-key"
    # Seeding retries once the directory is writable again.
    monkeypatch.delattr(cm, "save_json_config")
    assert {slot["name"] for slot in service.list_slots()["slots"]} == {
        "Legacy manual", "Familiar model",
    }


def test_explicit_unbind_survives_reinstall_auto_bind(config_env):
    _, service, _ = config_env
    first = service.ensure_host_follow_binding("beta")
    assert first["bound"] == ["analysis"]
    version = service.get_bindings("beta")["requirements"]["analysis"]["version"]
    service.delete_binding("beta", "analysis", version)
    # A later update/reinstall must not silently re-bind the usage the user
    # explicitly unbound (it may point at the user's paid main-app key).
    again = service.ensure_host_follow_binding("beta")
    assert again == {"bound": [], "slot_id": first["slot_id"]}
    assert service.get_bindings("beta")["bindings"] == {}


@pytest.fixture
def autobind_env(monkeypatch, tmp_path):
    """Isolate the operation file lock and stub registry-based manifest reads."""
    from plugin.server.application.plugins import capability_analysis_service as module

    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    monkeypatch.setattr(module.analysis_service, "installed", lambda path: None)
    return module


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_reads_manifest_under_operation_lock(monkeypatch, tmp_path, autobind_env):
    import threading
    from contextlib import contextmanager

    module = autobind_env
    events: list[str] = []
    done = threading.Event()

    @contextmanager
    def fake_lock(stop):
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    def fake_load(plugin_id):
        events.append("read")
        return {"analysis": object()}

    def fake_bind(plugin_id, requirements):
        events.append("bind")
        done.set()

    monkeypatch.setattr(module, "hold_plugin_operation_file_lock", fake_lock)
    monkeypatch.setattr(module, "_load_auto_bind_requirements", fake_load)
    monkeypatch.setattr(module, "_auto_bind_host_models", fake_bind)
    module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": str(tmp_path), "target_plugin_id": "probe"}]},
    })
    assert done.wait(5)
    # The manifest is read inside the lock; the config write happens after it.
    assert events == ["lock", "read", "unlock", "bind"]


def test_ensure_host_follow_binding_uses_preloaded_requirements(config_env):
    _, service, declarations = config_env
    preloaded = declarations["beta"]
    calls = []
    service.requirements_loader = lambda plugin_id: calls.append(plugin_id) or {}
    # Preloaded declarations (read under the operation lock) skip the loader.
    result = service.ensure_host_follow_binding("beta", requirements=preloaded)
    assert calls == []
    assert result["bound"] == ["analysis"]


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_runs_off_the_calling_thread(monkeypatch, autobind_env):
    import threading

    module = autobind_env
    caller_thread = threading.get_ident()
    seen: dict[str, int] = {}
    done = threading.Event()
    monkeypatch.setattr(module, "_load_auto_bind_requirements", lambda plugin_id: {})

    def fake_bind(plugin_id, requirements):
        seen[plugin_id] = threading.get_ident()
        done.set()

    monkeypatch.setattr(module, "_auto_bind_host_models", fake_bind)
    monkeypatch.setattr(module.analysis_service, "installed", lambda path: None)
    module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": "/tmp/x", "target_plugin_id": "probe"}]},
    })
    assert done.wait(5), "auto-bind thread did not run"
    assert seen["probe"] != caller_thread


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_failure_is_swallowed(monkeypatch, autobind_env):
    import threading

    module = autobind_env
    done = threading.Event()
    monkeypatch.setattr(module, "_load_auto_bind_requirements", lambda plugin_id: {})

    def boom(plugin_id, requirements):
        done.set()
        raise RuntimeError("bind failed")

    monkeypatch.setattr(module, "_auto_bind_host_models", boom)
    monkeypatch.setattr(module.analysis_service, "installed", lambda path: None)
    result = module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": "/tmp/x", "target_plugin_id": "probe"}]},
    })
    assert result["install"]["installed_plugins"][0]["target_plugin_id"] == "probe"
    assert done.wait(5)


class _RecordingLogger:
    def __init__(self):
        self.warnings: list[tuple] = []

    def warning(self, message, *args):
        self.warnings.append((message, *args))


@pytest.fixture
def config_logs(monkeypatch):
    service_log, store_log = _RecordingLogger(), _RecordingLogger()
    monkeypatch.setattr("plugin.server.application.model_config_service.logger", service_log)
    monkeypatch.setattr("plugin.server.infrastructure.model_config_store.logger", store_log)
    monkeypatch.setattr("plugin.server.infrastructure.model_config_store._reported_retired", set())
    return service_log, store_log


@pytest.mark.parametrize("payload", ["manual", "host_follow"])
def test_saving_a_default_temperature_is_accepted_and_dropped_with_a_warning(config_env, config_logs, payload):
    # An older plugin manager may still send one: no 422, nothing stored.
    _, service, _ = config_env
    service_log, _ = config_logs
    make = slot_payload if payload == "manual" else host_payload
    created = service.create_slot(make(defaults={"temperature": 1.5, "max_output_tokens": 600}))
    assert created["defaults"] == {"max_output_tokens": 600}
    assert len(service_log.warnings) == 1
    updated = service.update_slot(created["id"], {"defaults": {"temperature": 2}})
    assert updated["defaults"] == {"max_output_tokens": 600}
    assert len(service_log.warnings) == 2
    assert service.store.read().slots[created["id"]].defaults.model_dump() == {"max_output_tokens": 600}


def test_rejected_slot_save_does_not_report_a_default_temperature(config_env, config_logs):
    _, service, _ = config_env
    service_log, _ = config_logs
    with pytest.raises(ServerDomainError):
        service.create_slot(slot_payload(base_url="", defaults={"temperature": 1.5}))
    with pytest.raises(ServerDomainError):
        service.update_slot("slot_" + "f" * 32, {"defaults": {"temperature": 1.5}})
    # Rejected later, inside the save: a missing fallback slot (404) and an
    # endpoint change without a key update (409).
    with pytest.raises(ServerDomainError):
        service.create_slot(slot_payload(fallback_slot_id="slot_" + "d" * 32, defaults={"temperature": 1.5}))
    created = service.create_slot(slot_payload())
    with pytest.raises(ServerDomainError) as error:
        service.update_slot(created["id"], {"base_url": "https://other.example/v1", "defaults": {"temperature": 1.5}})
    assert error.value.code == "MODEL_CREDENTIAL_UPDATE_REQUIRED"
    assert service_log.warnings == []
    # The save that succeeds reports it once.
    service.update_slot(created["id"], {"name": "Renamed", "defaults": {"temperature": 1.5}})
    assert len(service_log.warnings) == 1


def test_saved_default_temperature_is_ignored_reported_once_and_removed_on_save(config_env, config_logs):
    cm, service, _ = config_env
    _, store_log = config_logs
    slot_id = "slot_" + "e" * 32
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    path = cm.get_runtime_config_path(CONFIG_FILENAME)
    atomic_write_json(path, {
        "schema_version": 1, "seed_version": 1,
        "slots": {slot_id: {
            "name": "Legacy host", "source": "host_follow", "host_api": "agent",
            "defaults": {"temperature": 1.5, "max_output_tokens": 700},
        }},
        "bindings": {}, "binding_versions": {},
    })
    # The whole document stays readable; the retired value is not exposed.
    for _ in range(3):
        legacy = next(slot for slot in service.list_slots()["slots"] if slot["id"] == slot_id)
        assert legacy["defaults"] == {"max_output_tokens": 700}
    assert len(store_log.warnings) == 1 and slot_id in store_log.warnings[0]
    # Any save rewrites the document without it.
    service.update_slot(slot_id, {"name": "Renamed legacy"})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["slots"][slot_id]["defaults"] == {"max_output_tokens": 700}
    assert len(store_log.warnings) == 1


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_uses_manifest_id_over_directory_name(monkeypatch, tmp_path, autobind_env):
    import threading

    module = autobind_env
    (tmp_path / "plugin.toml").write_text('[plugin]\nid = "declared_id"\n', encoding="utf-8")
    seen: dict[str, str] = {}
    done = threading.Event()

    def fake_bind(plugin_id, requirements):
        seen["id"] = plugin_id
        done.set()

    monkeypatch.setattr(module, "_auto_bind_host_models", fake_bind)
    module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": str(tmp_path), "target_plugin_id": "directory_name"}]},
    })
    assert done.wait(5)
    assert seen["id"] == "declared_id"


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_falls_back_to_directory_id_without_manifest(monkeypatch, tmp_path, autobind_env):
    import threading

    module = autobind_env
    seen: dict[str, str] = {}
    done = threading.Event()
    monkeypatch.setattr(module, "_load_auto_bind_requirements", lambda plugin_id: {})

    def fake_bind(plugin_id, requirements):
        seen["id"] = plugin_id
        done.set()

    monkeypatch.setattr(module, "_auto_bind_host_models", fake_bind)
    module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": str(tmp_path), "target_plugin_id": "directory_name"}]},
    })
    assert done.wait(5)
    assert seen["id"] == "directory_name"


@pytest.mark.host_model_autobind
def test_install_hook_auto_bind_pins_installed_manifest_for_unregistered_plugin(monkeypatch, tmp_path, autobind_env):
    import threading

    module = autobind_env

    # Directory name differs from the manifest id, and the registry does not
    # know this install: only the pinned manifest path can resolve it.
    install_dir = tmp_path / "demo_custom"
    install_dir.mkdir()
    (install_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\n[plugin.models.analysis]\nlabel = "Analysis"\n', encoding="utf-8",
    )
    seen: dict[str, object] = {}
    done = threading.Event()

    def fake_bind(plugin_id, requirements):
        seen["id"] = plugin_id
        seen["usages"] = sorted(requirements)
        done.set()

    monkeypatch.setattr(module, "_auto_bind_host_models", fake_bind)
    module.notify_install_committed({
        "install": {"installed_plugins": [{"target_dir": str(install_dir), "target_plugin_id": "demo_custom"}]},
    })
    assert done.wait(5)
    assert seen["id"] == "demo"
    # Declarations come from the pinned manifest, read in the locked phase.
    assert seen["usages"] == ["analysis"]
