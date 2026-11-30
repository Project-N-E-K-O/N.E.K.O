"""Persistent identities of authoring workbench projects.

Only the project identity, its source directory and two workbench-only
settings are stored; every other attribute is read from the project itself
when listed. The settings are optional keys: ``familiar_project`` names the
familiar (task agent) project the plugin is written for and
``familiar_workdir`` is that project's directory (both set or both absent),
``in_development``
keeps a plugin away from the task brain, the main dialogue and automatic hot
reload. A record without them reads as no familiar project and not in
development, and a record is written back without the keys that hold their
default, so a file that never used them stays readable by older builds.
Mutating callers must hold the cross-process plugin operation lock; the
thread lock fences the read-modify-write cycle inside one process.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from plugin import settings
from plugin.server.domain.plugin_project_errors import ProjectErrorCode as Code
from plugin.server.domain.plugin_project_errors import project_error
from utils.file_utils import atomic_write_json, read_json_tolerating_replace

STORE_VERSION = 1
_REQUIRED_FIELDS = frozenset({"project_id", "source_dir", "added_at"})
_OPTIONAL_FIELDS = frozenset({"familiar_project", "familiar_workdir", "in_development"})
_lock = threading.RLock()


@dataclass(frozen=True)
class ProjectRecord:
    project_id: str
    source_dir: Path
    added_at: str
    familiar_project: str | None = None
    familiar_workdir: Path | None = None
    in_development: bool = False


def store_path() -> Path:
    return settings.get_plugin_state_root().parent / "plugin-authoring.json"


def _parse(data: object) -> list[ProjectRecord]:
    if not isinstance(data, dict) or data.keys() != {"version", "projects"}:
        raise ValueError("unexpected top-level structure")
    if data["version"] != STORE_VERSION:
        raise ValueError(f"unsupported version {data['version']!r}")
    if not isinstance(data["projects"], list):
        raise ValueError("projects must be a list")
    records: list[ProjectRecord] = []
    ids: set[str] = set()
    dirs: set[Path] = set()
    for item in data["projects"]:
        if (
            not isinstance(item, dict)
            or not _REQUIRED_FIELDS <= item.keys()
            or not item.keys() <= _REQUIRED_FIELDS | _OPTIONAL_FIELDS
        ):
            raise ValueError("invalid project record")
        if not all(isinstance(item[key], str) and item[key] for key in _REQUIRED_FIELDS):
            raise ValueError("project fields must be non-empty strings")
        familiar_project = item.get("familiar_project")
        if familiar_project is not None and not (
            isinstance(familiar_project, str) and familiar_project
        ):
            raise ValueError("familiar_project must be a non-empty string or null")
        raw_workdir = item.get("familiar_workdir")
        if raw_workdir is not None and not (
            isinstance(raw_workdir, str)
            and raw_workdir
            and not any(ord(char) < 0x20 for char in raw_workdir)
        ):
            raise ValueError("familiar_workdir must be a non-empty path or null")
        familiar_workdir = Path(raw_workdir) if raw_workdir is not None else None
        if familiar_workdir is not None and not familiar_workdir.is_absolute():
            raise ValueError("familiar_workdir must be absolute")
        if (familiar_project is None) != (familiar_workdir is None):
            raise ValueError("familiar_project and familiar_workdir go together")
        in_development = item.get("in_development", False)
        if not isinstance(in_development, bool):
            raise ValueError("in_development must be a boolean")
        source_dir = Path(item["source_dir"])
        if not source_dir.is_absolute():
            raise ValueError("source_dir must be absolute")
        if item["project_id"] in ids or source_dir in dirs:
            raise ValueError("duplicate project record")
        ids.add(item["project_id"])
        dirs.add(source_dir)
        records.append(
            ProjectRecord(
                item["project_id"],
                source_dir,
                item["added_at"],
                familiar_project=familiar_project,
                familiar_workdir=familiar_workdir,
                in_development=in_development,
            )
        )
    return records


def _read() -> list[ProjectRecord]:
    path = store_path()
    try:
        data = read_json_tolerating_replace(path)
    except FileNotFoundError:
        return []
    except OSError as exc:
        # Still locked or inaccessible after the busy-file retries; the content
        # may be intact, so this must not be reported as damage.
        raise project_error(
            Code.PROJECT_STORE_UNREADABLE, f"Cannot read {path.name}: {exc}", 503
        ) from exc
    except ValueError as exc:
        raise project_error(
            Code.PROJECT_STORE_INVALID, f"{path.name} is not valid JSON: {exc}", 500
        ) from exc
    try:
        return _parse(data)
    except ValueError as exc:
        # Never fall back to an empty list: the next write would erase the file.
        raise project_error(
            Code.PROJECT_STORE_INVALID, f"{path.name} is invalid: {exc}", 500
        ) from exc


def _serialize(record: ProjectRecord) -> dict[str, object]:
    item: dict[str, object] = {
        "project_id": record.project_id,
        "source_dir": str(record.source_dir),
        "added_at": record.added_at,
    }
    # Defaults are left out, so such a record keeps the original key set.
    if record.familiar_project is not None:
        item["familiar_project"] = record.familiar_project
    if record.familiar_workdir is not None:
        item["familiar_workdir"] = str(record.familiar_workdir)
    if record.in_development:
        item["in_development"] = True
    return item


def _write(records: list[ProjectRecord]) -> None:
    path = store_path()
    data = {
        "version": STORE_VERSION,
        "projects": [_serialize(record) for record in records],
    }
    try:
        atomic_write_json(path, data)
    except OSError as exc:
        raise project_error(
            Code.PROJECT_STORE_WRITE_FAILED, f"Cannot write {path.name}: {exc}", 500
        ) from exc


def list_records() -> list[ProjectRecord]:
    with _lock:
        return _read()


def add_record(
    source_dir: Path,
    *,
    familiar_project: str | None = None,
    familiar_workdir: Path | None = None,
    in_development: bool = False,
) -> ProjectRecord:
    """Register an absolute, already validated directory."""
    with _lock:
        records = _read()
        if any(record.source_dir == source_dir for record in records):
            raise project_error(
                Code.PROJECT_ALREADY_REGISTERED,
                f"Project directory is already in the workbench: {source_dir}",
                409,
            )
        record = ProjectRecord(
            project_id=uuid4().hex,
            source_dir=source_dir,
            added_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            familiar_project=familiar_project,
            familiar_workdir=familiar_workdir,
            in_development=in_development,
        )
        _write([*records, record])
        return record


def remove_record(project_id: str) -> ProjectRecord:
    with _lock:
        records = _read()
        record = next((item for item in records if item.project_id == project_id), None)
        if record is None:
            raise project_error(
                Code.PROJECT_NOT_FOUND, f"Project is not in the workbench: {project_id}", 404
            )
        _write([item for item in records if item is not record])
        return record


_UNSET = object()


def update_record(
    project_id: str,
    *,
    familiar: object = _UNSET,
    in_development: object = _UNSET,
) -> tuple[ProjectRecord, ProjectRecord]:
    """Change the workbench settings of one record; returns (before, after).

    ``familiar`` takes a validated ``(name, absolute directory)`` pair, or
    None for no familiar project; an argument left out keeps its value.
    Nothing is written when nothing changes.
    """
    changes: dict[str, object] = {}
    if familiar is not _UNSET:
        name, workdir = familiar if familiar is not None else (None, None)  # type: ignore[misc]
        changes["familiar_project"] = name
        changes["familiar_workdir"] = workdir
    if in_development is not _UNSET:
        changes["in_development"] = bool(in_development)
    with _lock:
        records = _read()
        index = next(
            (i for i, item in enumerate(records) if item.project_id == project_id), None
        )
        if index is None:
            raise project_error(
                Code.PROJECT_NOT_FOUND, f"Project is not in the workbench: {project_id}", 404
            )
        before = records[index]
        after = replace(before, **changes)
        if after != before:
            records[index] = after
            _write(records)
        return before, after
