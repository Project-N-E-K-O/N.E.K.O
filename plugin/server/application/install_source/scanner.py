"""Plugin directory scanner for the install-source lock subsystem.

See design §4 and task 2.1. The scanner walks the two PLUGIN_CONFIG_ROOTS
(``builtin_root`` / ``user_root``), enumerates their **top-level**
subdirectories, and produces a :class:`DiscoveredPlugin` record for each
one. The output feeds the reconciler's three-way diff in
:class:`InstallSourceManager` (design §6.2).

Design notes
------------

* **Top-level only**: only the immediate children of each root are scanned
  — nested "plugin-inside-plugin" layouts are never treated as independent
  plugins. This matches the primary-key semantics of Req 4.1, where the
  key is ``(root_id, directory_name)`` and ``directory_name`` is always a
  single path component under the root.

* **Hidden / private directories are skipped**: names starting with ``.``
  or ``_`` are ignored. These are reserved for VCS metadata
  (``.git``, ``.DS_Store``) and in-progress installer scratch areas
  (``_staging``), neither of which is a real plugin.

* **Symlinks are skipped**: per the task description a scanned child must
  satisfy ``is_dir() and not is_symlink()``. We do NOT follow symlinks
  into plugin trees because :func:`classify_plugin_path` resolves paths
  through :meth:`Path.resolve`, and a symlink pointing outside the root
  would either spuriously classify as ``PATH_OUTSIDE_ROOTS`` or
  cross-contaminate the ``builtin``/``user`` boundary.

* **Plugin-id best-effort (Fix 1)**: :meth:`_load_plugin_id` reads
  ``plugin.toml`` if present. Any failure — missing file, unreadable TOML,
  wrong types, permission errors — collapses to ``""``. Write-path callers
  (``record_import`` / ``record_market``) reuse the same staticmethod so
  that the ``plugin_id`` column is populated as soon as the directory is
  materialised, without waiting for the next reconcile.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from plugin.logging_config import get_logger
from plugin.server.application.install_source.manager import (
    InstallSourceError,
    classify_plugin_path,
)
from plugin.server.application.install_source.models import RootId
from plugin.server.application.plugins.code_catalog import (
    PluginCodeCatalog,
    is_symlink_or_reparse_point,
    normalize_rel_key,
    same_physical_path,
)

if TYPE_CHECKING:
    from plugin.server.infrastructure.host_state_store import HostStateStore

logger = get_logger("server.application.install_source")


_norm_rel_key = normalize_rel_key


@dataclass(frozen=True)
class DiscoveredPlugin:
    """A single plugin directory discovered by :class:`PluginDirectoryScanner`.

    ``directory_path`` is always the resolved absolute path (via
    :meth:`Path.resolve` with ``strict=False``) so that downstream callers
    can rely on it for primary-key lookups without re-normalising.

    ``plugin_id`` may be ``""`` when ``plugin.toml`` is missing or
    unreadable (Fix 1 / Req 3.3). Callers that need a guaranteed
    non-empty id must fall back to ``directory_name`` as the
    human-visible label.
    """

    root_id: RootId
    directory_name: str
    directory_path: Path
    plugin_id: str


class PluginDirectoryScanner:
    """Enumerate plugin directories under the two PLUGIN_CONFIG_ROOTS.

    The scanner is stateless between :meth:`scan` calls — each invocation
    re-reads the filesystem. Roots are resolved once in ``__init__`` so
    that relative-path inputs still classify correctly even if the CWD
    changes between construction and scanning.
    """

    def __init__(
        self,
        builtin_root: Path,
        user_root: Path,
        *,
        host_state_store: HostStateStore | None = None,
    ) -> None:
        # Normalise both roots up front. ``strict=False`` keeps us happy
        # when e.g. a fresh test tmp_path hasn't materialised the
        # directory yet — :meth:`scan` handles missing-root gracefully.
        self._builtin_root: Path = builtin_root.resolve(strict=False)
        self._user_root: Path = user_root.resolve(strict=False)
        self._host_state_store = host_state_store

    def scan(self) -> list[DiscoveredPlugin]:
        """Return a list of every plugin directory under either root.

        Combines:
        1. Immediate valid subdirectories under ``builtin_root``.
        2. Active user ``HostStateStore`` ``rel_code_path`` entries (both
           compact ``.g/<8hex>/<id>`` generations and tracked legacy flat dirs)
           that exist on disk and are not queued in ``pending_gc``.
        3. Unmanaged manual drop-ins under ``user_root`` via
           :meth:`PluginCodeCatalog.scan_unmanaged_manual_dropins` (skipping
           ``.g``, ``.v``, dot/underscore dirs, symlinks, and ``pending_gc``),
           plus bare manifest-less subdirectories for reconciler completeness.

        Missing roots, symlinked roots, non-directory roots, or permission
        errors all degrade gracefully without raising.
        """
        discovered: list[DiscoveredPlugin] = []
        discovered.extend(self._scan_builtin_root())
        discovered.extend(self._scan_user_root())
        return discovered

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _scan_builtin_root(self) -> list[DiscoveredPlugin]:
        """Enumerate ``builtin_root`` immediate plugin directories. Never raises."""
        root = self._builtin_root
        if not root.exists() or not root.is_dir() or is_symlink_or_reparse_point(root):
            return []

        try:
            children = sorted(root.iterdir())
        except (PermissionError, OSError) as exc:
            logger.warning(
                "PluginDirectoryScanner: cannot iterate root builtin (%s): %s",
                root,
                exc,
            )
            return []

        out: list[DiscoveredPlugin] = []
        for child in children:
            name = child.name
            if name.startswith(".") or name.startswith("_"):
                continue
            if is_symlink_or_reparse_point(child):
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError as exc:
                logger.warning(
                    "PluginDirectoryScanner: skipping %s due to stat error: %s",
                    child,
                    exc,
                )
                continue

            resolved = child.resolve(strict=False)
            try:
                classified_root_id, directory_name = classify_plugin_path(
                    resolved,
                    builtin_root=self._builtin_root,
                    user_root=self._user_root,
                )
            except InstallSourceError as exc:
                logger.warning(
                    "PluginDirectoryScanner: %s classified outside roots: %s",
                    resolved,
                    exc,
                )
                continue

            out.append(
                DiscoveredPlugin(
                    root_id=classified_root_id,
                    directory_name=directory_name,
                    directory_path=resolved,
                    plugin_id=self._load_plugin_id(resolved),
                )
            )
        return out

    def _scan_user_root(self) -> list[DiscoveredPlugin]:
        """Enumerate active ``HostStateStore`` user installs + unmanaged manual drop-ins."""
        root = self._user_root
        if not root.exists() or not root.is_dir() or is_symlink_or_reparse_point(root):
            return []

        catalog = PluginCodeCatalog(
            user_exec_root=self._user_root,
            builtin_root=self._builtin_root,
            host_state_store=self._host_state_store,
        )
        snap = catalog.healthy_snapshot()

        by_exact_rel: dict[str, DiscoveredPlugin] = {}
        by_norm_rel: dict[str, list[DiscoveredPlugin]] = {}

        def _is_duplicate_discovery(rel_posix: str, abs_dir: Path) -> bool:
            if rel_posix in by_exact_rel:
                return True
            for prev in by_norm_rel.get(normalize_rel_key(rel_posix), ()):
                if same_physical_path(abs_dir, prev.directory_path):
                    return True
            return False

        def _add_discovery(disc: DiscoveredPlugin) -> None:
            by_exact_rel[disc.directory_name] = disc
            by_norm_rel.setdefault(normalize_rel_key(disc.directory_name), []).append(disc)

        # 1. Active HostStateStore rel_code_path entries (.g/<8hex>/<id> & tracked flat)
        for _pid, inst in catalog.active_user_install_records(snap):
            rel_raw = inst.get("rel_code_path")
            if not isinstance(rel_raw, str) or not rel_raw:
                continue
            rel_posix = rel_raw.replace("\\", "/").strip("/")
            if not rel_posix or rel_posix in by_exact_rel:
                continue
            try:
                abs_dir = catalog.resolve_rel_code_path(rel_posix, root_id="user")
            except ValueError:
                continue
            if is_symlink_or_reparse_point(abs_dir):
                continue
            try:
                if not abs_dir.is_dir():
                    continue
            except OSError:
                continue
            if not catalog.is_user_managed_code_path(abs_dir):
                continue
            if _is_duplicate_discovery(rel_posix, abs_dir) or catalog.is_pending_gc_path(
                rel_posix, abs_dir, snap=snap
            ):
                continue
            _add_discovery(
                DiscoveredPlugin(
                    root_id="user",
                    directory_name=rel_posix,
                    directory_path=abs_dir,
                    plugin_id=self._load_plugin_id(abs_dir),
                )
            )

        # 2. Unmanaged manual drop-ins with manifests via PluginCodeCatalog
        for dropin_dir in catalog.scan_unmanaged_manual_dropins():
            rel_posix = dropin_dir.name
            if _is_duplicate_discovery(rel_posix, dropin_dir) or catalog.is_pending_gc_path(
                rel_posix, dropin_dir, snap=snap
            ):
                continue
            _add_discovery(
                DiscoveredPlugin(
                    root_id="user",
                    directory_name=rel_posix,
                    directory_path=dropin_dir,
                    plugin_id=self._load_plugin_id(dropin_dir),
                )
            )

        # 3. Bare immediate user directories without plugin.toml (still skipping
        #    .g, .v, dot/underscore dirs, symlinks, and pending_gc).
        try:
            children = sorted(root.iterdir())
        except (PermissionError, OSError) as exc:
            logger.warning(
                "PluginDirectoryScanner: cannot iterate root user (%s): %s",
                root,
                exc,
            )
            children = []

        for child in children:
            name = child.name
            if name.startswith(".") or name.startswith("_"):
                continue
            if name in by_exact_rel:
                continue
            if is_symlink_or_reparse_point(child):
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError as exc:
                logger.warning(
                    "PluginDirectoryScanner: skipping %s due to stat error: %s",
                    child,
                    exc,
                )
                continue
            resolved = child.resolve(strict=False)
            if not catalog.is_user_managed_code_path(resolved):
                continue
            if _is_duplicate_discovery(name, resolved) or catalog.is_pending_gc_path(
                name, resolved, snap=snap
            ):
                continue
            _add_discovery(
                DiscoveredPlugin(
                    root_id="user",
                    directory_name=name,
                    directory_path=resolved,
                    plugin_id=self._load_plugin_id(resolved),
                )
            )

        return sorted(by_exact_rel.values(), key=lambda item: item.directory_name)

    @staticmethod
    def _load_plugin_id(dir_path: Path) -> str:
        """Best-effort read of the plugin id from ``plugin.toml`` (Fix 1).

        Lookup order:

        1. ``[plugin] id = "..."`` — the canonical layout used by the
           sample plugins shipped in this repo.
        2. Top-level ``id = "..."`` — accepted for forward compatibility
           with older / simpler plugin manifests.

        Any failure — missing ``plugin.toml``, invalid TOML, wrong value
        type, empty string, permission errors, OS errors — returns
        ``""`` without raising. The caller is expected to treat an
        empty id as a placeholder (Req 3.3) and fall back to
        ``directory_name`` for display purposes.

        This is exposed as a ``@staticmethod`` so that the write path
        in :class:`InstallSourceManager` can reuse exactly the same
        extraction logic without instantiating a scanner.
        """

        toml_path = dir_path / "plugin.toml"
        try:
            if not toml_path.is_file():
                return ""
            with toml_path.open("rb") as fp:
                data = tomllib.load(fp)
        except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
            logger.debug(
                "PluginDirectoryScanner: unable to read plugin.toml at %s: %s",
                toml_path,
                exc,
            )
            return ""

        # Prefer [plugin] id over a top-level id.
        plugin_section = data.get("plugin")
        if isinstance(plugin_section, dict):
            candidate = plugin_section.get("id")
            if isinstance(candidate, str) and candidate:
                return candidate

        candidate = data.get("id")
        if isinstance(candidate, str) and candidate:
            return candidate

        return ""
