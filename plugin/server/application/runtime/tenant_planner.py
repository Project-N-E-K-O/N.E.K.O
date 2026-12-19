"""Static 1B eligibility screening and multi-tenant pool placement planner.

Implements the approved ``1B + market channel + marketplace reputation (#4698)``
admission policy:

- **Hard technical gates (1B)**: ``source_only`` dev projects, manifest
  ``isolation = "dedicated"``, private ``vendor/`` or external ``vendor_key``
  / ``uv.lock``, native extensions (``.pyd`` / ``.so`` / ``.dll`` / ``.dylib``),
  native loaders (``ctypes`` / ``cffi``), managed local services
  (``[plugin.service] enabled = true``), process-global state mutation
  (``sys.path`` / ``sys.modules`` / ``os.environ`` writes, ``os.chdir``,
  ``signal.signal``, etc.), dynamic execution blind spots (``exec`` /
  ``eval`` / ``compile`` / ``__import__``), and asyncio child processes
  (``asyncio.create_subprocess_exec`` / ``create_subprocess_shell`` and the event
  loop's own ``subprocess_exec`` / ``subprocess_shell``: a shared worker runs the
  selector event loop on Windows, where all of them raise ``NotImplementedError``).  Plugins failing any hard gate always run in a
  dedicated subprocess.
- **Trust & reputation gate**: only ``builtin`` plugins and ``market`` plugins
  (whose optional marketplace reputation metadata passes threshold / is not
  restricted) enter shared pools automatically (``builtin_shared`` /
  ``market_shared``).  ``manual`` / ``imported`` / unknown plugins default to
  ``dedicated``, while remaining assignable by an explicit user override if
  they pass every hard technical gate.
"""
from __future__ import annotations

import ast
import os
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from plugin.logging_config import get_logger
from plugin.server.infrastructure.tenant_policy import (
    BUILTIN_SHARED_POOL_ID,
    DEDICATED_MODE,
    MARKET_SHARED_POOL_ID,
    SHARED_MODE,
    MarketReputationRecord,
    TenantPolicySnapshot,
    TenantPolicyStore,
    get_tenant_policy_store,
    is_shared_host_env_enabled,
)
from plugin.utils.source_paths import (
    PYTHON_SOURCE_EXCLUDED_DIR_NAMES,
    is_vendor_sync_path,
    iter_plugin_python_files,
)

logger = get_logger("server.application.runtime.tenant_planner")

_NATIVE_EXTENSION_SUFFIXES = frozenset({".pyd", ".so", ".dll", ".dylib"})
_SKIP_SCAN_DIRS = PYTHON_SOURCE_EXCLUDED_DIR_NAMES
_NATIVE_LOADER_MODULES = frozenset({"ctypes", "_ctypes", "cffi", "_cffi_backend", "cython"})
_DYNAMIC_EXEC_BUILTINS = frozenset({"exec", "eval", "compile", "__import__"})
_ENVIRON_MUTATING_METHODS = frozenset({"setdefault", "update", "pop", "popitem", "clear"})
_SEQ_MUTATING_METHODS = frozenset({"insert", "append", "extend", "remove", "pop", "clear", "sort", "reverse"})
_GLOBAL_MUTATING_CALLS = frozenset(
    {
        "os.putenv",
        "os.unsetenv",
        "os.chdir",
        "os.fchdir",
        "signal.signal",
        "sys.setrecursionlimit",
        "sys.settrace",
        "sys.setprofile",
        "sys.addaudithook",
        "threading.settrace",
        "threading.setprofile",
        "logging.disable",
    }
)
_ASYNCIO_SUBPROCESS_FUNCS = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
_ASYNCIO_SUBPROCESS_TARGETS = frozenset(
    f"{module}.{func}"
    for module in ("asyncio", "asyncio.subprocess")
    for func in _ASYNCIO_SUBPROCESS_FUNCS
)
# The same two on an event loop object. The receiver is a run-time value, so the
# method name alone decides; a false match only costs a process of its own.
_LOOP_SUBPROCESS_METHODS = frozenset({"subprocess_exec", "subprocess_shell"})
_MAX_AST_FILES = 200
_MAX_AST_FILE_BYTES = 1024 * 1024
_MAX_FINDINGS = 40
_MAX_ALIAS_EXPANSIONS_PER_FILE = 50_000

_BLOCKED_OBJECT_TARGETS = frozenset(
    {
        "os.environ",
        "sys.modules",
        "sys.path",
        "sys.stdout",
        "sys.stderr",
        "sys.stdin",
        "sys.meta_path",
    }
)
_BLOCKED_DYNAMIC_CALL_TARGETS = frozenset(
    {
        "builtins.__import__",
        "builtins.exec",
        "builtins.eval",
        "builtins.compile",
        "importlib.import_module",
    }
)


