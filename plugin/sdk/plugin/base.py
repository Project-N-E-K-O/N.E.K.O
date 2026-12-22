"""Plugin-facing base facade for SDK v2."""

from __future__ import annotations

import contextlib
import functools
import threading
import time  # noqa: F401 - facade patch target (read late-bound by _llm_tool_registry)
from collections.abc import Mapping
from pathlib import Path
from typing import Any
try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

from plugin._types.entry_metadata import (
    ENTRY_PROJECTION_SHAPED_FIELDS,
    check_schema_depth,
    detached_copy,
    unhandled_entry_contract_fields,
)
from plugin.sdk.shared.constants import EVENT_META_ATTR, NEKO_PLUGIN_META_ATTR, NEKO_PLUGIN_TAG
from plugin.sdk.shared.core.base import DEFAULT_PLUGIN_VERSION as _DEFAULT_PLUGIN_VERSION
from plugin.sdk.shared.core.base import NekoPluginBase as _SharedNekoPluginBase
from plugin.sdk.shared.core.base import PluginMeta as _SharedPluginMeta
from plugin.sdk.shared.core.base_runtime import (
    resolve_plugin_cache_dir,
    resolve_plugin_data_dir,
    resolve_plugin_dir,
    resolve_plugin_runtime_config_path,
    resolve_plugin_shared_dir,
    resolve_shared_reads,
    join_shared_path,
    resolve_plugin_storage_dir,
)
from plugin.sdk.shared.core.events import EventHandler, EventMeta
from plugin.sdk.shared.core.types import PushMessageResult
from plugin.sdk.shared.i18n import PluginI18n, load_plugin_i18n_from_meta
from plugin.sdk.shared.models.exceptions import EntryConflictError, ValidationError
from plugin.sdk.shared.permissions.narrowing import normalize_narrowing

from ._llm_tool_registry import (
    DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
    LlmToolRegistry as _LlmToolRegistry,
    _CrossLoopLock,
    _LLM_TOOL_CLEANUP_ERRORS,
    _LLM_TOOL_CLEANUP_TIMEOUT,
    _LLM_TOOL_MAX_REMOVAL_ATTEMPTS,
    _LLM_TOOL_MAX_REQUEST_TIMEOUT,
    _LLM_TOOL_MAX_TIMEOUT_SECONDS,
    _LLM_TOOL_MIN_SEND_BUDGET,
    _LLM_TOOL_TIMEOUT_CODES,
    _LlmToolLockTimeout,
)
from .llm_tool import (
    LlmToolMeta,
    LlmToolRegisterResult,
    LlmToolUnregisterResult,
    build_register_result,  # noqa: F401 - facade patch/import compatibility
    build_unregister_result,  # noqa: F401 - facade patch/import compatibility
    collect_llm_tool_methods,  # noqa: F401 - facade patch/import compatibility
    entry_id_for_tool,  # noqa: F401 - facade patch/import compatibility
    validate_tool_name,  # noqa: F401 - facade patch/import compatibility
)

DEFAULT_PLUGIN_VERSION = _DEFAULT_PLUGIN_VERSION


def _entry_listing(entry_id: str, meta: object, *, enabled: bool, dynamic: bool) -> dict[str, Any]:
    """One ``list_entries`` item; contract fields not shaped here are carried as-is."""
    listing: dict[str, Any] = {
        "id": entry_id,
        "name": getattr(meta, "name", entry_id),
        "description": getattr(meta, "description", ""),
        "event_type": getattr(meta, "event_type", "plugin_entry"),
        "kind": getattr(meta, "kind", "action"),
        "enabled": enabled,
        "dynamic": dynamic,
        "auto_start": bool(getattr(meta, "auto_start", False)),
        "timeout": getattr(meta, "timeout", None),
        "model_validate": bool(getattr(meta, "model_validate", True)),
        "input_schema": dict(getattr(meta, "input_schema", None) or {}),
        "llm_result_fields": list(getattr(meta, "llm_result_fields", None) or []),
        "llm_result_schema": dict(getattr(meta, "llm_result_schema", None) or {}),
        "metadata": dict(getattr(meta, "metadata", None) or {}),
    }
    listing.update(unhandled_entry_contract_fields(meta, ENTRY_PROJECTION_SHAPED_FIELDS))
    return listing


