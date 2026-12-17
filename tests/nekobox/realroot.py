"""Check that a run left this machine's real N.E.K.O data alone.

Two independent pieces of evidence go into every run record:

- **What the write guard refused.** The guard (``tests/real_data_write_guard.py``)
  refuses any write below a real data directory, in the orchestrator and in
  the child, and keeps each attempt. An empty list means nothing even tried.
- **A before/after listing** of every file below those directories: path,
  size and modification time. This also catches what the guard cannot see
  (native code writing without a Python call).

The listing can change for reasons that have nothing to do with the run: if
the real application is open while the sandbox runs, it writes its own logs
and memory. :func:`real_app_ports_in_use` records whether that was the case so
a difference can be read correctly.
"""
from __future__ import annotations

import os
import socket
import stat
from typing import Any

#: Default ports of the real application's main and memory servers.
REAL_APP_PORTS = (48911, 48912)


class Snapshot(dict):
    """``{file path: (size, mtime_ns)}``, plus what the listing could not read.

    A directory that could not be listed, or a file that could not be looked
    at, is in ``unreadable``: nothing is known about it, which is not the same
    as knowing it did not change.
    """

    def __init__(self) -> None:
        super().__init__()
        self.unreadable: list[str] = []

    def __eq__(self, other: object) -> bool:
        # Two listings are the same only if they also failed to read the same
        # places: "saw these files" and "saw these files, could not look into
        # that directory" are different findings.
        if isinstance(other, Snapshot):
            return dict.__eq__(self, other) and sorted(self.unreadable) == sorted(other.unreadable)
        return dict.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = None  # type: ignore[assignment] - mutable, like the dict it is


def snapshot(roots: tuple[str, ...] | list[str]) -> Snapshot:
    """Map every file below ``roots`` to ``(size, mtime_ns)``. Missing roots are skipped."""
    files = Snapshot()
    for root in roots:
        # os.path.isdir() answers False for "not there" and for "there, but I
        # may not look" alike. Only the first means there is nothing to list.
        try:
            is_directory = stat.S_ISDIR(os.stat(root).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            files.unreadable.append(root)
            continue
        if not is_directory:
            continue
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            else:
                                info = entry.stat(follow_symlinks=False)
                                files[entry.path] = (info.st_size, info.st_mtime_ns)
                        except OSError:
                            files.unreadable.append(entry.path)
            except OSError:
                files.unreadable.append(current)
    return files


def diff(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> dict[str, list[str]]:
    """Files added, removed and changed between two snapshots."""
    added = sorted(path for path in after if path not in before)
    removed = sorted(path for path in before if path not in after)
    changed = sorted(path for path in after if path in before and after[path] != before[path])
    return {"added": added, "removed": removed, "changed": changed}


def real_app_ports_in_use(ports: tuple[int, ...] = REAL_APP_PORTS) -> list[int]:
    """Which of the real application's ports something is listening on right now."""
    listening = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                listening.append(port)
    return listening


def report(
    *,
    roots: tuple[str, ...] | list[str],
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
    refused: list[dict[str, Any]],
    real_app_ports_before: list[int],
    real_app_ports_after: list[int],
) -> dict[str, Any]:
    """The real-data section of a run summary.

    ``clean`` is only true when the whole of every root could be listed both
    times, nothing differs, and the guard refused nothing. ``complete`` says
    whether the listing itself was whole.
    """
    changes = diff(before, after)
    total_changes = sum(len(paths) for paths in changes.values())
    unreadable = sorted(set(getattr(before, "unreadable", [])) | set(getattr(after, "unreadable", [])))
    return {
        "guarded_roots": list(roots),
        "files_before": len(before),
        "files_after": len(after),
        "added": changes["added"][:200],
        "removed": changes["removed"][:200],
        "changed": changes["changed"][:200],
        "total_changes": total_changes,
        "complete": not unreadable,
        "unreadable": unreadable[:200],
        "unreadable_count": len(unreadable),
        "refused_writes": [
            {"event": item.get("event"), "path": item.get("path"), "pid": item.get("pid")} for item in refused
        ],
        "real_app_ports_listening_before": real_app_ports_before,
        "real_app_ports_listening_after": real_app_ports_after,
        "clean": total_changes == 0 and not refused and not unreadable,
    }


__all__ = ["REAL_APP_PORTS", "Snapshot", "diff", "real_app_ports_in_use", "report", "snapshot"]