def _compute_relevant_alias_targets() -> frozenset[str]:
    targets: set[str] = set()
    for sym in (
        _GLOBAL_MUTATING_CALLS
        | _BLOCKED_OBJECT_TARGETS
        | _BLOCKED_DYNAMIC_CALL_TARGETS
        | _ASYNCIO_SUBPROCESS_TARGETS
    ):
        parts = sym.split(".")
        for idx in range(1, len(parts) + 1):
            targets.add(".".join(parts[:idx]))
    return frozenset(targets)


# Exact import target prefixes that can match a 1B blocking rule. Keeping only
# these targets bounds per-identifier candidate cardinality to O(1) (<= 37)
# while preserving multi-alias union protection against local shadowing.
_RELEVANT_ALIAS_TARGETS = _compute_relevant_alias_targets()


@dataclass(frozen=True)
class EligibilityDecision:
    """Structured static + trust eligibility verdict for one plugin."""

    plugin_id: str
    plugin_version: str
    install_channel: str
    manifest_isolation: str
    technically_eligible: bool
    auto_shared_eligible: bool
    hard_blocked_reasons: tuple[str, ...]
    trust_blocked_reasons: tuple[str, ...]
    findings: tuple[dict[str, Any], ...]
    default_pool_id: str | None
    market_reputation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["hard_blocked_reasons"] = list(self.hard_blocked_reasons)
        payload["trust_blocked_reasons"] = list(self.trust_blocked_reasons)
        payload["findings"] = list(self.findings)
        return payload


@dataclass(frozen=True)
class PlacementDecision:
    """Effective host placement decision for starting a plugin."""

    plugin_id: str
    isolation_mode: Literal["shared", "dedicated"]
    pool_id: str | None
    reason_code: str
    locked: bool
    eligibility: EligibilityDecision
    active_demotion: dict[str, Any] | None = None
    pool_instance_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "isolation_mode": self.isolation_mode,
            "pool_id": self.pool_id,
            "reason_code": self.reason_code,
            "locked": self.locked,
            "eligibility": self.eligibility.to_dict(),
            "active_demotion": self.active_demotion,
        }


def _load_manifest_dict(config_path: Path) -> dict[str, Any]:
    try:
        with config_path.open("rb") as handle:
            parsed = tomllib.load(handle)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _load_manifest_dict_strict(config_path: Path) -> dict[str, Any]:
    """Read and parse ``config_path`` strictly, retrying once on transient ``OSError``."""
    last_os_err: OSError | None = None
    for attempt in range(2):
        try:
            with config_path.open("rb") as handle:
                parsed = tomllib.load(handle)
            if not isinstance(parsed, dict):
                raise ValueError(f"Manifest at {config_path} is not a TOML table")
            return parsed
        except OSError as exc:
            last_os_err = exc
            if attempt == 0:
                continue
            raise
    if last_os_err is not None:
        raise last_os_err
    raise ValueError(f"Manifest at {config_path} could not be parsed")


def _has_bundled_vendor(plugin_dir: Path) -> bool:
    """Match shared_worker's fail-closed check on any bundled ``vendor/`` directory."""
    return (plugin_dir / "vendor").is_dir()


_walk_native_dir = os.walk


def _find_native_extensions(plugin_dir: Path) -> tuple[list[str], str | None]:
    hits: list[str] = []
    walk_error: str | None = None

    def _on_walk_error(exc: OSError) -> None:
        nonlocal walk_error
        if walk_error is None:
            walk_error = type(exc).__name__

    try:
        for root, dirs, files in _walk_native_dir(plugin_dir, followlinks=False, onerror=_on_walk_error):
            base = Path(root)
            dirs[:] = [
                d
                for d in dirs
                if d not in _SKIP_SCAN_DIRS
                and not is_vendor_sync_path((base / d).relative_to(plugin_dir))
            ]
            for name in files:
                lower = name.lower()
                if any(lower.endswith(ext) for ext in _NATIVE_EXTENSION_SUFFIXES):
                    rel = (base / name).relative_to(plugin_dir).as_posix()
                    hits.append(rel)
                    if len(hits) >= 10:
                        return sorted(hits), walk_error
    except OSError as exc:
        if walk_error is None:
            walk_error = type(exc).__name__
        return sorted(hits), walk_error
    return sorted(hits), walk_error


