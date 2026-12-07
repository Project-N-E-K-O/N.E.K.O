"""Atomic storage of plugin model settings in the selected runtime root."""
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import ValidationError

from plugin.logging_config import get_logger
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.model_config import PluginModelsConfig, has_retired_defaults
from utils.file_utils import read_json_tolerating_replace

CONFIG_FILENAME = "plugin_models.json"
_write_lock = threading.RLock()
T = TypeVar("T")
logger = get_logger("server.model_config_store")
# Slot ids already reported for a retired default, so a document read on every
# request logs each slot once per process rather than on every call.
_reported_retired: set[str] = set()


def _report_retired_defaults(raw: object) -> None:
    slots = raw.get("slots") if isinstance(raw, dict) else None
    if not isinstance(slots, dict):
        return
    for slot_id, slot in slots.items():
        if (
            isinstance(slot_id, str)
            and slot_id not in _reported_retired
            and isinstance(slot, dict)
            and has_retired_defaults(slot.get("defaults"))
        ):
            _reported_retired.add(slot_id)
            logger.warning(
                "Model slot {} has a saved default temperature; it is ignored (plugin model "
                "requests carry no temperature, the provider default applies) and is "
                "removed the next time plugin model settings are saved",
                slot_id,
            )


class ModelConfigStore:
    def __init__(self, config_manager: Any = None):
        self._config_manager = config_manager

    def _manager(self):
        if self._config_manager is not None:
            return self._config_manager
        from utils.config_manager import get_config_manager

        return get_config_manager()

    def _read_with_presence(self, cm) -> tuple[PluginModelsConfig, bool]:
        path = cm.get_runtime_config_path(CONFIG_FILENAME)
        try:
            raw = read_json_tolerating_replace(path)
        except FileNotFoundError:
            from utils.config_manager.api_protocol_migration import PLUGIN_PROTOCOL_MIGRATION_VERSION

            # Nothing saved before the migration existed: nothing to migrate, ever.
            return PluginModelsConfig(protocol_migration_version=PLUGIN_PROTOCOL_MIGRATION_VERSION), False
        except (OSError, ValueError, UnicodeError) as exc:
            raise ServerDomainError(
                "MODEL_CONFIG_READ_FAILED", "Plugin model configuration could not be read", 500
            ) from exc
        _report_retired_defaults(raw)
        try:
            config = PluginModelsConfig.model_validate(raw)
        except ValidationError as exc:
            # Never include validation inputs: this document contains credentials.
            raise ServerDomainError(
                "MODEL_CONFIG_INVALID", "Plugin model configuration is invalid; existing file was preserved", 500
            ) from exc
        # Old manual slots get the protocol their address implied; read in memory
        # every time until the next save persists it (with the migration version).
        from utils.config_manager.api_protocol_migration import migrate_plugin_slot_protocols

        migrate_plugin_slot_protocols(config)
        return config, True

    def _read(self, cm) -> PluginModelsConfig:
        config, _ = self._read_with_presence(cm)
        return config

    def read(self) -> PluginModelsConfig:
        return self._read(self._manager())

    def update(
        self,
        change: Callable[[PluginModelsConfig], T],
        *,
        skip_if_unchanged: bool = False,
    ) -> T:
        from utils.cloudsave_runtime import cloudsave_writable_transaction

        cm = self._manager()
        # The transaction coordinates with cross-process storage maintenance.
        # The local lock also covers concurrent writes when cloudsave is disabled.
        with _write_lock, cloudsave_writable_transaction(cm, operation="save", target=CONFIG_FILENAME):
            config, existed = self._read_with_presence(cm)
            before = config.model_dump(mode="json") if (skip_if_unchanged and existed) else None
            result = change(config)
            try:
                validated = PluginModelsConfig.model_validate(config.model_dump())
            except ValidationError as exc:
                raise ServerDomainError(
                    "MODEL_CONFIG_INVALID", "Invalid model slot or binding references", 400
                ) from exc
            payload = validated.model_dump(mode="json")
            if not (skip_if_unchanged and existed and payload == before):
                try:
                    cm.save_json_config(CONFIG_FILENAME, payload)
                except OSError as exc:
                    raise ServerDomainError(
                        "MODEL_CONFIG_WRITE_FAILED", "Plugin model configuration could not be saved", 500
                    ) from exc
        return result