def _dynamic_entry_registration(
    plugin_id: str, entry_id: str, meta: object, *, enabled: bool = True
) -> dict[str, object]:
    """The ``ENTRY_UPDATE`` register message for a dynamic entry (built, not sent)."""
    meta_dict: dict[str, object] = {
        "id": getattr(meta, "id", entry_id),
        "name": getattr(meta, "name", entry_id),
        "description": getattr(meta, "description", ""),
        "input_schema": dict(getattr(meta, "input_schema", None) or {}),
        "kind": getattr(meta, "kind", "action"),
        "auto_start": bool(getattr(meta, "auto_start", False)),
        "enabled": enabled,
        "metadata": dict(getattr(meta, "metadata", None) or {}),
    }
    llm_fields = getattr(meta, "llm_result_fields", None)
    if llm_fields:
        meta_dict["llm_result_fields"] = list(llm_fields)
    # Forward control fields with registration so the host uses declared budgets and result schemas.
    for name in ("timeout", "model_validate", "persist"):
        value = getattr(meta, name, None)
        if value is not None:
            meta_dict[name] = value
    llm_schema = getattr(meta, "llm_result_schema", None)
    if isinstance(llm_schema, Mapping):
        meta_dict["llm_result_schema"] = dict(llm_schema)
    # Any contract field not shaped above travels as-is, so a field added to
    # ENTRY_CONTRACT_FIELDS reaches the host without editing this payload.
    meta_dict.update(unhandled_entry_contract_fields(meta, ENTRY_PROJECTION_SHAPED_FIELDS))
    return {
        "type": "ENTRY_UPDATE",
        "action": "register",
        "plugin_id": plugin_id,
        "entry_id": entry_id,
        "meta": meta_dict,
    }


class PluginMeta(_SharedPluginMeta):
    """Plugin-facing metadata model."""