def _resolve_attr_chains(
    node: ast.AST,
    alias_candidates: Mapping[str, tuple[str, ...]],
) -> tuple[str, ...]:
    """Return conservative blocked-rule target chains for ``node`` under unioned import aliases.

    Keeping a union of all relevant import targets for an identifier across the
    file (plus retaining bare dangerous builtin names) guarantees a local alias
    such as ``from .helper import foo as os`` can never shadow a top-level
    ``import os`` mutation elsewhere in the same module, while pre-filtering to
    ``_RELEVANT_ALIAS_TARGETS`` bounds per-node expansion to O(1).
    """
    parts: list[str] = []
    cur: ast.AST | None = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return ()
    candidates = alias_candidates.get(cur.id)
    if candidates:
        if cur.id in _DYNAMIC_EXEC_BUILTINS and cur.id not in candidates:
            roots = (*candidates, cur.id)
        else:
            roots = candidates
    else:
        roots = (cur.id,)
    if not parts:
        return roots
    tail = ".".join(reversed(parts))
    return tuple(f"{root}.{tail}" for root in roots)


def _extract_literal_module_name(node: ast.Call) -> str | None:
    """Return literal target module name for ``import_module`` / ``__import__`` calls."""
    arg: ast.AST | None = node.args[0] if node.args else None
    if arg is None:
        for kw in node.keywords:
            if kw.arg == "name":
                arg = kw.value
                break
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value.strip()
    return None


