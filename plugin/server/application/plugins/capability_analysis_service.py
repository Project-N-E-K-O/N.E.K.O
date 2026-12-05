"""Post-commit, advisory capability analysis scheduling and reports."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import threading
import tomllib
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from plugin.core.capability_analysis import (
    ANALYZER_VERSION,
    MAX_FILES,
    analyze_capabilities,
    iter_capability_sources,
    read_capability_sources,
    skipped_inventory,
)
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    hold_plugin_operation_file_lock,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.capability_reports import report_store

logger = get_logger("server.plugins.capability_analysis")


def plugin_source(plugin_id: str) -> tuple[Path, str]:
    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(plugin_id)
        path = meta.get("config_path") if isinstance(meta, dict) else None
        version = str(meta.get("version") or "") if isinstance(meta, dict) else ""
    if not path:
        raise ServerDomainError("PLUGIN_NOT_FOUND", "Plugin not found", 404)
    return Path(path).parent, version


def _hash_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _root_scope_tag(root: Path) -> str:
    """Return a non-absolute scope identity for ``root`` without leaking host paths."""
    resolved = Path(root).expanduser().resolve(strict=False)
    try:
        from plugin.settings import (
            PLUGIN_CONFIG_ROOTS,
            get_builtin_plugin_config_root,
            get_user_plugin_exec_root,
        )

        user_root = get_user_plugin_exec_root().resolve(strict=False)
        try:
            rel = resolved.relative_to(user_root).as_posix()
            if rel and rel != ".":
                return f"user:{rel}"
        except ValueError:
            pass

        builtin_root = get_builtin_plugin_config_root().resolve(strict=False)
        try:
            rel = resolved.relative_to(builtin_root).as_posix()
            if rel and rel != ".":
                return f"builtin:{rel}"
        except ValueError:
            pass

        for idx, cfg_root in enumerate(PLUGIN_CONFIG_ROOTS):
            try:
                rel = resolved.relative_to(Path(cfg_root).resolve(strict=False)).as_posix()
                if rel and rel != ".":
                    return f"root{idx}:{rel}"
            except ValueError:
                continue
    except Exception:
        pass
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()
    return f"ext:{digest}"


def _report_matches_scope(report: dict, expected_scope: str) -> bool:
    """Verify that a cached report belongs to ``expected_scope``."""
    scope = report.get("_source_scope")
    if isinstance(scope, str) and scope:
        return scope == expected_scope
    source = report.get("_source")
    if isinstance(source, dict) and isinstance(source.get("scope"), str) and source["scope"]:
        return source["scope"] == expected_scope
    source_root = report.get("_source_root")
    if isinstance(source_root, str) and source_root:
        return _root_scope_tag(Path(source_root)) == expected_scope
    return False


def source_revision(root: Path, version: str, *, stop: threading.Event | None = None) -> dict:
    manifest_path = root / "plugin.toml"
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    sources: list[tuple[Any, ...]] = []
    truncated = False
    for index, path in enumerate(iter_capability_sources(root)):
        if stop is not None and stop.is_set():
            raise InterruptedError("Capability analysis stopped")
        if index >= MAX_FILES:
            truncated = True
            break
        rel_posix = path.relative_to(root).as_posix()
        try:
            sources.append((rel_posix, _hash_file_sha256(path)))
        except OSError:
            try:
                source_stat = path.stat()
                sources.append(
                    (rel_posix, source_stat.st_mtime_ns, source_stat.st_size, "unreadable")
                )
            except OSError:
                sources.append((rel_posix, None, None, "unreadable"))
    return {
        "version": version,
        "manifest_sha256": manifest_sha256,
        "size": len(manifest_bytes),
        "python": hashlib.sha256(json.dumps(sources).encode()).hexdigest(),
        "truncated": truncated,
        "skipped": hashlib.sha256(
            json.dumps(skipped_inventory(root, stop), sort_keys=True).encode()
        ).hexdigest(),
    }


def is_fresh(report: dict | None, revision: dict | None) -> bool:
    return bool(
        report
        and revision
        and report.get("_analyzer_version") == ANALYZER_VERSION
        and report.get("_source") == revision
    )


class _Superseded(Exception):
    """The job was superseded or forgotten while it waited for the lock."""


def _report(status: str, **fields) -> dict:
    return {
        "status": status,
        "capabilities": [],
        "evidence": [],
        "warnings": [],
        **fields,
    }


class CapabilityAnalysisService:
    def __init__(self, store=report_store):
        self.store = store
        self._lock = threading.RLock()
        self._publication_lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self._jobs: dict[str, tuple[str, Future[None], Path, str]] = {}
        self._reports: dict[str, dict] = {}
        self._stop = threading.Event()
        self._closing = False

    def start(self) -> None:
        with self._lock:
            if not self._closing:
                self._stop.clear()

    def _worker(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="plugin-capabilities"
            )
        return self._executor

    def _submit(
        self, plugin_id: str, root: Path, version: str, *, force: bool
    ) -> None:
        token = uuid.uuid4().hex
        with self._lock:
            if self._closing or self._stop.is_set():
                return
            previous = self._jobs.get(plugin_id)
            if previous:
                if not force and previous[2:] == (root, version):
                    return
                previous[1].cancel()
            if force:
                self._reports[plugin_id] = _report(
                    "queued",
                    version=version,
                    _source_root=str(root),
                    _source_scope=_root_scope_tag(root),
                )
            # The token, not the future, supersedes this job: a later enqueue
            # replaces the entry and _current() stops this run from publishing.
            future = self._worker().submit(
                self._run, plugin_id, root, version, token, force
            )
            self._jobs[plugin_id] = (token, future, root, version)

    def installed(self, root: Path) -> None:
        with self._lock:
            if self._closing or self._stop.is_set():
                return
            self._worker().submit(self._installed, root)

    def _installed(self, root: Path) -> None:
        try:
            with hold_plugin_operation_file_lock(self._stop):
                with (root / "plugin.toml").open("rb") as source:
                    plugin = tomllib.load(source)["plugin"]
        except Exception as exc:
            if self._stop.is_set():
                return
            logger.warning(
                "Could not analyze installed plugin: error={}",
                type(exc).__name__,
            )
            return
        self.ensure_analyzed(
            str(plugin["id"]), root, str(plugin.get("version", ""))
        )

    def ensure_analyzed(self, plugin_id: str, root: Path, version: str) -> None:
        """Check the source revision in the worker and scan if it changed."""
        self._submit(plugin_id, root, version, force=False)

    def reanalyze(self, plugin_id: str, root: Path, version: str) -> None:
        self._submit(plugin_id, root, version, force=True)

    def _current(self, plugin_id, token):
        return (
            self._jobs.get(plugin_id, (None,))[0] == token and not self._stop.is_set()
        )

    def _read_cached_report(self, plugin_id: str) -> dict | None:
        report = self.store.read(plugin_id)
        if report and report.get("_analyzer_version") == ANALYZER_VERSION:
            return report
        return None

    @contextmanager
    def _source_lock(self, plugin_id, token):
        """Hold the operation file lock for a read of the plugin tree.

        The job is re-checked once the lock is held: an uninstall that ran
        forget() and removed the directory while this job waited must not
        be followed by a read of the removed tree.
        """
        with hold_plugin_operation_file_lock(self._stop):
            with self._lock:
                if not self._current(plugin_id, token):
                    raise _Superseded
            yield

    def _run(self, plugin_id, root, version, token, force):
        with self._lock:
            if not self._current(plugin_id, token):
                return
        revision = None
        try:
            # The revision walks the plugin tree (os.walk/stat). Like the
            # source read below it must share the operation file lock with
            # update/uninstall, which rename plugin directories: on Windows an
            # open directory handle makes that rename fail with WinError 5.
            with self._source_lock(plugin_id, token):
                revision = source_revision(root, version, stop=self._stop)
            saved = None if force else self._read_cached_report(plugin_id)
            if saved is not None and is_fresh(saved, revision):
                with self._lock:
                    if self._current(plugin_id, token):
                        self._reports[plugin_id] = saved
                return

            expected_scope = _root_scope_tag(root)
            with self._lock:
                if not self._current(plugin_id, token):
                    return
                self._reports[plugin_id] = _report(
                    "running",
                    version=version,
                    _source_root=str(root),
                    _source_scope=expected_scope,
                )
            with self._source_lock(plugin_id, token):
                sources = read_capability_sources(root, stop=self._stop)
            report = analyze_capabilities(root, stop=self._stop, sources=sources)
            report.update(
                version=version,
                analyzed_at=datetime.now(timezone.utc).isoformat(),
                _source=revision,
                _source_scope=expected_scope,
            )
            with self._source_lock(plugin_id, token):
                current = source_revision(root, version, stop=self._stop)
            if current != revision:
                with self._lock:
                    if self._current(plugin_id, token):
                        self._reports[plugin_id] = _report(
                            "unavailable",
                            version=version,
                            _source_scope=expected_scope,
                        )
                return
            self._publish(plugin_id, token, report)
        except _Superseded:
            return
        except Exception as exc:
            if self._stop.is_set():
                return
            logger.warning(
                "Plugin capability analysis failed: plugin_id={}, error={}",
                plugin_id,
                type(exc).__name__,
            )
            report = _report(
                "failed",
                _source=revision,
                version=version,
                _source_scope=_root_scope_tag(root),
                warnings=[{"code": "analysis_failed"}],
                analyzed_at=datetime.now(timezone.utc).isoformat(),
            )
            try:
                self._publish(plugin_id, token, report)
            except Exception:
                with self._lock:
                    if self._current(plugin_id, token):
                        self._reports[plugin_id] = report
        finally:
            with self._lock:
                if self._jobs.get(plugin_id, (None,))[0] == token:
                    self._jobs.pop(plugin_id, None)

    def _publish(self, plugin_id, token, report):
        # Serializes report publication with deletion, never with enqueue or
        # the independent authorization store used during startup.
        with self._publication_lock:
            with self._lock:
                if not self._current(plugin_id, token):
                    return
            report.pop("_source_root", None)
            report["_analyzer_version"] = ANALYZER_VERSION
            self.store.save(plugin_id, report)
            with self._lock:
                if self._current(plugin_id, token):
                    self._reports[plugin_id] = report

    def report(
        self, plugin_id: str, root: Path, version: str, *, verify_revision: bool = True
    ) -> dict:
        expected_scope = _root_scope_tag(root)
        with self._lock:
            job = self._jobs.get(plugin_id)
            analysis_scope = {"analysis_id": job[0]} if job and job[2:] == (root, version) else {}
            if not verify_revision and analysis_scope:
                # List consumers follow pending work through the details poller.
                return _report("queued")
            cached = self._reports.get(plugin_id)
            report = copy.deepcopy(cached)
        if report is None:
            report = self._read_cached_report(plugin_id)
        if report and report.get("version") == version:
            status = report.get("status")
            if status in ("queued", "running"):
                if report.get("_source_scope") == expected_scope or (
                    "_source_scope" not in report and report.get("_source_root") == str(root)
                ):
                    return {**report, **analysis_scope}
                return _report("unavailable", **analysis_scope)
            if not verify_revision:
                if not _report_matches_scope(report, expected_scope):
                    return _report("unavailable", **analysis_scope)
                return report
            try:
                # The revision walks the plugin tree, which update/uninstall
                # rename (WinError 5 on Windows while a handle is open), so it
                # only runs with the operation lock. Any plugin operation
                # (start, stop, reload, install, ...) holds that lock, so do
                # not wait: while it is busy, serve the cached report
                # unverified ONLY if its scope matches expected_scope.
                with hold_plugin_operation_file_lock(None, timeout=0):
                    revision = source_revision(root, version)
            except PluginOperationBusy:
                if not _report_matches_scope(report, expected_scope):
                    return _report("unavailable", **analysis_scope)
                return {**report, **analysis_scope}
            except OSError:
                revision = None
            fresh = is_fresh(report, revision)
            if fresh:
                # A queued revision check can coexist with a valid cached report.
                return {**report, **analysis_scope}
            with self._lock:
                if self._reports.get(plugin_id) is cached:
                    self._reports.pop(plugin_id, None)
        return _report("unavailable", **analysis_scope)

    def shutdown(self) -> None:
        with self._lock:
            self._closing = True
            executor, self._executor = self._executor, None
            self._stop.set()
        if executor:
            executor.shutdown(wait=True, cancel_futures=True)
        with self._lock:
            self._jobs.clear()
            self._reports.clear()
            self._closing = False

    async def close(self) -> None:
        await asyncio.to_thread(self.shutdown)

    def forget(self, plugin_id: str) -> None:
        with self._publication_lock:
            with self._lock:
                job = self._jobs.pop(plugin_id, None)
                if job:
                    job[1].cancel()
                self._reports.pop(plugin_id, None)
            self.store.delete(plugin_id)


analysis_service = CapabilityAnalysisService()


def notify_install_committed(result: dict) -> dict:
    """Called explicitly by the owner of a successfully committed install."""
    unpacked = result.get("unpack", result.get("install", result))
    for installed in unpacked.get("installed_plugins", []):
        try:
            analysis_service.installed(Path(installed["target_dir"]))
        except Exception as exc:
            logger.warning(
                "Capability job enqueue failed: error={}", type(exc).__name__
            )
        # Best-effort and off the event loop: the binding write takes the
        # storage lock and fsyncs, which must never stall async install paths
        # or in-flight model streams. A malformed entry must not fail the
        # committed install either.
        try:
            plugin_id = str(installed["target_plugin_id"])
        except (KeyError, TypeError, ValueError):
            logger.warning("Host model auto-bind skipped: install entry lacks target_plugin_id")
            continue
        threading.Thread(
            target=_auto_bind_host_models_safe,
            args=(plugin_id, str(installed.get("target_dir") or "")),
            daemon=True,
            name=f"host-model-autobind-{plugin_id}",
        ).start()
    return result


async def notify_install_committed_async(result: dict) -> dict:
    """:func:`notify_install_committed`, then persist each installed plugin's
    install source into its stored permission grants.

    Awaited by the install owner while it still holds the plugin operation
    lock, so the grants follow the source even if the plugin stays stopped.
    The store work runs in a worker thread and never raises.
    """
    import asyncio

    from plugin.server.application.plugins.permission_service import (
        reconcile_installed_plugins,
    )

    notify_install_committed(result)
    await asyncio.to_thread(reconcile_installed_plugins, result)
    return result


def _auto_bind_host_models_safe(plugin_id: str, target_dir: str) -> None:
    stop = analysis_service._stop
    try:
        # Manifest reads share the operation file lock with uninstall/update,
        # which move plugin directories: on Windows an open plugin.toml handle
        # would make those moves fail. The binding write happens after the
        # lock is released so plugin operations never wait on its fsync.
        with hold_plugin_operation_file_lock(stop):
            plugin_id, requirements = _read_auto_bind_requirements(plugin_id, target_dir)
        _auto_bind_host_models(plugin_id, requirements)
    except Exception as exc:
        if stop.is_set():
            return
        logger.warning(
            "Host model auto-bind failed: plugin_id={}, error={}",
            plugin_id, type(exc).__name__,
        )


def _read_auto_bind_requirements(plugin_id: str, target_dir: str):
    """Resolve the manifest id and read its model declarations (lock held)."""
    # target_plugin_id is the directory name; load_model_requirements
    # demands the manifest's plugin.id. Resolve it the same way the
    # install gate does, falling back to the directory name.
    manifest_path: Path | None = None
    if target_dir:
        from plugin.server.application.install_source.scanner import PluginDirectoryScanner

        candidate = Path(target_dir) / "plugin.toml"
        declared = PluginDirectoryScanner._load_plugin_id(Path(target_dir))
        if declared and declared != plugin_id:
            logger.info(
                "Host model auto-bind uses manifest id: dir_id={}, manifest_id={}",
                plugin_id, declared,
            )
            plugin_id = declared
        elif not declared:
            logger.warning(
                "Host model auto-bind: manifest id unreadable, using directory id: plugin_id={}",
                plugin_id,
            )
        if candidate.is_file():
            manifest_path = candidate
    if manifest_path is None:
        return plugin_id, _load_auto_bind_requirements(plugin_id)
    # The registry may not know this install yet, and the directory
    # name can differ from plugin.id: pin the manifest actually
    # installed. ContextVars do not cross threads, so bind in here.
    from plugin.server.infrastructure.config_access import (
        ConfigAccessSnapshot,
        bind_config_access,
    )

    snapshot = ConfigAccessSnapshot(plugin_id=plugin_id, manifest_path=manifest_path, host=None)
    with bind_config_access(snapshot):
        return plugin_id, _load_auto_bind_requirements(plugin_id)


def _load_auto_bind_requirements(plugin_id: str):
    from plugin.server.application.model_config_service import load_model_requirements

    return load_model_requirements(plugin_id)


def _auto_bind_host_models(plugin_id: str, requirements) -> None:
    from plugin.server.application.model_config_service import ModelConfigService

    ModelConfigService().ensure_host_follow_binding(plugin_id, requirements=requirements)


def schedule_analysis(plugin_id: str, *, force: bool = False) -> None:
    try:
        root, version = plugin_source(plugin_id)
        if force:
            analysis_service.reanalyze(plugin_id, root, version)
        else:
            analysis_service.ensure_analyzed(plugin_id, root, version)
    except Exception as exc:
        logger.warning(
            "Could not schedule capability analysis: plugin_id={}, error={}",
            plugin_id,
            type(exc).__name__,
        )


def schedule_analysis_many(plugin_ids) -> None:
    for plugin_id in plugin_ids:
        schedule_analysis(plugin_id)


def read_report(
    plugin_id: str, root: Path, version: str, *, verify_revision: bool = True
) -> dict:
    try:
        return analysis_service.report(plugin_id, root, version, verify_revision=verify_revision)
    except (OSError, ValueError):
        return _report("failed", warnings=[{"code": "analysis_failed"}])
