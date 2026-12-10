"""Advisory reports are independent of persistent user authorization.

Stored under ``<DATA_ROOT>/plugin-runtime/capability-reports/<sha256(id)>.json``
(resolved lazily via :func:`resolve_runtime_data_root`), completely decoupled
from ``config/`` and ``plugin_host_state.json``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from plugin.server.infrastructure.config_storage import atomic_write_bytes
from utils.file_utils import read_json_tolerating_replace

CAPABILITY_REPORTS_REL_DIR = Path("plugin-runtime") / "capability-reports"


def resolve_capability_reports_root() -> Path:
    """Resolve ``<DATA_ROOT>/plugin-runtime/capability-reports`` lazily."""
    from plugin.sdk.shared.core.base_runtime import resolve_runtime_data_root

    return resolve_runtime_data_root() / CAPABILITY_REPORTS_REL_DIR


class CapabilityReportStore:
    def __init__(self, root: Path | None = None):
        self._root = root

    def _path(self, plugin_id: str) -> Path:
        root = self._root or resolve_capability_reports_root()
        return root / (hashlib.sha256(plugin_id.encode()).hexdigest() + ".json")

    def read(self, plugin_id: str) -> dict | None:
        try:
            value = read_json_tolerating_replace(self._path(plugin_id))
        except FileNotFoundError:
            return None
        if not isinstance(value, dict) or "status" not in value:
            raise ValueError("Invalid capability report")
        return value

    def save(self, plugin_id: str, report: dict) -> None:
        path = self._path(plugin_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(
            target=path,
            payload=json.dumps(report, ensure_ascii=False).encode(),
            prefix="capabilities-",
        )

    def delete(self, plugin_id: str) -> None:
        self._path(plugin_id).unlink(missing_ok=True)


report_store = CapabilityReportStore()