def _scan_python_ast_1b(plugin_dir: Path) -> tuple[set[str], list[dict[str, Any]]]:
    """Bounded AST scan for native loaders, global mutations, dynamic exec, and asyncio subprocesses.

    Fail-closed on incomplete scan coverage (exceeding file count or per-file
    size caps, or unreadable/unparseable source files) so unscanned code can
    never quietly obtain shared-host eligibility.
    """
    reasons: set[str] = set()
    findings: list[dict[str, Any]] = []

    def _add(code: str, rel_file: str, lineno: int, symbol: str) -> None:
        reasons.add(code)
        if len(findings) < _MAX_FINDINGS:
            findings.append(
                {
                    "code": code,
                    "file": rel_file,
                    "line": int(lineno),
                    "symbol": symbol,
                }
            )

    scanned = 0
    py_iter = iter(iter_plugin_python_files(plugin_dir))
    while True:
        try:
            py_path = next(py_iter)
        except StopIteration:
            break
        except OSError as exc:
            _add("incomplete_static_scan", ".", 0, type(exc).__name__)
            break
        try:
            rel = py_path.relative_to(plugin_dir)
        except ValueError:
            continue
        if any(part in _SKIP_SCAN_DIRS for part in rel.parts[:-1]):
            continue
        rel_posix = rel.as_posix()
        if scanned >= _MAX_AST_FILES:
            _add("incomplete_static_scan", rel_posix, 0, f"file_limit>{_MAX_AST_FILES}")
            break
        scanned += 1
        try:
            file_size = py_path.stat().st_size
            if file_size > _MAX_AST_FILE_BYTES:
                _add("incomplete_static_scan", rel_posix, 0, f"file_size>{_MAX_AST_FILE_BYTES}")
                continue
            source = py_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=rel_posix)
        except (OSError, SyntaxError, ValueError, RecursionError) as exc:
            _add("incomplete_static_scan", rel_posix, 0, type(exc).__name__)
            continue

        raw_candidates: dict[str, set[str]] = {}
        star_imported: frozenset[str] = frozenset()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    bound = alias.asname or top
                    target = alias.name if alias.asname else top
                    if target in _RELEVANT_ALIAS_TARGETS:
                        raw_candidates.setdefault(bound, set()).add(target)
                    if top in _NATIVE_LOADER_MODULES:
                        _add("native_loader", rel_posix, node.lineno, alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                level = getattr(node, "level", 0) or 0
                if level == 0:
                    top = mod.split(".", 1)[0]
                    if top in _NATIVE_LOADER_MODULES:
                        _add("native_loader", rel_posix, node.lineno, mod)
                for alias in node.names:
                    if alias.name == "*":
                        if level == 0 and mod in {"asyncio", "asyncio.subprocess"}:
                            star_imported = _ASYNCIO_SUBPROCESS_FUNCS
                        continue
                    bound = alias.asname or alias.name
                    if level == 0 and mod:
                        target = f"{mod}.{alias.name}"
                        if target in _RELEVANT_ALIAS_TARGETS:
                            raw_candidates.setdefault(bound, set()).add(target)
                        if target.split(".", 1)[0] in _NATIVE_LOADER_MODULES:
                            _add("native_loader", rel_posix, node.lineno, target)
                        if target in _ASYNCIO_SUBPROCESS_TARGETS:
                            # The import is enough: another file may call it through this one.
                            _add("asyncio_subprocess", rel_posix, node.lineno, target)

        alias_candidates: dict[str, tuple[str, ...]] = {
            bound: tuple(sorted(targets)) for bound, targets in raw_candidates.items()
        }
        expansion_count = 0
        expansion_limit_hit = False

        def _bounded_chains(target_node: ast.AST) -> tuple[str, ...]:
            nonlocal expansion_count, expansion_limit_hit
            chains = _resolve_attr_chains(target_node, alias_candidates)
            expansion_count += len(chains)
            if expansion_count > _MAX_ALIAS_EXPANSIONS_PER_FILE:
                expansion_limit_hit = True
                return ()
            return chains

        for node in ast.walk(tree):
            if expansion_limit_hit:
                break
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = (
                    list(node.targets)
                    if isinstance(node, ast.Assign)
                    else [node.target]
                )
                for target in targets:
                    if isinstance(target, ast.Subscript):
                        for chain in _bounded_chains(target.value):
                            if chain in {"os.environ", "sys.modules", "sys.path"}:
                                _add("global_state_mutation", rel_posix, node.lineno, f"{chain}[]=")
                    elif isinstance(target, ast.Attribute):
                        for chain in _bounded_chains(target):
                            if chain in _BLOCKED_OBJECT_TARGETS:
                                _add("global_state_mutation", rel_posix, node.lineno, f"{chain}=")
            elif isinstance(node, ast.Delete):
                for target in node.targets:
                    if isinstance(target, ast.Subscript):
                        for chain in _bounded_chains(target.value):
                            if chain in {"os.environ", "sys.modules", "sys.path"}:
                                _add("global_state_mutation", rel_posix, node.lineno, f"del {chain}[]")
            elif isinstance(node, ast.Name) and node.id in star_imported:
                _add("asyncio_subprocess", rel_posix, node.lineno, node.id)
            elif isinstance(node, ast.Attribute) and node.attr in _ASYNCIO_SUBPROCESS_FUNCS:
                # Any reference counts, not only a call: the function may be
                # passed to a helper that calls it.
                for chain in _bounded_chains(node):
                    if chain in _ASYNCIO_SUBPROCESS_TARGETS:
                        _add("asyncio_subprocess", rel_posix, node.lineno, chain)
            elif isinstance(node, ast.Attribute) and node.attr in _LOOP_SUBPROCESS_METHODS:
                _add("asyncio_subprocess", rel_posix, node.lineno, f"loop.{node.attr}")
            elif isinstance(node, ast.Call):
                chains = _bounded_chains(node.func)
                if chains:
                    for chain in chains:
                        if chain in {"__import__", "builtins.__import__", "importlib.import_module"}:
                            literal_mod = _extract_literal_module_name(node)
                            if literal_mod is not None:
                                top = literal_mod.split(".", 1)[0]
                                if top in _NATIVE_LOADER_MODULES:
                                    _add("native_loader", rel_posix, node.lineno, f"{chain}({literal_mod!r})")
                                elif chain in {"__import__", "builtins.__import__"}:
                                    _add("dynamic_blind_spot", rel_posix, node.lineno, chain)
                            else:
                                _add("dynamic_blind_spot", rel_posix, node.lineno, chain)
                        elif chain in _DYNAMIC_EXEC_BUILTINS or chain in {
                            "builtins.exec",
                            "builtins.eval",
                            "builtins.compile",
                        }:
                            _add("dynamic_blind_spot", rel_posix, node.lineno, chain)
                        elif chain in _GLOBAL_MUTATING_CALLS:
                            _add("global_state_mutation", rel_posix, node.lineno, chain)
                if not expansion_limit_hit and isinstance(node.func, ast.Attribute):
                    method = node.func.attr
                    for owner in _bounded_chains(node.func.value):
                        if owner in {"os.environ", "sys.modules"} and method in _ENVIRON_MUTATING_METHODS:
                            _add("global_state_mutation", rel_posix, node.lineno, f"{owner}.{method}")
                        elif owner in {"sys.path", "sys.meta_path"} and method in _SEQ_MUTATING_METHODS:
                            _add("global_state_mutation", rel_posix, node.lineno, f"{owner}.{method}")
        if expansion_limit_hit:
            _add(
                "incomplete_static_scan",
                rel_posix,
                0,
                f"alias_expansion_limit>{_MAX_ALIAS_EXPANSIONS_PER_FILE}",
            )

    return reasons, findings


def _resolve_install_provenance(
    plugin_id: str,
    config_path: Path,
) -> tuple[str, str | None]:
    """Return ``(install_channel, package_sha256)`` using InstallSourceManager with safe fallback.

    Matches lock entries strictly by the plugin's resolved directory (the
    ``(root_id, directory_name)`` primary key) rather than bare ``plugin_id``
    so a manual override sharing an ID with a built-in plugin cannot inherit
    the built-in trust channel.
    """
    resolved_dir = config_path.expanduser().resolve(strict=False).parent
    try:
        from plugin.server.application.install_source import get_install_source_manager

        mgr = get_install_source_manager()
        if mgr is not None:
            matched_entry = None
            entry_for_dir = getattr(mgr, "entry_for_directory", None)
            if callable(entry_for_dir):
                matched_entry = entry_for_dir(resolved_dir, include_removed=False, path_resolved=True)
            else:
                snap_fn = getattr(mgr, "snapshot", None)
                if callable(snap_fn):
                    lock = snap_fn()
                    builtin_root_attr = getattr(mgr, "builtin_root", None)
                    user_root_attr = getattr(mgr, "user_root", None)
                    for entry in getattr(lock, "entries", ()):
                        if getattr(entry, "removed", False):
                            continue
                        root_id = str(getattr(entry, "root_id", "") or "")
                        dir_name = str(getattr(entry, "directory_name", "") or "")
                        base_root = builtin_root_attr if root_id == "builtin" else user_root_attr
                        if base_root is not None and dir_name:
                            candidate_dir = (Path(base_root) / dir_name).expanduser().resolve(strict=False)
                            if candidate_dir == resolved_dir:
                                matched_entry = entry
                                break
            if matched_entry is not None:
                sha = ""
                detail = getattr(matched_entry, "source_detail", None)
                if detail is not None:
                    sha = str(getattr(detail, "package_sha256", "") or "")
                return str(matched_entry.channel), (sha or None)
    except Exception as exc:
        logger.warning(
            "Install-source lookup failed for '{}' at {}: {}",
            plugin_id,
            resolved_dir,
            type(exc).__name__,
        )

    try:
        from plugin.core.child_settings import get_builtin_plugin_config_root

        builtin_root = get_builtin_plugin_config_root().resolve(strict=False)
        if resolved_dir == builtin_root or resolved_dir.is_relative_to(builtin_root):
            return "builtin", None
    except Exception as exc:
        logger.debug(
            "Built-in root check failed for '{}' at {}: {}",
            plugin_id,
            resolved_dir,
            type(exc).__name__,
        )
    return "manual", None


def _evaluate_market_reputation(
    reputation: MarketReputationRecord | None,
    *,
    min_score: float,
) -> bool:
    """Return True when marketplace reputation allows auto-shared hosting.

    When ``reputation`` is ``None`` (marketplace reputation service not yet
    configured per Issue #4698), preserves compatibility and returns ``True``.
    """
    if reputation is None:
        return True
    if reputation.shared_host_eligible is False:
        return False
    if reputation.reputation_tier == "restricted":
        return False
    if reputation.reputation_score is not None and reputation.reputation_score < min_score:
        return False
    return True


def evaluate_shared_host_eligibility(
    plugin_id: str,
    config_path: Path,
    *,
    source_only: bool = False,
    conf: Mapping[str, Any] | None = None,
    raw_manifest: Mapping[str, Any] | None = None,
    config_resolution_failed: bool = False,
    install_channel: str | None = None,
    package_sha256: str | None = None,
    vendor_key: str | None = None,
    reputation: MarketReputationRecord | None = None,
    capability_report: Mapping[str, Any] | None = None,
    policy_store: TenantPolicyStore | None = None,
    policy_snapshot: TenantPolicySnapshot | None = None,
) -> EligibilityDecision:
    """Evaluate 1B technical eligibility and trust/reputation admission for ``plugin_id``."""
    cfg_path = Path(config_path).expanduser().resolve(strict=False)
    plugin_dir = cfg_path.parent
    manifest_unreadable = False
    if isinstance(raw_manifest, Mapping):
        raw_manifest_dict: dict[str, Any] = dict(raw_manifest)
    else:
        try:
            raw_manifest_dict = _load_manifest_dict_strict(cfg_path)
        except Exception:
            raw_manifest_dict = {}
            manifest_unreadable = True
    from plugin.config.schema import extract_isolation_preference

    manifest = dict(conf) if isinstance(conf, Mapping) else raw_manifest_dict
    pdata = manifest.get("plugin") if isinstance(manifest.get("plugin"), Mapping) else {}
    plugin_version = str(pdata.get("version") or "").strip()
    raw_effective_iso = extract_isolation_preference(manifest)
    raw_install_iso = extract_isolation_preference(raw_manifest_dict)
    # Runtime config / active profile may tighten auto -> dedicated, but must
    # never weaken an installation manifest's explicit dedicated hard limit.
    if raw_install_iso == "dedicated" or raw_effective_iso == "dedicated":
        manifest_isolation = "dedicated"
    elif raw_effective_iso in {"auto", "shared"}:
        manifest_isolation = raw_effective_iso
    else:
        manifest_isolation = "auto"

    hard_reasons: list[str] = []
    findings: list[dict[str, Any]] = []

    if source_only:
        hard_reasons.append("dev_source_only")
    if manifest_isolation == "dedicated":
        hard_reasons.append("manifest_dedicated")
    if manifest_unreadable:
        hard_reasons.append("manifest_unreadable")
    if config_resolution_failed:
        hard_reasons.append("effective_config_unreadable")

    from plugin.logging_layout import sanitize_log_identifier

    if sanitize_log_identifier(plugin_id) != str(plugin_id):
        hard_reasons.append("lossy_log_identifier")

    svc_sec = pdata.get("service") if isinstance(pdata.get("service"), Mapping) else {}
    if bool(svc_sec.get("enabled", False)):
        hard_reasons.append("managed_service")

    if (
        (isinstance(vendor_key, str) and bool(vendor_key.strip()))
        or _has_bundled_vendor(plugin_dir)
        or (plugin_dir / "uv.lock").is_file()
    ):
        hard_reasons.append("private_vendor")

    native_hits, native_scan_error = _find_native_extensions(plugin_dir)
    if native_hits:
        hard_reasons.append("native_extension")
        for rel in native_hits[:5]:
            findings.append({"code": "native_extension", "file": rel, "line": 0, "symbol": rel})
    if native_scan_error is not None:
        if "incomplete_static_scan" not in hard_reasons:
            hard_reasons.append("incomplete_static_scan")
        if len(findings) < _MAX_FINDINGS:
            findings.append(
                {
                    "code": "incomplete_static_scan",
                    "file": ".",
                    "line": 0,
                    "symbol": native_scan_error,
                }
            )

    ast_reasons, ast_findings = _scan_python_ast_1b(plugin_dir)
    for reason in sorted(ast_reasons):
        if reason not in hard_reasons:
            hard_reasons.append(reason)
    findings.extend(ast_findings)

    if isinstance(capability_report, Mapping):
        blind_spots = capability_report.get("blind_spots")
        if isinstance(blind_spots, list):
            for spot in blind_spots:
                if not isinstance(spot, Mapping):
                    continue
                is_high = bool(spot.get("high_risk")) or str(spot.get("tier") or "").lower() == "high"
                if is_high:
                    if "dynamic_blind_spot" not in hard_reasons:
                        hard_reasons.append("dynamic_blind_spot")
                    if len(findings) < _MAX_FINDINGS:
                        findings.append(
                            {
                                "code": "dynamic_blind_spot",
                                "file": str(spot.get("file") or ""),
                                "line": int(spot.get("line") or 0),
                                "symbol": str(spot.get("type") or spot.get("kind") or "blind_spot"),
                            }
                        )

    resolved_channel = install_channel
    resolved_sha = package_sha256
    if not resolved_channel:
        resolved_channel, discovered_sha = _resolve_install_provenance(plugin_id, cfg_path)
        if not resolved_sha:
            resolved_sha = discovered_sha
    channel = str(resolved_channel or "manual").strip().lower()

    store = policy_store or get_tenant_policy_store()
    if policy_snapshot is not None:
        snap = policy_snapshot
    else:
        policy_snap_fn = getattr(store, "policy_snapshot", None)
        snap = policy_snap_fn() if callable(policy_snap_fn) else store.snapshot()
    resolved_rep = reputation
    if resolved_rep is None and channel == "market":
        if policy_snapshot is not None:
            resolved_rep = store.resolve_market_reputation(
                plugin_id,
                version=plugin_version or None,
                package_sha256=resolved_sha,
                policy_snapshot=policy_snapshot,
            )
        else:
            resolved_rep = store.resolve_market_reputation(
                plugin_id,
                version=plugin_version or None,
                package_sha256=resolved_sha,
            )

    trust_reasons: list[str] = []
    default_pool_id: str | None = None
    if channel == "builtin":
        default_pool_id = BUILTIN_SHARED_POOL_ID
    elif channel == "market":
        if _evaluate_market_reputation(resolved_rep, min_score=snap.min_market_reputation_score):
            default_pool_id = MARKET_SHARED_POOL_ID
        else:
            trust_reasons.append("market_reputation_restricted")
    else:
        trust_reasons.append("untrusted_install_channel")

    technically_eligible = len(hard_reasons) == 0
    auto_shared_eligible = technically_eligible and len(trust_reasons) == 0

    return EligibilityDecision(
        plugin_id=plugin_id,
        plugin_version=plugin_version,
        install_channel=channel,
        manifest_isolation=manifest_isolation,
        technically_eligible=technically_eligible,
        auto_shared_eligible=auto_shared_eligible,
        hard_blocked_reasons=tuple(hard_reasons),
        trust_blocked_reasons=tuple(trust_reasons),
        findings=tuple(findings[:_MAX_FINDINGS]),
        default_pool_id=default_pool_id,
        market_reputation=resolved_rep.to_dict() if resolved_rep is not None else None,
    )


class TenantPlanner:
    """Resolve effective shared-pool vs dedicated placement for plugins."""

    def __init__(self, policy_store: TenantPolicyStore | None = None) -> None:
        self._policy_store = policy_store

    @property
    def policy_store(self) -> TenantPolicyStore:
        return self._policy_store or get_tenant_policy_store()

    def resolve_placement(
        self,
        plugin_id: str,
        config_path: Path,
        *,
        source_only: bool = False,
        conf: Mapping[str, Any] | None = None,
        config_resolution_failed: bool = False,
        install_channel: str | None = None,
        package_sha256: str | None = None,
        vendor_key: str | None = None,
        reputation: MarketReputationRecord | None = None,
        capability_report: Mapping[str, Any] | None = None,
        pool_member_counts: Mapping[str, int] | None = None,
        policy_snapshot: TenantPolicySnapshot | None = None,
    ) -> PlacementDecision:
        store = self.policy_store
        eligibility = evaluate_shared_host_eligibility(
            plugin_id,
            config_path,
            source_only=source_only,
            conf=conf,
            config_resolution_failed=config_resolution_failed,
            install_channel=install_channel,
            package_sha256=package_sha256,
            vendor_key=vendor_key,
            reputation=reputation,
            capability_report=capability_report,
            policy_store=store,
            policy_snapshot=policy_snapshot,
        )
        # Read a single fresh policy snapshot AFTER the filesystem/AST scan so
        # concurrent assignment, switch, pool, or demotion updates committed
        # during the scan are reflected consistently in placement.
        if policy_snapshot is not None:
            snap = policy_snapshot
        else:
            policy_snap_fn = getattr(store, "policy_snapshot", None)
            snap = policy_snap_fn() if callable(policy_snap_fn) else store.snapshot()
        demotion_rec = snap.watchdog_demotions.get(plugin_id)
        active_demotion = None
        if demotion_rec is not None:
            rec_ver = str(getattr(demotion_rec, "plugin_version", "") or "").strip()
            cur_ver = str(eligibility.plugin_version or "").strip()
            if not rec_ver or not cur_ver or rec_ver == cur_ver:
                active_demotion = demotion_rec
        demotion_dict = active_demotion.to_dict() if active_demotion is not None else None

        env_override = is_shared_host_env_enabled()
        if (
            isinstance(store, TenantPolicyStore)
            and type(store).effective_shared_host_enabled is TenantPolicyStore.effective_shared_host_enabled
            and "effective_shared_host_enabled" not in store.__dict__
        ):
            effective_enabled = (
                env_override if env_override is not None else bool(snap.shared_host_enabled)
            )
        else:
            effective_enabled = bool(store.effective_shared_host_enabled())

        if not effective_enabled:
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code="shared_host_disabled",
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )

        # Priority 1: Hard 1B technical barriers cannot be bypassed into a shared pool.
        if not eligibility.technically_eligible:
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code=f"hard_blocked:{eligibility.hard_blocked_reasons[0]}",
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )

        # Priority 2: Explicit user override.
        override = snap.user_overrides.get(plugin_id)
        if override is not None:
            if override.target_mode == DEDICATED_MODE:
                return PlacementDecision(
                    plugin_id=plugin_id,
                    isolation_mode=DEDICATED_MODE,
                    pool_id=None,
                    reason_code="user_override_dedicated",
                    locked=override.lock_assignment,
                    eligibility=eligibility,
                    active_demotion=demotion_dict,
                )
            if override.target_mode == SHARED_MODE and override.pool_id in snap.pools:
                if active_demotion is not None and not override.lock_assignment:
                    return PlacementDecision(
                        plugin_id=plugin_id,
                        isolation_mode=DEDICATED_MODE,
                        pool_id=None,
                        reason_code=f"watchdog_demoted:{active_demotion.reason_code}",
                        locked=False,
                        eligibility=eligibility,
                        active_demotion=demotion_dict,
                    )
                target_pool = snap.pools[override.pool_id]
                current_members = int((pool_member_counts or {}).get(target_pool.pool_id, 0))
                if current_members >= target_pool.max_plugins:
                    return PlacementDecision(
                        plugin_id=plugin_id,
                        isolation_mode=DEDICATED_MODE,
                        pool_id=None,
                        reason_code="pool_capacity_reached",
                        locked=override.lock_assignment,
                        eligibility=eligibility,
                        active_demotion=demotion_dict,
                    )
                return PlacementDecision(
                    plugin_id=plugin_id,
                    isolation_mode=SHARED_MODE,
                    pool_id=target_pool.pool_id,
                    reason_code="user_override_shared",
                    locked=override.lock_assignment,
                    eligibility=eligibility,
                    active_demotion=demotion_dict,
                    pool_instance_id=target_pool.pool_instance_id,
                )

        # Priority 3: Active version-bound watchdog demotion.
        if active_demotion is not None:
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code=f"watchdog_demoted:{active_demotion.reason_code}",
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )

        # Priority 4: Trust & marketplace reputation gate.
        if not eligibility.auto_shared_eligible or eligibility.default_pool_id is None:
            trust_reason = (
                eligibility.trust_blocked_reasons[0]
                if eligibility.trust_blocked_reasons
                else "untrusted_install_channel"
            )
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code=trust_reason,
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )

        # Priority 5: Default shared pool capacity check.
        default_pool = snap.pools.get(eligibility.default_pool_id)
        if default_pool is None:
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code="pool_not_found",
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )
        current_members = int((pool_member_counts or {}).get(default_pool.pool_id, 0))
        if current_members >= default_pool.max_plugins:
            return PlacementDecision(
                plugin_id=plugin_id,
                isolation_mode=DEDICATED_MODE,
                pool_id=None,
                reason_code="pool_capacity_reached",
                locked=False,
                eligibility=eligibility,
                active_demotion=demotion_dict,
            )

        return PlacementDecision(
            plugin_id=plugin_id,
            isolation_mode=SHARED_MODE,
            pool_id=default_pool.pool_id,
            reason_code=f"default_{default_pool.pool_id}",
            locked=False,
            eligibility=eligibility,
            active_demotion=demotion_dict,
            pool_instance_id=default_pool.pool_instance_id,
        )