class NekoPluginBase(_SharedNekoPluginBase):
    """Plugin-facing base class with convenience helpers."""

    def __init__(self, ctx):
        super().__init__(ctx)
        # Promote plugin-facing helper instead of exposing the shared minimal contract.
        from .runtime import Plugins

        self.plugins = Plugins(self.ctx)
        self._system_info_client = None
        self.i18n = self._load_plugin_i18n()
        self._static_ui_config: dict[str, Any] | None = None
        self._list_actions: list[dict[str, Any]] = []
        self._dynamic_entries: dict[str, dict[str, Any]] = {}
        # Guards the duplicate check + insert of dynamic entries: plugin code
        # runs on several threads (command loop, timer threads), and readers
        # iterate over snapshots of the dict instead of the live view.
        self._dynamic_entries_lock = threading.Lock()
        # Internal collaborator owning LLM tool registration state, per-name
        # cross-loop serialisation locks, registration_id tracking, and cleanup.
        self._llm_tool_registry = _LlmToolRegistry(self)
        # Auto-register every method tagged with ``@llm_tool``. Doing
        # this at the end of ``super().__init__()`` means subclasses
        # don't need to remember to call anything — the decorator alone
        # is enough. The actual handler doesn't fire until the LLM
        # picks the tool, so it's safe to register before subclass
        # ``__init__`` finishes setting up state the handler reads
        # (e.g. config dicts, service clients).
        try:
            self._register_decorated_llm_tools()
        except Exception:
            # Never let auto-registration prevent the plugin from
            # constructing. The plugin can still register imperatively
            # later and the host's IPC consumer logs the failure.
            logger = getattr(self, "logger", None)
            if logger is not None:
                try:
                    logger.exception("Auto-registration of @llm_tool methods failed")
                except Exception:
                    # Logger itself failed — nothing left to do; matches
                    # the pattern used in ``_notify_host_comm`` above.
                    pass

    def _load_plugin_i18n(self) -> PluginI18n:
        meta: dict[str, object] = {"config_path": str(self.config_dir / "plugin.toml")}
        metadata = self.metadata
        if isinstance(metadata.get("i18n"), Mapping):
            meta["i18n"] = dict(metadata["i18n"])  # type: ignore[arg-type]
            config_path_obj = metadata.get("config_path")
            if isinstance(config_path_obj, (str, Path)):
                meta["config_path"] = str(config_path_obj)
            return load_plugin_i18n_from_meta(meta)

        config_path = getattr(self.ctx, "config_path", None)
        if isinstance(config_path, (str, Path)):
            meta["config_path"] = str(config_path)
            try:
                with Path(config_path).open("rb") as stream:
                    plugin_section = tomllib.load(stream).get("plugin")
                if isinstance(plugin_section, Mapping) and isinstance(plugin_section.get("i18n"), Mapping):
                    meta["i18n"] = dict(plugin_section["i18n"])  # type: ignore[arg-type]
            except Exception:
                pass
        return load_plugin_i18n_from_meta(meta)

    @property
    def plugin_id(self) -> str:
        return str(getattr(self.ctx, "plugin_id", "plugin"))

    @functools.cached_property
    def service(self) -> Any:
        """Facade for binding or declaring a local HTTP/SSE/WebSocket service."""
        from .service import PluginServiceFacade

        return PluginServiceFacade(self)

    @property
    def plugin_dir(self) -> Path:
        """Return the installed plugin payload directory."""
        return resolve_plugin_dir(self.ctx)

    @property
    def config_dir(self) -> Path:
        """Compatibility alias for :attr:`plugin_dir`."""
        return self.plugin_dir

    @property
    def storage_dir(self) -> Path:
        """Return the user storage directory assigned to this plugin."""
        return resolve_plugin_storage_dir(self.ctx)

    @property
    def runtime_config_path(self) -> Path:
        """Return the plugin's persistent runtime configuration path."""
        return resolve_plugin_runtime_config_path(self.ctx)

    def data_path(self, *parts: str) -> Path:
        base = resolve_plugin_data_dir(self.ctx)
        return base.joinpath(*parts) if parts else base

    def cache_path(self, *parts: str) -> Path:
        base = resolve_plugin_cache_dir(self.ctx)
        return base.joinpath(*parts) if parts else base

    def shared_path(self, *parts: str) -> Path:
        """Return a path in the directory this plugin publishes for other plugins.

        ``<data root>/plugin_shared/<this plugin's id>/``. This plugin writes
        there; other plugins read it with :meth:`shared_path_of`. Unlike the
        private state it is kept when the plugin is removed. The directory is
        not created by this call.
        """
        path = join_shared_path(resolve_plugin_shared_dir(self.plugin_id), parts)
        if path is None:
            raise ValidationError(
                "a shared path must stay inside the plugin's shared directory",
                code="shared_bad_path",
                plugin_id=self.plugin_id,
            )
        return path

    def shared_path_of(self, plugin_id: str, *parts: str) -> Path:
        """Return a path in another plugin's shared directory, for reading.

        The manifest must name that plugin under ``[plugin.shared] reads``;
        otherwise :class:`ValidationError` is raised. The files belong to the
        plugin that published them: read them, do not write them. Nothing
        enforces that (plugins are not sandboxed from each other); it is an
        agreement between plugins, not a security boundary.
        """
        wanted = str(plugin_id or "").strip()
        if not wanted or wanted not in resolve_shared_reads(self.ctx):
            raise ValidationError(
                f"plugin {self.plugin_id!r} does not declare that it reads the shared files of {wanted!r}; "
                'add it to [plugin.shared] reads in plugin.toml',
                code="shared_not_declared",
                plugin_id=self.plugin_id,
            )
        path = join_shared_path(resolve_plugin_shared_dir(wanted), parts)
        if path is None:
            raise ValidationError(
                "a shared path must stay inside the publishing plugin's shared directory",
                code="shared_bad_path",
                plugin_id=self.plugin_id,
            )
        return path

    @property
    def metadata(self) -> dict[str, Any]:
        value = self.ctx.metadata
        return dict(value) if isinstance(value, Mapping) else {}

    @property
    def bus(self):
        return self.ctx.bus

    @property
    def system_info(self):
        if self._system_info_client is None:
            from .runtime import SystemInfo

            self._system_info_client = SystemInfo(self.ctx)
        return self._system_info_client

    async def run_update(self, **kwargs: Any) -> object:
        return await self.ctx.run_update(**kwargs)

    async def export_push(self, **kwargs: Any) -> object:
        return await self.ctx.export_push(**kwargs)

    async def finish(self, **kwargs: Any) -> Any:
        """Build the result of the current call; the entry has to return it.

        When the Agent made the call, the conversation model gets the fields
        of ``data`` that the entry lists in ``llm_result_fields``, or
        ``data["reply"]`` when it lists none, or else the run's message.

        Those texts may contain ``{MASTER_NAME}`` and ``{LANLAN_NAME}``. In
        callbacks to the conversation model, the host expands each token whose corresponding name is set. Other tokens
        remain literal. Task-agent tool results, task HUD summaries and card
        highlights can show the literal tokens.

        Use this for character-aware text like
        ``\"{MASTER_NAME}'s screen recording ended and saved two clips.\"`` instead of hardcoded
        ``\"user\"`` / ``\"master\"`` / ``\"owner\"``, which feel generic and
        misbehave on multi-character setups. See docs/plugins/push-message.md
        ("Role-aware text") for details.
        """
        return await self.ctx.finish(**kwargs)

    def push_message(self, **kwargs: Any) -> PushMessageResult:
        """Stream a message from the plugin into the dialog channel.

        Role-aware text contract: the text in ``parts`` MAY contain
        ``{MASTER_NAME}`` / ``{LANLAN_NAME}`` placeholders; the host
        substitutes them at the injection boundary, per session. See :meth:`finish` for the rationale
        and docs/plugins/push-message.md ("Role-aware text") for the
        full guide.

        The returned receipt only reports immediate local submission.  It is
        not a host-consumption, generation, or playback acknowledgement.
        """
        return self.ctx.push_message(**kwargs)

    def include_router(self, router, *, prefix: str = "") -> None:
        super().include_router(router, prefix=prefix)

    def exclude_router(self, router) -> bool:
        return super().exclude_router(router)

    def get_router(self, name: str):
        for router in self._routers:
            router_name = router.name() if callable(getattr(router, "name", None)) else getattr(router, "name", None)
            if router_name == name:
                return router
        return None

    def list_routers(self) -> list[str]:
        names: list[str] = []
        for router in self._routers:
            router_name = router.name() if callable(getattr(router, "name", None)) else getattr(router, "name", None)
            if isinstance(router_name, str):
                names.append(router_name)
        return names

    def _notify_host_comm(self, payload: dict[str, Any]) -> None:
        queue = getattr(self._host_ctx, "message_queue", None)
        if queue is None:
            return
        try:
            queue.put_nowait(payload)
        except Exception:
            logger = getattr(self, "logger", None)
            if logger is not None:
                try:
                    logger.debug("failed to notify host comm: {}", payload.get("type", "unknown"))
                except Exception:
                    pass

    def _notify_static_ui_registered(self, config: dict[str, Any]) -> None:
        self._notify_host_comm({
            "type": "STATIC_UI_REGISTER",
            "plugin_id": self.plugin_id,
            "config": dict(config),
        })

    def _notify_list_actions_updated(self, actions: list[dict[str, Any]]) -> None:
        self._notify_host_comm({
            "type": "LIST_ACTIONS_UPDATE",
            "plugin_id": self.plugin_id,
            "actions": [dict(action) for action in actions],
        })

    def _notify_dynamic_entry_registered(self, entry_id: str, meta: EventMeta, *, enabled: bool = True) -> None:
        self._notify_host_comm(_dynamic_entry_registration(self.plugin_id, entry_id, meta, enabled=enabled))

    def _notify_dynamic_entry_unregistered(self, entry_id: str) -> None:
        self._notify_host_comm({
            "type": "ENTRY_UPDATE",
            "action": "unregister",
            "plugin_id": self.plugin_id,
            "entry_id": entry_id,
        })

    def register_static_ui(self, directory: str = "static", *, index_file: str = "index.html", cache_control: str = "no-cache") -> bool:
        static_dir = self.config_dir / directory
        index_path = static_dir / index_file
        if not static_dir.is_dir() or not index_path.is_file():
            return False
        self._static_ui_config = {
            "enabled": True,
            "directory": str(static_dir),
            "index_file": index_file,
            "cache_control": cache_control,
            "plugin_id": self.plugin_id,
        }
        self._notify_static_ui_registered(self._static_ui_config)
        return True

    def get_static_ui_config(self) -> dict[str, Any] | None:
        return self._static_ui_config

    def set_list_actions(self, actions: list[Mapping[str, Any]]) -> bool:
        normalized: list[dict[str, Any]] = []
        for index, action in enumerate(actions):
            if not isinstance(action, Mapping):
                raise TypeError(f"list action at index {index} must be a mapping")
            action_id = action.get("id")
            if not isinstance(action_id, str) or not action_id.strip():
                raise ValueError(f"list action at index {index} must define a non-empty 'id'")
            normalized.append({str(key): value for key, value in action.items() if isinstance(key, str)})
        self._list_actions = normalized
        self._notify_list_actions_updated(self._list_actions)
        return True

    def register_list_action(self, action: Mapping[str, Any]) -> bool:
        if not isinstance(action, Mapping):
            raise TypeError("action must be a mapping")
        action_id = action.get("id")
        if not isinstance(action_id, str) or not action_id.strip():
            raise ValueError("action must define a non-empty 'id'")
        action_id = action_id.strip()
        normalized = {str(key): value for key, value in action.items() if isinstance(key, str)}
        normalized["id"] = action_id
        next_actions = [item for item in self._list_actions if item.get("id") != action_id]
        next_actions.append(normalized)
        return self.set_list_actions(next_actions)

    def clear_list_actions(self) -> None:
        self._list_actions = []
        self._notify_list_actions_updated([])

    def get_list_actions(self) -> list[dict[str, Any]]:
        return [dict(action) for action in self._list_actions]

    def register_dynamic_entry(
        self,
        entry_id: str,
        handler,
        name: str = "",
        description: str = "",
        input_schema: dict[str, Any] | None = None,
        kind: str = "action",
        auto_start: bool = False,
        timeout: float | None = None,
        llm_result_fields: list[str] | None = None,
        output_schema: dict[str, Any] | None = None,
        permissions: list[str] | tuple[str, ...] | None = None,
    ) -> bool:
        """Register an entry at runtime.

        ``permissions`` narrows the entry to part of plugin.toml's declared
        permissions; it must be a subset of them, otherwise
        ``PermissionDeniedError`` (reason ``not_declared``) is raised and
        nothing is registered. Entry hooks targeting the entry join it.
        """
        if not callable(handler):
            raise TypeError("handler must be callable")
        if output_schema is not None and not isinstance(output_schema, Mapping):
            raise TypeError("output_schema must be a JSON schema mapping or None")
        if output_schema is not None:
            check_schema_depth(output_schema, "output_schema")
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError("entry_id must be a non-empty string")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise TypeError("timeout must be a number or None")
            timeout = float(timeout)
        entry_id = entry_id.strip()
        requested = normalize_narrowing(permissions, where=f"register_dynamic_entry({entry_id!r})")
        existing_entries = self.collect_entries()
        if entry_id in existing_entries or entry_id in self._dynamic_entries:
            raise EntryConflictError(f"duplicate entry id: {entry_id!r}")
        # After the conflict check, so a duplicate id still raises
        # EntryConflictError whatever it narrows to.
        narrowed = self._resolve_dynamic_entry_permissions(entry_id, requested)
        meta = EventMeta(
            event_type="plugin_entry",
            id=entry_id,
            name=name or entry_id,
            description=description,
            input_schema=input_schema,
            kind=kind,
            auto_start=auto_start,
            timeout=timeout,
            llm_result_fields=llm_result_fields,
            # Nested levels too: a caller reusing its dict cannot change the contract.
            output_schema=detached_copy(output_schema) if output_schema is not None else None,
            metadata={"dynamic": True, "enabled": True},
            permissions=narrowed,
        )
        if timeout is not None:
            meta.extra["timeout"] = timeout
        # Build the host message before touching local state: if building it
        # fails, nothing is half-registered and the same id can be retried.
        registration = _dynamic_entry_registration(self.plugin_id, entry_id, meta, enabled=True)
        with self._dynamic_entries_lock:
            # Checked again under the lock: another thread may have taken the
            # id since the check above.
            if entry_id in self._dynamic_entries:
                raise EntryConflictError(f"duplicate entry id: {entry_id!r}")
            self._dynamic_entries[entry_id] = {"meta": meta, "handler": handler, "enabled": True}
        self._components_changed()
        self._notify_host_comm(registration)
        return True

    def unregister_dynamic_entry(self, entry_id: str) -> bool:
        removed = self._dynamic_entries.pop(entry_id, None) is not None
        if removed:
            self._components_changed()
            self._notify_dynamic_entry_unregistered(entry_id)
        return removed

    def enable_entry(self, entry_id: str) -> bool:
        item = self._dynamic_entries.get(entry_id)
        if item is None:
            return False
        item["enabled"] = True
        self._components_changed()
        meta = item.get("meta")
        if meta is not None:
            current = dict(getattr(meta, "metadata", None) or {})
            current["enabled"] = True
            meta.metadata = current
            self._notify_dynamic_entry_registered(entry_id, meta, enabled=True)
        return True

    def disable_entry(self, entry_id: str) -> bool:
        item = self._dynamic_entries.get(entry_id)
        if item is None:
            return False
        item["enabled"] = False
        self._components_changed()
        meta = item.get("meta")
        if meta is not None:
            current = dict(getattr(meta, "metadata", None) or {})
            current["enabled"] = False
            meta.metadata = current
        self._notify_dynamic_entry_unregistered(entry_id)
        return True

    def is_entry_enabled(self, entry_id: str) -> bool | None:
        item = self._dynamic_entries.get(entry_id)
        if item is not None:
            return bool(item.get("enabled", True))
        entries = self.collect_entries()
        if entry_id in entries:
            return True
        return None

    def list_entries(self, include_disabled: bool = False) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        collected_entries = self.collect_entries()
        for entry_id, event_handler in collected_entries.items():
            meta = event_handler.meta
            dynamic_item = self._dynamic_entries.get(entry_id)
            enabled = bool(dynamic_item.get("enabled", True)) if dynamic_item is not None else True
            if enabled is False and not include_disabled:
                continue
            entries.append(_entry_listing(
                entry_id,
                meta,
                enabled=enabled is not False,
                dynamic=entry_id in self._dynamic_entries,
            ))
            seen.add(entry_id)
        if include_disabled:
            for entry_id, item in list(self._dynamic_entries.items()):
                if entry_id in seen:
                    continue
                entries.append(_entry_listing(
                    entry_id,
                    item.get("meta"),
                    enabled=bool(item.get("enabled", True)),
                    dynamic=True,
                ))
        return entries

    def _collect_event_handlers(self, wrap_with_hooks: bool = True) -> dict[tuple[str, str], EventHandler]:
        entries = super()._collect_event_handlers(wrap_with_hooks=wrap_with_hooks)
        # Snapshot: another thread may add or remove an entry meanwhile.
        for entry_id, item in list(self._dynamic_entries.items()):
            if item.get("enabled", True):
                meta = item.get("meta")
                handler = item.get("handler")
                if meta is not None and callable(handler):
                    entries[(meta.event_type, entry_id)] = EventHandler(meta=meta, handler=handler)
        return entries

    def report_status(self, status: dict[str, Any]) -> None:
        updater = getattr(self.ctx, "update_status", None)
        if callable(updater):
            updater(status)

    # ------------------------------------------------------------------
    # LLM tool registration (delegated to _llm_tool_registry.LlmToolRegistry)
    # ------------------------------------------------------------------

    def _ensure_llm_tool_registry(self) -> _LlmToolRegistry:
        registry = self.__dict__.get("_llm_tool_registry")
        if registry is None:
            registry = _LlmToolRegistry(self)
            self.__dict__["_llm_tool_registry"] = registry
        return registry

    @property
    def _llm_tools(self) -> dict[str, LlmToolMeta]:
        return self._ensure_llm_tool_registry()._tools

    @_llm_tools.setter
    def _llm_tools(self, value: dict[str, LlmToolMeta]) -> None:
        self._ensure_llm_tool_registry()._tools = value

    @property
    def _llm_tools_lock(self) -> threading.Lock:
        return self._ensure_llm_tool_registry()._tools_lock

    @_llm_tools_lock.setter
    def _llm_tools_lock(self, value: threading.Lock) -> None:
        self._ensure_llm_tool_registry()._tools_lock = value

    @property
    def _llm_tools_auto_registered(self) -> bool:
        return self._ensure_llm_tool_registry()._auto_registered

    @_llm_tools_auto_registered.setter
    def _llm_tools_auto_registered(self, value: bool) -> None:
        self._ensure_llm_tool_registry()._auto_registered = value

    @property
    def _llm_tool_locks(self) -> dict[str, list[Any]]:
        return self._ensure_llm_tool_registry()._name_locks

    @_llm_tool_locks.setter
    def _llm_tool_locks(self, value: dict[str, list[Any]]) -> None:
        self._ensure_llm_tool_registry()._name_locks = value

    @property
    def _llm_tool_locks_mutex(self) -> threading.Lock:
        return self._ensure_llm_tool_registry()._name_locks_mutex

    @_llm_tool_locks_mutex.setter
    def _llm_tool_locks_mutex(self, value: threading.Lock) -> None:
        self._ensure_llm_tool_registry()._name_locks_mutex = value

    def _notify_llm_tool_registered(self, meta: LlmToolMeta) -> None:
        self._notify_host_comm(meta.to_ipc_payload(plugin_id=self.plugin_id))

    def _notify_llm_tool_unregistered(self, name: str, *, role: str | None = None) -> None:
        self._notify_host_comm({
            "type": "LLM_TOOL_UNREGISTER",
            "plugin_id": self.plugin_id,
            "name": name,
            "role": role,
        })

    def _claim_llm_tool_locally(self, meta: LlmToolMeta, handler: Any) -> LlmToolMeta:
        return self._ensure_llm_tool_registry().claim_locally(meta, handler)

    def _holds_llm_tool_locally(self, name: str) -> bool:
        return self._ensure_llm_tool_registry().holds_locally(name)

    def _release_llm_tool_locally(self, meta: LlmToolMeta) -> bool:
        return self._ensure_llm_tool_registry().release_locally(meta)

    def _register_llm_tool_internal(self, meta: LlmToolMeta, handler: Any) -> None:
        self._ensure_llm_tool_registry().register_internal(meta, handler)

    @staticmethod
    def _build_llm_tool_meta(
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        timeout: float,
        role: str | None,
        reply_tail: bool,
        permissions: list[str] | tuple[str, ...] | None = None,
    ) -> LlmToolMeta:
        return _LlmToolRegistry.build_meta(
            name=name,
            description=description,
            parameters=parameters,
            timeout=timeout,
            role=role,
            reply_tail=reply_tail,
            permissions=permissions,
        )

    def _llm_tool_name_lock(
        self, name: str, request_timeout: float
    ) -> contextlib.AbstractAsyncContextManager[float]:
        return self._ensure_llm_tool_registry().name_lock(name, request_timeout)

    @staticmethod
    def _llm_tool_lock_timeout_result(build_result: Any, name: str, request_timeout: float) -> Any:
        return _LlmToolRegistry.lock_timeout_result(build_result, name, request_timeout)

    @staticmethod
    def _validate_llm_tool_timeout(timeout: float) -> None:
        _LlmToolRegistry.validate_timeout(timeout)

    @staticmethod
    def _validate_llm_tool_request_timeout(request_timeout: float) -> float:
        return _LlmToolRegistry.validate_request_timeout(request_timeout)

    async def _request_llm_tool_change(
        self,
        *,
        request_type: str,
        payload: dict[str, Any],
        request_timeout: float,
        build_result: Any,
    ) -> Any:
        return await self._ensure_llm_tool_registry().request_change(
            request_type=request_type,
            payload=payload,
            request_timeout=request_timeout,
            build_result=build_result,
        )

    def register_llm_tool(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        handler: Any,
        timeout: float = 30.0,
        role: str | None = None,
        reply_tail: bool = False,
        permissions: list[str] | None = None,
    ) -> bool:
        """Register an LLM tool at runtime (fire-and-forget).

        Use this for tools whose schema or set of arguments isn't known
        at class-definition time (e.g. driven by user configuration).
        Otherwise prefer the ``@llm_tool`` decorator which is auto-
        registered during startup.

        This is fire-and-forget: ``True`` means the tool was recorded
        locally and the host was notified, not that main_server accepted
        it. Use :meth:`register_llm_tool_async` to get the real outcome.

        Parameters
        ----------
        name:
            Model-visible tool identifier. Validated against the same
            pattern as the decorator (see ``validate_tool_name``).
        description:
            Free-text shown to the LLM. Be specific about behaviour.
        parameters:
            JSON Schema for the tool's arguments. ``None`` means no
            arguments.
        handler:
            Callable invoked when the LLM picks the tool. Receives the
            parsed JSON arguments as kwargs.
        timeout:
            Per-call timeout in seconds, at most 300: main_server refuses
            a larger one and the tool is not registered.
        role:
            Optional role/character to scope to. ``None`` is global.
        permissions:
            Optional narrowing, as on ``@llm_tool``: a subset of plugin.toml's
            declared permissions.

        Returns ``True`` on success. Raises ``ValueError`` for invalid
        names (including names made only of dots), ``EntryConflictError``
        for duplicates and ``PermissionDeniedError`` for a narrowing outside
        the declarations.
        """
        return self._ensure_llm_tool_registry().register(
            name=name,
            description=description,
            parameters=parameters,
            handler=handler,
            timeout=timeout,
            role=role,
            reply_tail=reply_tail,
            permissions=permissions,
        )

    def unregister_llm_tool(self, name: str) -> bool:
        """Unregister a previously-registered LLM tool by name (fire-and-forget).

        Removes the dynamic entry locally and notifies the host. Returns
        ``True`` if removed, ``False`` if not registered, and raises
        ``ValueError`` for an invalid name.
        """
        return self._ensure_llm_tool_registry().unregister(name)

    async def register_llm_tool_async(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        handler: Any,
        timeout: float = 30.0,
        role: str | None = None,
        reply_tail: bool = False,
        request_timeout: float = DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
        permissions: list[str] | None = None,
    ) -> LlmToolRegisterResult:
        """Register an LLM tool and wait for main_server's real answer.

        Same arguments as :meth:`register_llm_tool`, plus
        ``request_timeout`` (seconds to wait for the host). The host
        registers the tool with main_server and returns what it answered;
        see :class:`LlmToolRegisterResult` for the fields and error codes.

        The handler is installed locally before the request is sent (the
        model may call the tool as soon as main_server has it). When the
        result has ``ok=False`` the local registration is rolled back, so
        ``list_llm_tools()`` and the host stay in step and the same name
        can be registered again. When main_server may have stored the tool
        anyway (``rejected``: every role's sync failed after it was stored;
        ``timeout`` / ``host_unavailable``: outcome unknown;
        ``plugin_stopped``: the host's own withdrawal may have failed), the SDK then
        unregisters it once, still in order with this name's other async
        calls, and reports that in ``cleanup`` (up to 15s more than
        ``request_timeout``). If ``cleanup`` is not ``ok``, call
        :meth:`unregister_llm_tool_async` later. After a ``timeout`` the
        cleanup is best effort: main_server may still be processing the
        register and store it after the cleanup ran, so ``removed=False``
        does not prove nothing is left; call
        :meth:`unregister_llm_tool_async` again a little later when that
        matters. Each async registration carries its own registration id,
        and the cleanup and :meth:`unregister_llm_tool_async` remove only
        that registration: a cleanup that is still running on main_server
        after it timed out cannot remove a newer registration of the name
        (that role is reported in ``refused_roles`` with
        ``reason="different registration"``). Stopping the plugin also
        tries to clear the plugin's tools, but only best effort. A
        cancelled call rolls back locally but sends no cleanup.

        Async calls for the same name run one at a time, in call order
        (each waits for the previous one's answer, also across event
        loops such as timer threads; ``request_timeout`` covers that wait
        plus this call's own request). For example, in
        ``gather(register_llm_tool_async("t", ...),
        unregister_llm_tool_async("t"))`` the unregister is sent only after
        the register got its answer. The ordering is all this promises:
        check each call's own result (an unregister with ``ok=False``
        keeps the local handler; after a register ``timeout`` see
        ``cleanup`` above). The sync calls do not take part in that
        ordering: use one style per tool name.

        Raises ``ValueError`` for invalid or dot-only names, a
        ``request_timeout`` outside (0, 60] (the host's limit) or a
        ``timeout`` outside (0, 300] (main_server's bound),
        ``TypeError`` for a non-callable handler and
        ``EntryConflictError`` when the name is already registered
        locally and ``PermissionDeniedError`` for a narrowing outside
        plugin.toml's declarations -- like :meth:`register_llm_tool`. Host and main_server
        failures never raise; they come back in the result.
        """
        return await self._ensure_llm_tool_registry().register_async(
            name=name,
            description=description,
            parameters=parameters,
            handler=handler,
            timeout=timeout,
            role=role,
            reply_tail=reply_tail,
            request_timeout=request_timeout,
            permissions=permissions,
        )

    async def _remove_reported_llm_tool_registrations(
        self,
        name: str,
        role: str | None,
        first: LlmToolUnregisterResult,
        deadline: float,
        budget: float,
    ) -> LlmToolUnregisterResult:
        return await self._ensure_llm_tool_registry().remove_reported_registrations(
            name, role, first, deadline, budget,
        )

    async def _clean_up_failed_llm_tool_register(self, meta: LlmToolMeta) -> LlmToolUnregisterResult:
        return await self._ensure_llm_tool_registry().clean_up_failed_register(meta)

    async def unregister_llm_tool_async(
        self,
        name: str,
        *,
        request_timeout: float = DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
    ) -> LlmToolUnregisterResult:
        """Unregister an LLM tool and wait for main_server's real answer.

        The host removes the tool from main_server on behalf of this
        plugin only (``expected_source=plugin:{plugin_id}``): a name
        owned by another source is left alone and reported in
        ``refused_roles``. See :class:`LlmToolUnregisterResult` for the
        fields and error codes.

        The local handler is removed only when the result has
        ``ok=True``. On failure (some roles failed, timeout, host or
        main_server unavailable) the tool stays registered locally, as it
        does on the host, so the model's calls still reach a handler and
        calling this again retries.

        A name that is not registered locally is still sent to the host,
        for every role: after a register ``timeout`` main_server may hold
        the tool although the plugin rolled it back, and this is how the
        plugin removes it. If main_server removed nothing of this
        plugin's, the result is ``ok=False, error="not_registered"``.

        Async calls for the same name run one at a time, in call order;
        see :meth:`register_llm_tool_async`.

        Raises ``ValueError`` for an invalid name or ``request_timeout``.
        """
        return await self._ensure_llm_tool_registry().unregister_async(
            name, request_timeout=request_timeout,
        )

    def list_llm_tools(self) -> list[dict[str, Any]]:
        """Return the LLM tools this plugin currently has registered."""
        return self._ensure_llm_tool_registry().list_tools()

    def _register_decorated_llm_tools(self) -> int:
        """Discover every ``@llm_tool``-decorated method on ``self`` and
        register them as LLM tools.

        Idempotent across calls — the second invocation is a no-op
        because ``self._llm_tools`` already holds the registrations.
        Called automatically at the end of ``__init__``.
        Returns the number of tools registered on this call.
        """
        return self._ensure_llm_tool_registry().register_decorated()


__all__ = [
    "NEKO_PLUGIN_META_ATTR",
    "NEKO_PLUGIN_TAG",
    "NekoPluginBase",
    "PluginMeta",
]
