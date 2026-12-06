"""Model-slot CRUD and manifest-owned plugin bindings; no model calls."""
from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Callable
from uuid import uuid4

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from plugin.config.schema import PluginModelRequirementSchema, PluginModelUsageId
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.model_config import (
    SECRET_MASK,
    ModelSlot,
    PluginModelsConfig,
    has_retired_defaults,
    secret_preview,
    wire_protocol,
)
from plugin.server.infrastructure.config_paths import get_plugin_manifest_path
from plugin.server.infrastructure.model_config_store import ModelConfigStore
from utils.http.url import same_endpoint
from plugin.logging_config import get_logger

logger = get_logger("server.model_config")

Requirements = dict[PluginModelUsageId, PluginModelRequirementSchema]
_requirements_adapter = TypeAdapter(Requirements)

# Default slot every user gets without manual setup: the main app's familiar
# (agent) model, which plugins and task agents share; new plugins bind to it
# out of the box. It declares what that tier is configured for: tool calling
# and image input. Deterministic IDs keep seeding idempotent across processes;
# the persisted seed_version keeps a deleted default deleted.
HOST_SLOT_SEED_VERSION = 1
SHARED_HOST_API = "agent"
HOST_SLOT_SEEDS = (
    ("agent", "Familiar model", ("text", "streaming", "tool_calling", "image_input")),
)


def host_slot_seed_id(host_api: str) -> str:
    return "slot_" + hashlib.md5(f"neko-host-follow:{host_api}".encode()).hexdigest()


def load_model_requirements(plugin_id: str) -> Requirements:
    """Read declarations from the installed manifest, never runtime overrides."""
    try:
        path = get_plugin_manifest_path(plugin_id)
        with path.open("rb") as source:
            manifest = tomllib.load(source)
        plugin = manifest.get("plugin", {})
        if plugin.get("id") != plugin_id:
            raise ValueError("Plugin manifest identity mismatch")
        return _requirements_adapter.validate_python(plugin.get("models", {}))
    except HTTPException as exc:
        raise ServerDomainError("PLUGIN_NOT_FOUND", "Plugin manifest not found", exc.status_code) from exc
    except (OSError, ValueError, AttributeError) as exc:
        raise ServerDomainError("MODEL_REQUIREMENTS_INVALID", "Plugin model declarations could not be read", 400) from exc


def _validate_slot(payload: dict) -> ModelSlot:
    try:
        return ModelSlot.model_validate(payload)
    except ValidationError as exc:
        fields = [".".join(map(str, error["loc"])) for error in exc.errors(include_input=False)]
        raise ServerDomainError(
            "MODEL_SLOT_INVALID", "Invalid model slot fields", 422, {"fields": fields}
        ) from exc


def _report_retired_defaults(payload: object) -> None:
    # An older plugin manager may still send a default temperature. It is
    # accepted and dropped (see RETIRED_DEFAULT_FIELDS) rather than rejected.
    # A payload of the wrong shape is left to validation (422).
    if isinstance(payload, dict) and has_retired_defaults(payload.get("defaults")):
        logger.warning(
            "Ignored a default temperature in a model slot save request; plugin model "
            "requests carry no temperature and the provider default applies"
        )