def resolve_effective_plugin_config_sync(
    plugin_id: str,
    config_path: Path,
) -> dict[str, Any] | None:
    """Resolve merged runtime config (manifest + user runtime overrides + active profile).

    Retries once on transient ``OSError`` while pinning any already-discovered
    ``profiles.toml`` directory so a vanished state-dir registry cannot fall
    back to an install-dir registry on retry; propagates read/parse failures so
    callers fail closed to ``dedicated``.
    """
    from plugin.server.infrastructure.config_profiles import ProfileRegistryVanishedError
    from plugin.server.infrastructure.config_resolver import resolve_plugin_config_from_path

    resolved_path = Path(config_path).expanduser().resolve(strict=False)
    last_os_err: OSError | None = None
    required_profiles_dir: Path | None = None
    for attempt in range(2):
        try:
            extra_kwargs: dict[str, Any] = {}
            if required_profiles_dir is not None:
                extra_kwargs["required_profiles_dir"] = required_profiles_dir
            resolved = resolve_plugin_config_from_path(
                plugin_id,
                config_path=resolved_path,
                include_effective_config=True,
                validate_schema=False,
                strict_profile_read=True,
                **extra_kwargs,
            )
            effective = resolved.get("effective_config")
            return dict(effective) if isinstance(effective, Mapping) else None
        except ProfileRegistryVanishedError as exc:
            last_os_err = exc
            required_profiles_dir = exc.registry_path.parent
            if attempt == 0:
                continue
            raise
        except OSError as exc:
            last_os_err = exc
            reg_path = getattr(exc, "profile_registry_path", None) or getattr(exc, "registry_path", None)
            if reg_path is not None:
                required_profiles_dir = Path(reg_path).parent
            if attempt == 0:
                continue
            raise
    if last_os_err is not None:
        raise last_os_err
    return None


def get_cached_capability_report_sync(
    plugin_id: str,
    config_path: Path,
    *,
    plugin_version: str = "",
    verify_revision: bool = False,
) -> dict[str, Any] | None:
    """Return cached capability analysis report via ``analysis_service.report(...)``."""
    cfg_path = Path(config_path).expanduser().resolve(strict=False)
    version = str(plugin_version or "").strip()
    if not version:
        manifest = _load_manifest_dict(cfg_path)
        plugin_sec = manifest.get("plugin") if isinstance(manifest.get("plugin"), Mapping) else {}
        version = str(plugin_sec.get("version") or "").strip()
    if not version:
        return None
    try:
        from plugin.server.application.plugins.capability_analysis_service import analysis_service

        report = analysis_service.report(
            plugin_id,
            cfg_path.parent,
            version,
            verify_revision=verify_revision,
        )
        return dict(report) if isinstance(report, Mapping) else None
    except Exception:
        return None


_GLOBAL_PLANNER = TenantPlanner()


def get_tenant_planner() -> TenantPlanner:
    return _GLOBAL_PLANNER