class ModelConfigService:
    def __init__(
        self,
        store: ModelConfigStore | None = None,
        requirements_loader: Callable[[str], Requirements] = load_model_requirements,
    ):
        self.store = store or ModelConfigStore()
        self.requirements_loader = requirements_loader

    @staticmethod
    def _slot(config: PluginModelsConfig, slot_id: str) -> ModelSlot:
        slot = config.slots.get(slot_id)
        if slot is None:
            raise ServerDomainError("MODEL_SLOT_NOT_FOUND", "Model slot not found", 404)
        return slot

    @staticmethod
    def _view(config: PluginModelsConfig, slot_id: str) -> dict:
        slot = config.slots[slot_id]
        result = slot.model_dump(mode="json", exclude={"api_key"})
        result.update(
            id=slot_id,
            api_key=SECRET_MASK if slot.api_key else "",
            api_key_preview=secret_preview(slot.api_key),
            bound_by=[
                {"plugin_id": plugin_id, "usage_id": usage_id, "version": config.binding_versions.get(plugin_id, {}).get(usage_id, 0)}
                for plugin_id, bindings in sorted(config.bindings.items())
                for usage_id, target in sorted(bindings.items())
                if target == slot_id
            ],
        )
        if slot.source == "host_follow":
            from plugin.server.infrastructure.host_model_slots import host_slot_status

            result["host_status"] = host_slot_status(slot)
        return result

    @staticmethod
    def _seed_default_slots(config: PluginModelsConfig) -> None:
        """Create the default host-follow slots once, inside a write transaction."""
        if config.seed_version >= HOST_SLOT_SEED_VERSION:
            return
        for host_api, name, capabilities in HOST_SLOT_SEEDS:
            slot_id = host_slot_seed_id(host_api)
            if slot_id in config.slots:
                continue
            if any(slot.source == "host_follow" and slot.host_api == host_api for slot in config.slots.values()):
                # The user already keeps a slot for this host API; a seeded
                # duplicate would only clutter the panel.
                continue
            config.slots[slot_id] = ModelSlot(
                name=name, source="host_follow", host_api=host_api,
                capabilities=list(capabilities),
            )
        config.seed_version = HOST_SLOT_SEED_VERSION

    def list_slots(self) -> dict:
        config = self.store.read()
        if config.seed_version < HOST_SLOT_SEED_VERSION:
            # First panel open (or an older document): seed under the store's
            # write lock so concurrent readers cannot create duplicate slots.
            try:
                config = self.store.update(self._seed_change, skip_if_unchanged=True)
            except Exception as exc:
                # Seeding is best-effort, like ensure_default_slots: a storage
                # window that cannot be written (maintenance, full disk,
                # read-only directory, locked file) must not hide slots that
                # remain readable. Serve the document already read and retry
                # on the next open.
                logger.warning(
                    "Default model slot seeding skipped: error={}, code={}",
                    type(exc).__name__, getattr(exc, "code", None),
                )
        return {"schema_version": config.schema_version, "slots": [self._view(config, key) for key in config.slots]}

    def _seed_change(self, config: PluginModelsConfig) -> PluginModelsConfig:
        self._seed_default_slots(config)
        return config

    def _seed_if_needed(self, config: PluginModelsConfig) -> bool:
        if config.seed_version >= HOST_SLOT_SEED_VERSION:
            return False
        self._seed_default_slots(config)
        return True

    def ensure_default_slots(self) -> dict:
        """Best-effort startup seeding so the panel shows defaults on first open.

        Never raises: a read-only storage window (maintenance) or an unreadable
        document must not block server startup; list_slots retries lazily.
        """
        try:
            if self.store.read().seed_version >= HOST_SLOT_SEED_VERSION:
                return {"seeded": False}
            seeded = self.store.update(self._seed_if_needed, skip_if_unchanged=True)
            return {"seeded": seeded}
        except Exception:
            return {"seeded": False}

    def get_slot(self, slot_id: str) -> dict:
        config = self.store.read()
        self._slot(config, slot_id)
        return self._view(config, slot_id)

    def create_slot(self, payload: dict) -> dict:
        slot = _validate_slot(payload)
        slot_id = "slot_" + uuid4().hex

        def change(config):
            self._validate_fallback(config, slot_id, slot)
            config.slots[slot_id] = slot
            return self._view(config, slot_id)

        result = self.store.update(change)
        # Only once the save succeeded: a rejected save reports nothing.
        _report_retired_defaults(payload)
        return result

    @staticmethod
    def _validate_fallback(config: PluginModelsConfig, slot_id: str, slot: ModelSlot) -> None:
        fallback = slot.fallback_slot_id
        seen = {slot_id}
        while fallback is not None:
            if fallback in seen:
                raise ServerDomainError("MODEL_FALLBACK_CYCLE", "Fallback slots must not form a cycle", 409)
            seen.add(fallback)
            target = ModelConfigService._slot(config, fallback)
            if not set(slot.capabilities).issubset(target.capabilities):
                raise ServerDomainError("MODEL_CAPABILITY_MISMATCH", "Fallback lacks required slot capabilities", 409)
            fallback = target.fallback_slot_id

    def update_slot(self, slot_id: str, payload: dict) -> dict:
        def change(config):
            old = self._slot(config, slot_id)
            updates = dict(payload)
            if isinstance(updates.get("defaults"), dict):
                # PATCH semantics also apply to nested defaults; explicit null still clears a field.
                updates["defaults"] = {**old.defaults.model_dump(), **updates["defaults"]}
            merged = {**old.model_dump(), **updates}
            if merged.get("source") == "host_follow":
                # Endpoint, model and credentials belong to the main app, never to this document.
                for field in ("base_url", "model", "api_key"):
                    merged[field] = ""
                merged["protocol"] = "openai_chat"
            elif old.source == "host_follow":
                # Switching to manual must not inherit the host's resolved protocol.
                merged["protocol"] = updates.get("protocol", "openai_chat")
                merged["host_api"] = None
            slot = _validate_slot(merged)
            if old.source == "manual" and slot.source == "manual" and old.api_key and "api_key" not in updates and (
                wire_protocol(old.protocol) != wire_protocol(slot.protocol)
                or not same_endpoint(old.base_url, slot.base_url)
            ):
                raise ServerDomainError(
                    "MODEL_CREDENTIAL_UPDATE_REQUIRED",
                    "Changing endpoint or protocol requires an explicit API key update (empty clears it)", 409,
                )
            config.slots[slot_id] = slot
            for key, candidate in config.slots.items():
                self._validate_fallback(config, key, candidate)
            if set(slot.capabilities) != set(old.capabilities):
                for plugin_id, bindings in config.bindings.items():
                    if slot_id not in bindings.values():
                        continue
                    try:
                        requirements = self.requirements_loader(plugin_id)
                    except ServerDomainError as exc:
                        if exc.code == "PLUGIN_NOT_FOUND":
                            continue  # Stale bindings remain visible and can be explicitly removed.
                        raise
                    for usage_id, target in bindings.items():
                        requirement = requirements.get(usage_id)
                        if target == slot_id and requirement is not None:
                            self._check_capabilities(slot, requirement)
            return self._view(config, slot_id)

        result = self.store.update(change)
        # Only once the save succeeded: a rejected save reports nothing.
        _report_retired_defaults(payload)
        return result

    def delete_slot(self, slot_id: str) -> dict:
        def change(config):
            self._slot(config, slot_id)
            if any(slot_id in bindings.values() for bindings in config.bindings.values()):
                raise ServerDomainError("MODEL_SLOT_IN_USE", "Unbind plugins before deleting this slot", 409)
            if any(slot.fallback_slot_id == slot_id for slot in config.slots.values()):
                raise ServerDomainError("MODEL_SLOT_IN_USE", "Remove fallback references before deleting this slot", 409)
            del config.slots[slot_id]
            return {"success": True}

        return self.store.update(change)

    @staticmethod
    def _check_capabilities(slot: ModelSlot, requirement: PluginModelRequirementSchema) -> None:
        if not set(requirement.capabilities).issubset(slot.capabilities):
            raise ServerDomainError("MODEL_CAPABILITY_MISMATCH", "Model slot does not meet plugin requirements", 409)

    def get_bindings(self, plugin_id: str) -> dict:
        requirements = self.requirements_loader(plugin_id)
        config = self.store.read()
        bindings = config.bindings.get(plugin_id, {})
        usages = {}
        for usage_id, requirement in requirements.items():
            slot_id = bindings.get(usage_id)
            slot = config.slots.get(slot_id) if slot_id else None
            status = "unbound" if slot is None else (
                "bound" if set(requirement.capabilities).issubset(slot.capabilities) else "incompatible"
            )
            usages[usage_id] = {**requirement.model_dump(), "slot_id": slot_id, "status": status, "version": config.binding_versions.get(plugin_id, {}).get(usage_id, 0)}
        return {
            "plugin_id": plugin_id,
            "requirements": usages,
            "bindings": dict(bindings),
            "ready": all(not item["required"] or item["status"] == "bound" for item in usages.values()),
        }

    @staticmethod
    def _advance_binding_version(config: PluginModelsConfig, plugin_id: str, usage_id: str, expected_version: int) -> int:
        if type(expected_version) is not int or expected_version < 0:
            raise ServerDomainError("MODEL_BINDING_VERSION_REQUIRED", "A nonnegative binding version is required", 422)
        versions = config.binding_versions.setdefault(plugin_id, {})
        current = versions.get(usage_id, 0)
        if current != expected_version:
            raise ServerDomainError("MODEL_BINDING_CONFLICT", "The binding changed. Refresh before trying again", 409)
        versions[usage_id] = current + 1
        return current + 1

    def set_binding(self, plugin_id: str, usage_id: str, slot_id: str, expected_version: int) -> dict:
        requirements = self.requirements_loader(plugin_id)
        requirement = requirements.get(usage_id)
        if requirement is None:
            raise ServerDomainError("MODEL_USAGE_NOT_DECLARED", "Plugin has not declared this model usage", 400)

        def change(config):
            slot = self._slot(config, slot_id)
            self._check_capabilities(slot, requirement)
            version = self._advance_binding_version(config, plugin_id, usage_id, expected_version)
            config.bindings.setdefault(plugin_id, {})[usage_id] = slot_id
            return {"plugin_id": plugin_id, "usage_id": usage_id, "slot_id": slot_id, "version": version}

        return self.store.update(change)

    def delete_binding(self, plugin_id: str, usage_id: str, expected_version: int) -> dict:
        # Permit cleanup after uninstall or after a manifest removes a usage.
        def change(config):
            version = self._advance_binding_version(config, plugin_id, usage_id, expected_version)
            bindings = config.bindings.get(plugin_id, {})
            bindings.pop(usage_id, None)
            if not bindings:
                config.bindings.pop(plugin_id, None)
            return {"success": True, "version": version}

        return self.store.update(change)

    def confirm_binding(self, plugin_id: str, usage_id: str, expected_version: int) -> dict:
        """Fence an uncertain write before reporting its authoritative state."""
        def change(config):
            if type(expected_version) is not int or expected_version < 0:
                raise ServerDomainError("MODEL_BINDING_VERSION_REQUIRED", "A nonnegative binding version is required", 422)
            current = config.binding_versions.get(plugin_id, {}).get(usage_id, 0)
            if current == expected_version:
                current = self._advance_binding_version(config, plugin_id, usage_id, expected_version)
            elif current < expected_version:
                raise ServerDomainError("MODEL_BINDING_CONFLICT", "Refresh the binding before trying again", 409)
            return {"version": current, "slot_id": config.bindings.get(plugin_id, {}).get(usage_id)}
        return self.store.update(change)

    def ensure_host_follow_binding(self, plugin_id: str, *, requirements: Requirements | None = None) -> dict:
        """Bind still-unbound declared usages to a shared host-follow slot.

        Called after a committed install so a fresh plugin works against the
        main app's familiar model without manual setup. Existing bindings are never
        touched; usages the shared slot cannot serve stay unbound for the user.
        ``requirements`` lets the caller read the manifest under the plugin
        operation lock and write the binding after releasing it.
        """
        if requirements is None:
            requirements = self.requirements_loader(plugin_id)
        if not requirements:
            return {"bound": [], "slot_id": None}

        def change(config):
            # An install can be the first model-config write ever; seed the
            # default slots here too so the shared familiar slot has a stable ID.
            self._seed_default_slots(config)
            slot_id = next(
                (key for key, slot in config.slots.items()
                 if slot.source == "host_follow" and slot.host_api == SHARED_HOST_API),
                None,
            )
            created_slot = slot_id is None
            if slot_id is None:
                if config.seed_version >= HOST_SLOT_SEED_VERSION:
                    # Seeding already ran and no shared familiar slot remains: the user
                    # deleted the default. Respect that; leave usages unbound.
                    return {"bound": [], "slot_id": None}
                slot_id = "slot_" + uuid4().hex
                config.slots[slot_id] = ModelSlot(
                    name=HOST_SLOT_SEEDS[0][1], source="host_follow", host_api=SHARED_HOST_API,
                    capabilities=list(HOST_SLOT_SEEDS[0][2]),
                )
            slot = config.slots[slot_id]
            bindings = config.bindings.setdefault(plugin_id, {})
            versions = config.binding_versions.setdefault(plugin_id, {})
            bound = []
            for usage_id, requirement in requirements.items():
                # A recorded version means the user bound or unbound this usage
                # before; an explicit unbind must survive updates/reinstalls.
                if usage_id in bindings or versions.get(usage_id, 0) > 0:
                    continue
                if not set(requirement.capabilities).issubset(slot.capabilities):
                    continue
                bindings[usage_id] = slot_id
                versions[usage_id] = versions.get(usage_id, 0) + 1
                bound.append(usage_id)
            if not bindings:
                config.bindings.pop(plugin_id, None)
            if not versions:
                config.binding_versions.pop(plugin_id, None)
            if created_slot and not bound:
                # Defensive only: seeding normally provides the shared familiar slot.
                del config.slots[slot_id]
                slot_id = None
            return {"bound": bound, "slot_id": slot_id}

        return self.store.update(change)
