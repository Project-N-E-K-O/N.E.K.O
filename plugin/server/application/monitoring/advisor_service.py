"""Bidirectional runtime advisor engine for users and plugin developers.

Generates strictly structured, localization-free advisories (stable rule codes,
scalar interpolation ``params``, structured ``evidence``, and server-verified
``actions``) so frontend locale bundles own all human-readable UI prose while
``/plugins/_runtime``, ``/plugins/_forge``, and ``neko-plugin check`` share one
authoritative diagnostic rule set.
"""
from __future__ import annotations

import ast
import asyncio
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from plugin.core.state import state
from plugin.core.tenant_policy_types import (
    validate_advisory_id,
)
from plugin.logging_config import get_logger
from plugin.server.application.runtime.tenant_planner import (
    _load_manifest_dict,
    evaluate_shared_host_eligibility,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.operation_wait import PluginOperationBusy
from plugin.server.infrastructure.tenant_policy import (
    UNSET_FIELD,
    TenantPolicyStore,
)
from plugin.utils.source_paths import iter_plugin_python_files

if TYPE_CHECKING:
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService
    from plugin.server.application.runtime.scheduler_service import RuntimeSchedulerService

logger = get_logger("server.application.monitoring.advisor")

AdvisoryAudience = Literal["user", "developer"]
AdvisorySeverity = Literal["info", "warn", "action"]
AdvisoryActionKind = Literal["apply", "copy", "navigate"]

_USER_IDLE_ON_DEMAND_SECONDS = 1800.0
_DEV_IDLE_ON_DEMAND_SECONDS = 600.0
_HIGH_MEMORY_USS_MB = 250.0
_HIGH_MEMORY_RSS_MB = 300.0
_POOL_CROWDED_RATIO = 0.8
_POOL_CROWDED_MIN_PLUGINS = 4
_POOL_CROWDED_LAG_P95_MS = 120.0
_DEV_SYNC_BLOCK_MS = 100.0
_DEFAULT_SAVINGS_SHARED_MB = 45.0
_DEFAULT_SAVINGS_SHARED_ON_DEMAND_MB = 12.0
_DEFAULT_ON_DEMAND_IDLE_FREEZE_SECONDS = 300
_MAX_SCAN_FILES = 120
_MAX_SCAN_BYTES = 512 * 1024

_ON_DEMAND_TOML_SNIPPET = (
    "[plugin_runtime]\n"
    'activation = "on_demand"\n'
    "idle_freeze_seconds = 300"
)

_CAN_FREEZE_PYTHON_SNIPPET = (
    '@lifecycle(id="can_freeze")\n'
    "async def can_freeze(self) -> dict[str, object]:\n"
    "    if self._has_active_work():\n"
    '        return {"allow": False, "reason": "active_work"}\n'
    '    return {"allow": True, "wake_at": self._next_wake_iso()}'
)

_SEVERITY_RANK: dict[str, int] = {
    "warn": 0,
    "action": 1,
    "info": 2,
}

_DEMOTION_TO_USER_CODE: dict[str, str] = {
    "event_loop_blocking_demotion": "USER_PLUGIN_DEMOTED_LAG",
    "crash_suspect": "USER_PLUGIN_DEMOTED_CRASH",
    "unclean_stop_threads": "USER_PLUGIN_DEMOTED_THREADS",
}

_HARD_REASON_TO_DEV_CODE: dict[str, str] = {
    "private_vendor": "DEV_BLOCKED_FROM_SHARED_VENDOR",
    "bundled_vendor": "DEV_BLOCKED_FROM_SHARED_VENDOR",
    "external_vendor_key": "DEV_BLOCKED_FROM_SHARED_VENDOR",
    "uv_lock_present": "DEV_BLOCKED_FROM_SHARED_VENDOR",
    "native_extension": "DEV_BLOCKED_FROM_SHARED_NATIVE",
    "native_loader": "DEV_BLOCKED_FROM_SHARED_NATIVE",
    "native_extension_binary": "DEV_BLOCKED_FROM_SHARED_NATIVE",
    "native_loader_import": "DEV_BLOCKED_FROM_SHARED_NATIVE",
    "global_state_mutation": "DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION",
    "dynamic_blind_spot": "DEV_BLOCKED_FROM_SHARED_DYNAMIC_EXEC",
    "dynamic_exec_blind_spot": "DEV_BLOCKED_FROM_SHARED_DYNAMIC_EXEC",
    "asyncio_subprocess": "DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS",
    "managed_service": "DEV_BLOCKED_FROM_SHARED_SERVICE",
    "managed_local_service": "DEV_BLOCKED_FROM_SHARED_SERVICE",
}

_FINDING_KIND_BY_DEV_CODE: dict[str, frozenset[str]] = {
    "DEV_BLOCKED_FROM_SHARED_VENDOR": frozenset(
        {"private_vendor", "bundled_vendor", "external_vendor_key", "uv_lock_present"}
    ),
    "DEV_BLOCKED_FROM_SHARED_NATIVE": frozenset(
        {"native_extension", "native_loader", "native_extension_binary", "native_loader_import"}
    ),
    "DEV_BLOCKED_FROM_SHARED_GLOBAL_MUTATION": frozenset({"global_state_mutation"}),
    "DEV_BLOCKED_FROM_SHARED_DYNAMIC_EXEC": frozenset(
        {"dynamic_blind_spot", "dynamic_exec_blind_spot"}
    ),
    "DEV_BLOCKED_FROM_SHARED_ASYNC_SUBPROCESS": frozenset({"asyncio_subprocess"}),
    "DEV_BLOCKED_FROM_SHARED_SERVICE": frozenset({"managed_service", "managed_local_service"}),
}


@dataclass(frozen=True)
class AdvisoryAction:
    """Declarative action attached to one runtime advisory."""

    action_id: str
    kind: AdvisoryActionKind
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimeAdvisory:
    """Localization-free structured runtime advisory for user or developer UIs."""

    id: str
    audience: AdvisoryAudience
    code: str
    severity: AdvisorySeverity
    plugin_id: str | None = None
    pool_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    estimated_savings_mb: float | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    actions: tuple[AdvisoryAction, ...] = ()
    dismissible: bool = True
    dismissed: bool = False
    dismissed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["actions"] = [action.to_dict() for action in self.actions]
        return data


def _safe_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return default


def _safe_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return value
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _safe_advisory_segment(raw: str, *, max_len: int = 64) -> str:
    text = str(raw or "").strip()
    cleaned = "".join(
        ch if (ch.isalnum() or ch in "_.-") else "_"
        for ch in text
    )
    if not cleaned:
        return "unknown"
    if len(cleaned) <= max_len:
        return cleaned
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned[: max_len - 9]}_{digest}"


def _make_advisory_id(
    audience: AdvisoryAudience,
    code: str,
    target: str,
    *,
    target_kind: str | None = None,
) -> str:
    prefix = "user" if audience == "user" else "dev"
    segment = _safe_advisory_segment(target)
    if target_kind:
        return f"{prefix}:{code}:{target_kind}:{segment}"
    return f"{prefix}:{code}:{segment}"


@dataclass(frozen=True)
class _StaticPluginHints:
    has_plugin_entry: bool = False
    has_can_freeze_hook: bool = False
    has_background_loop_hint: bool = False
    scan_incomplete: bool = False


def _decorator_id_arg(call: ast.Call) -> str | None:
    for kw in call.keywords:
        if kw.arg == "id" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value.strip()
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value.strip()
    return None


def _decorator_name(node: ast.AST) -> str | None:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _scan_static_plugin_hints_sync(plugin_dir: Path) -> _StaticPluginHints:
    """Scan Python sources under ``plugin_dir`` for entry, ``can_freeze``, and timer/loop hints."""
    try:
        if not plugin_dir.is_dir():
            return _StaticPluginHints()
    except OSError:
        return _StaticPluginHints(scan_incomplete=True)
    has_entry = False
    has_can_freeze = False
    has_bg_loop = False
    scan_incomplete = False
    scanned = 0
    try:
        file_iter = iter(iter_plugin_python_files(plugin_dir))
    except OSError:
        return _StaticPluginHints(scan_incomplete=True)
    while True:
        try:
            py_path = next(file_iter)
        except StopIteration:
            break
        except OSError:
            scan_incomplete = True
            break
        if scanned >= _MAX_SCAN_FILES:
            scan_incomplete = True
            break
        scanned += 1
        try:
            if py_path.stat().st_size > _MAX_SCAN_BYTES:
                scan_incomplete = True
                continue
            source = py_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_path))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            scan_incomplete = True
            continue

        lifecycle_aliases: set[str] = {"lifecycle"}
        entry_aliases: set[str] = {"plugin_entry"}
        timer_aliases: set[str] = {"timer_interval"}
        module_asyncio_aliases: set[str] = set()
        module_task_aliases: set[str] = set()
        module_loop_getters: set[str] = set()
        module_loop_vars: set[str] = set()
        self_loop_attrs: set[str] = set()

        def _is_loop_getter_call(
            expr: ast.AST,
            asyncio_mods: set[str],
            loop_getters: set[str],
            shadowed: set[str],
        ) -> bool:
            if not isinstance(expr, ast.Call):
                return False
            if isinstance(expr.func, ast.Name):
                return expr.func.id in loop_getters and expr.func.id not in shadowed
            if isinstance(expr.func, ast.Attribute) and isinstance(expr.func.value, ast.Name):
                return (
                    expr.func.value.id in asyncio_mods
                    and expr.func.value.id not in shadowed
                    and expr.func.attr in {"get_running_loop", "get_event_loop", "new_event_loop"}
                )
            return False

        def _iter_assigned_names(target: ast.AST) -> list[str]:
            if isinstance(target, ast.Name):
                return [target.id]
            if isinstance(target, (ast.Tuple, ast.List)):
                out: list[str] = []
                for elt in target.elts:
                    out.extend(_iter_assigned_names(elt))
                return out
            if isinstance(target, ast.Starred):
                return _iter_assigned_names(target.value)
            return []

        def _collect_local_scope_bindings(
            body: list[ast.stmt],
            params: set[str],
            parent_asyncio: set[str],
            parent_tasks: set[str],
            parent_getters: set[str],
            parent_loops: set[str],
            parent_shadowed: set[str],
        ) -> tuple[set[str], set[str], set[str], set[str], set[str]]:
            asyncio_mods = set(parent_asyncio)
            task_aliases = set(parent_tasks)
            loop_getters = set(parent_getters)
            loop_vars = set(parent_loops)
            shadowed = set(parent_shadowed) | set(params)
            for p in params:
                task_aliases.discard(p)
                asyncio_mods.discard(p)
                loop_getters.discard(p)
                loop_vars.discard(p)

            def _scan_stmts_for_bindings(stmts: list[ast.stmt]) -> None:
                for stmt in stmts:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        shadowed.add(stmt.name)
                        task_aliases.discard(stmt.name)
                        asyncio_mods.discard(stmt.name)
                        loop_getters.discard(stmt.name)
                        loop_vars.discard(stmt.name)
                        continue
                    if isinstance(stmt, ast.Import):
                        for alias in stmt.names:
                            local = alias.asname or alias.name.split(".", 1)[0]
                            if alias.name == "asyncio":
                                asyncio_mods.add(local)
                                shadowed.discard(local)
                            else:
                                shadowed.add(local)
                                task_aliases.discard(local)
                                loop_vars.discard(local)
                    elif isinstance(stmt, ast.ImportFrom):
                        mod = str(stmt.module or "")
                        for alias in stmt.names:
                            local = alias.asname or alias.name
                            if mod.startswith("plugin.sdk") or mod == "plugin":
                                if alias.name == "lifecycle":
                                    lifecycle_aliases.add(local)
                                elif alias.name == "plugin_entry":
                                    entry_aliases.add(local)
                                elif alias.name == "timer_interval":
                                    timer_aliases.add(local)
                            elif mod == "asyncio":
                                if alias.name in {"create_task", "ensure_future"}:
                                    task_aliases.add(local)
                                    shadowed.discard(local)
                                elif alias.name in {"get_running_loop", "get_event_loop", "new_event_loop"}:
                                    loop_getters.add(local)
                                    shadowed.discard(local)
                            else:
                                shadowed.add(local)
                                task_aliases.discard(local)
                                loop_vars.discard(local)
                    elif isinstance(stmt, ast.Assign):
                        is_loop = _is_loop_getter_call(stmt.value, asyncio_mods, loop_getters, shadowed)
                        for target in stmt.targets:
                            if is_loop and isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                                self_loop_attrs.add(target.attr)
                            for name in _iter_assigned_names(target):
                                if is_loop:
                                    loop_vars.add(name)
                                    shadowed.discard(name)
                                else:
                                    shadowed.add(name)
                                    task_aliases.discard(name)
                                    loop_vars.discard(name)
                    elif isinstance(stmt, ast.AnnAssign):
                        is_loop = stmt.value is not None and _is_loop_getter_call(stmt.value, asyncio_mods, loop_getters, shadowed)
                        if is_loop and isinstance(stmt.target, ast.Attribute) and isinstance(stmt.target.value, ast.Name) and stmt.target.value.id == "self":
                            self_loop_attrs.add(stmt.target.attr)
                        for name in _iter_assigned_names(stmt.target):
                            if is_loop:
                                loop_vars.add(name)
                                shadowed.discard(name)
                            elif stmt.value is not None:
                                shadowed.add(name)
                                task_aliases.discard(name)
                                loop_vars.discard(name)
                    elif isinstance(stmt, (ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
                        for sub in (
                            getattr(stmt, "body", ()),
                            getattr(stmt, "orelse", ()),
                        ):
                            if isinstance(sub, list):
                                _scan_stmts_for_bindings(sub)
                    elif isinstance(stmt, ast.Try):
                        _scan_stmts_for_bindings(stmt.body)
                        _scan_stmts_for_bindings(stmt.orelse)
                        _scan_stmts_for_bindings(stmt.finalbody)
                        for handler in stmt.handlers:
                            _scan_stmts_for_bindings(handler.body)

            _scan_stmts_for_bindings(body)
            return asyncio_mods, task_aliases, loop_getters, loop_vars, shadowed

        # Pass 1: collect module-level imports/bindings and any `self.<attr> = <loop_getter>()` across classes.
        (
            module_asyncio_aliases,
            module_task_aliases,
            module_loop_getters,
            module_loop_vars,
            module_shadowed,
        ) = _collect_local_scope_bindings(
            list(tree.body),
            set(),
            set(),
            set(),
            set(),
            set(),
            set(),
        )
        for cls_node in ast.walk(tree):
            if isinstance(cls_node, ast.ClassDef):
                for item in cls_node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        _collect_local_scope_bindings(
                            list(item.body),
                            {a.arg for a in (*item.args.posonlyargs, *item.args.args, *item.args.kwonlyargs)},
                            module_asyncio_aliases,
                            module_task_aliases,
                            module_loop_getters,
                            module_loop_vars,
                            module_shadowed,
                        )

        def _visit_expr_or_stmt(
            node: ast.AST,
            asyncio_mods: set[str],
            task_aliases: set[str],
            loop_getters: set[str],
            loop_vars: set[str],
            shadowed: set[str],
        ) -> None:
            nonlocal has_entry, has_can_freeze, has_bg_loop
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    dname = _decorator_name(dec)
                    if dname in entry_aliases:
                        has_entry = True
                    elif dname in timer_aliases:
                        has_bg_loop = True
                    elif dname in lifecycle_aliases and isinstance(dec, ast.Call):
                        if _decorator_id_arg(dec) == "can_freeze":
                            has_can_freeze = True
                    _visit_expr_or_stmt(dec, asyncio_mods, task_aliases, loop_getters, loop_vars, shadowed)
                fn_params = {
                    a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                }
                if node.args.vararg:
                    fn_params.add(node.args.vararg.arg)
                if node.args.kwarg:
                    fn_params.add(node.args.kwarg.arg)
                sub_a, sub_t, sub_g, sub_l, sub_s = _collect_local_scope_bindings(
                    list(node.body),
                    fn_params,
                    asyncio_mods,
                    task_aliases,
                    loop_getters,
                    loop_vars,
                    shadowed,
                )
                for stmt in node.body:
                    _visit_expr_or_stmt(stmt, sub_a, sub_t, sub_g, sub_l, sub_s)
                return
            if isinstance(node, ast.ClassDef):
                for dec in node.decorator_list:
                    _visit_expr_or_stmt(dec, asyncio_mods, task_aliases, loop_getters, loop_vars, shadowed)
                for stmt in node.body:
                    _visit_expr_or_stmt(stmt, asyncio_mods, task_aliases, loop_getters, loop_vars, shadowed)
                return
            if isinstance(node, ast.Lambda):
                lam_params = {
                    a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                }
                if node.args.vararg:
                    lam_params.add(node.args.vararg.arg)
                if node.args.kwarg:
                    lam_params.add(node.args.kwarg.arg)
                _visit_expr_or_stmt(
                    node.body,
                    asyncio_mods - lam_params,
                    task_aliases - lam_params,
                    loop_getters - lam_params,
                    loop_vars - lam_params,
                    shadowed | lam_params,
                )
                return
            if isinstance(node, ast.Call):
                cname = _decorator_name(node)
                if cname in {
                    "Thread",
                    "Timer",
                    "start_server",
                    "create_server",
                } or cname in timer_aliases:
                    has_bg_loop = True
                elif isinstance(node.func, ast.Name) and node.func.id in task_aliases and node.func.id not in shadowed:
                    has_bg_loop = True
                elif isinstance(node.func, ast.Attribute):
                    if node.func.attr in {"watch", "subscribe", "on_bus_change"}:
                        has_bg_loop = True
                    elif node.func.attr in {"create_task", "ensure_future"}:
                        recv = node.func.value
                        if (
                            (
                                isinstance(recv, ast.Name)
                                and recv.id not in shadowed
                                and (recv.id in asyncio_mods or recv.id in loop_vars)
                            )
                            or (
                                isinstance(recv, ast.Attribute)
                                and isinstance(recv.value, ast.Name)
                                and recv.value.id == "self"
                                and recv.attr in self_loop_attrs
                            )
                            or _is_loop_getter_call(recv, asyncio_mods, loop_getters, shadowed)
                        ):
                            has_bg_loop = True
            for child in ast.iter_child_nodes(node):
                _visit_expr_or_stmt(child, asyncio_mods, task_aliases, loop_getters, loop_vars, shadowed)

        for top_stmt in tree.body:
            _visit_expr_or_stmt(
                top_stmt,
                module_asyncio_aliases,
                module_task_aliases,
                module_loop_getters,
                module_loop_vars,
                module_shadowed,
            )

    return _StaticPluginHints(
        has_plugin_entry=has_entry,
        has_can_freeze_hook=has_can_freeze,
        has_background_loop_hint=has_bg_loop,
        scan_incomplete=scan_incomplete,
    )


def _build_static_blocker_advisories(
    *,
    plugin_id: str,
    eligibility: Mapping[str, Any],
    dismissed_map: Mapping[str, str] | None = None,
) -> list[RuntimeAdvisory]:
    """Convert 1B hard-blocked eligibility reasons into grouped developer advisories."""
    raw_reasons = eligibility.get("hard_blocked_reasons")
    if not isinstance(raw_reasons, (list, tuple)) or not raw_reasons:
        return []
    raw_findings = eligibility.get("findings")
    findings = [item for item in raw_findings if isinstance(item, Mapping)] if isinstance(raw_findings, list) else []

    grouped_reasons: dict[str, list[str]] = {}
    for reason in raw_reasons:
        reason_str = str(reason or "").strip()
        dev_code = _HARD_REASON_TO_DEV_CODE.get(reason_str)
        if dev_code is None:
            continue
        grouped_reasons.setdefault(dev_code, [])
        if reason_str not in grouped_reasons[dev_code]:
            grouped_reasons[dev_code].append(reason_str)

    advisories: list[RuntimeAdvisory] = []
    for dev_code in sorted(grouped_reasons):
        reasons = grouped_reasons[dev_code]
        kind_filter = _FINDING_KIND_BY_DEV_CODE.get(dev_code, frozenset())
        matched_findings = [
            dict(f)
            for f in findings
            if str(f.get("code") or f.get("kind") or "") in kind_filter
        ][:8]
        first_file = ""
        first_line = 0
        first_detail = ""
        if matched_findings:
            first_file = str(matched_findings[0].get("file") or "")
            first_line = _safe_int(matched_findings[0].get("line"), 0)
            first_detail = str(
                matched_findings[0].get("symbol") or matched_findings[0].get("detail") or ""
            )
        aid = _make_advisory_id("developer", dev_code, plugin_id)
        dismissed_at = (dismissed_map or {}).get(aid)
        advisories.append(
            RuntimeAdvisory(
                id=aid,
                audience="developer",
                code=dev_code,
                severity="info",
                plugin_id=plugin_id,
                params={
                    "plugin_id": plugin_id,
                    "reasons_count": len(reasons),
                    "findings_count": len(matched_findings),
                    "first_file": first_file,
                    "first_line": first_line,
                    "first_detail": first_detail,
                },
                evidence={
                    "reasons": reasons,
                    "findings": matched_findings,
                },
                actions=(),
                dismissible=True,
                dismissed=dismissed_at is not None,
                dismissed_at=dismissed_at,
            )
        )
    return advisories


def analyze_plugin_dir_runtime_advisories(
    plugin_dir: Path,
    *,
    plugin_id: str | None = None,
) -> list[dict[str, Any]]:
    """Run static developer runtime advisories against a local plugin directory.

    Shared by ``neko-plugin check`` and ``/plugins/_forge`` so local authoring
    checks and host runtime diagnostics stay 100% consistent.
    """
    resolved_dir = Path(plugin_dir).expanduser().resolve(strict=False)
    config_path = resolved_dir / "plugin.toml"
    if not config_path.is_file():
        return []
    manifest = _load_manifest_dict(config_path)
    example_path = resolved_dir / "config.example.toml"
    example_cfg = _load_manifest_dict(example_path) if example_path.is_file() else {}
    plugin_tbl = manifest.get("plugin") if isinstance(manifest.get("plugin"), Mapping) else {}
    manifest_runtime_tbl = (
        manifest.get("plugin_runtime")
        if isinstance(manifest.get("plugin_runtime"), Mapping)
        else {}
    )
    example_runtime_tbl = (
        example_cfg.get("plugin_runtime")
        if isinstance(example_cfg.get("plugin_runtime"), Mapping)
        else {}
    )
    # Match runtime config resolution precedence: config.example.toml overrides
    # legacy [plugin_runtime] defaults in plugin.toml when both are present.
    runtime_tbl: dict[str, Any] = {**manifest_runtime_tbl, **example_runtime_tbl}
    resolved_pid = str(plugin_id or plugin_tbl.get("id") or resolved_dir.name).strip()
    if not resolved_pid:
        return []

    eligibility = evaluate_shared_host_eligibility(
        resolved_pid,
        config_path,
        source_only=False,
        conf=manifest,
        raw_manifest=manifest,
    )
    advisories: list[RuntimeAdvisory] = _build_static_blocker_advisories(
        plugin_id=resolved_pid,
        eligibility=eligibility.to_dict(),
    )

    hints = _scan_static_plugin_hints_sync(resolved_dir)
    manifest_activation = str(runtime_tbl.get("activation") or "always").strip().lower()
    manifest_auto_start = runtime_tbl.get("auto_start", True)

    from plugin.server.application.runtime.lazy_activation_service import (
        _is_service_enabled,
        _is_standard_plugin_type,
        detect_standby_blocking_capabilities,
    )

    synthetic_meta: dict[str, Any] = {
        "id": resolved_pid,
        "type": plugin_tbl.get("type") or "plugin",
        "config_path": str(config_path),
        "plugin_ui": plugin_tbl.get("ui") if isinstance(plugin_tbl.get("ui"), Mapping) else {},
        "service": plugin_tbl.get("service") if isinstance(plugin_tbl.get("service"), Mapping) else {},
    }
    standby_blockers = list(detect_standby_blocking_capabilities(resolved_pid, synthetic_meta))

    if (
        manifest_activation != "on_demand"
        and manifest_auto_start is not False
        and _is_standard_plugin_type(synthetic_meta)
        and not _is_service_enabled(synthetic_meta)
        and hints.has_plugin_entry
        and not hints.scan_incomplete
        and not hints.has_background_loop_hint
        and not standby_blockers
    ):
        aid = _make_advisory_id("developer", "DEV_CANDIDATE_ON_DEMAND", resolved_pid)
        advisories.append(
            RuntimeAdvisory(
                id=aid,
                audience="developer",
                code="DEV_CANDIDATE_ON_DEMAND",
                severity="info",
                plugin_id=resolved_pid,
                params={"plugin_id": resolved_pid, "estimated_savings_mb": 60},
                estimated_savings_mb=60.0,
                evidence={
                    "source": "static_analysis",
                    "toml_snippet": _ON_DEMAND_TOML_SNIPPET,
                },
                actions=(
                    AdvisoryAction(
                        action_id="copy_toml_snippet",
                        kind="copy",
                        payload={"text": _ON_DEMAND_TOML_SNIPPET},
                    ),
                ),
            )
        )

    if hints.has_background_loop_hint and not hints.has_can_freeze_hook:
        aid = _make_advisory_id("developer", "DEV_IDLE_WAKEUP_HINT", resolved_pid)
        advisories.append(
            RuntimeAdvisory(
                id=aid,
                audience="developer",
                code="DEV_IDLE_WAKEUP_HINT",
                severity="info",
                plugin_id=resolved_pid,
                params={"plugin_id": resolved_pid},
                evidence={
                    "source": "static_analysis",
                    "python_snippet": _CAN_FREEZE_PYTHON_SNIPPET,
                },
                actions=(
                    AdvisoryAction(
                        action_id="copy_can_freeze_snippet",
                        kind="copy",
                        payload={"text": _CAN_FREEZE_PYTHON_SNIPPET},
                    ),
                ),
            )
        )

    return [adv.to_dict() for adv in advisories]


def _pool_has_capacity(pool: Mapping[str, Any]) -> bool:
    max_plugins = _safe_int(pool.get("max_plugins"), 0)
    plugin_count = _safe_int(pool.get("plugin_count"), 0)
    return max_plugins > 0 and plugin_count < max_plugins


def _pick_target_shared_pool(
    eligibility: Mapping[str, Any],
    pools_by_id: Mapping[str, Mapping[str, Any]],
) -> str | None:
    if not bool(eligibility.get("auto_shared_eligible", False)):
        return None
    default_pool = eligibility.get("default_pool_id")
    if isinstance(default_pool, str) and default_pool in pools_by_id:
        if _pool_has_capacity(pools_by_id[default_pool]):
            return default_pool
    return None


def _entries_preview_has_known_input_schema(plugin_meta: Mapping[str, Any]) -> bool:
    """Return True when every standard ``plugin_entry`` preview declares a concrete ``properties`` schema."""
    preview = plugin_meta.get("entries_preview")
    if not isinstance(preview, list) or not preview:
        return False
    saw_entry = False
    for item in preview:
        if not isinstance(item, Mapping):
            continue
        eid = str(item.get("id") or "").strip()
        if not eid:
            continue
        saw_entry = True
        if eid.startswith("__llm_tool__"):
            continue
        etype = item.get("event_type")
        if isinstance(etype, str) and etype and etype != "plugin_entry":
            continue
        schema = item.get("input_schema")
        if not (isinstance(schema, Mapping) and isinstance(schema.get("properties"), Mapping)):
            return False
    return saw_entry


def _snapshot_plugin_meta_sync(plugin_ids: list[str]) -> dict[str, dict[str, Any]]:
    with state.acquire_plugins_read_lock():
        return {
            pid: dict(state.plugins[pid])
            for pid in plugin_ids
            if isinstance(state.plugins.get(pid), Mapping)
        }


class RuntimeAdvisorService:
    """Evaluate and execute structured runtime optimization advisories."""

    def __init__(
        self,
        *,
        scheduler: RuntimeSchedulerService | None = None,
        policy_store: TenantPolicyStore | None = None,
        lifecycle_service: PluginLifecycleService | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._policy_store = policy_store
        self._lifecycle_service = lifecycle_service

    @property
    def scheduler(self) -> RuntimeSchedulerService:
        if self._scheduler is not None:
            return self._scheduler
        from plugin.server.application.runtime.scheduler_service import (
            runtime_scheduler_service,
        )

        return runtime_scheduler_service

    @property
    def policy_store(self) -> TenantPolicyStore:
        return self._policy_store or self.scheduler.policy_store

    @property
    def lifecycle_service(self) -> PluginLifecycleService:
        if self._lifecycle_service is not None:
            return self._lifecycle_service
        from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

        return PluginLifecycleService()

    def _build_advisories_from_overview_sync(
        self,
        overview: Mapping[str, Any],
        dismissed_map: Mapping[str, str],
        *,
        target_plugin_id: str | None = None,
    ) -> list[RuntimeAdvisory]:
        shared_host_enabled = bool(overview.get("shared_host_enabled", False))
        raw_pools = overview.get("pools")
        pools = [p for p in raw_pools if isinstance(p, Mapping)] if isinstance(raw_pools, list) else []
        pools_by_id = {
            str(p.get("pool_id")): p
            for p in pools
            if isinstance(p.get("pool_id"), str) and p.get("pool_id")
        }

        raw_processes = overview.get("processes")
        processes = (
            [proc for proc in raw_processes if isinstance(proc, Mapping)]
            if isinstance(raw_processes, list)
            else []
        )
        process_by_plugin: dict[str, Mapping[str, Any]] = {}
        for proc in processes:
            pids = proc.get("plugin_ids")
            if isinstance(pids, list):
                for pid_obj in pids:
                    if isinstance(pid_obj, str) and pid_obj:
                        process_by_plugin[pid_obj] = proc

        raw_plugins = overview.get("plugins")
        plugin_rows = (
            [row for row in raw_plugins if isinstance(row, Mapping)]
            if isinstance(raw_plugins, list)
            else []
        )
        raw_demotions = overview.get("watchdog_demotions")
        demotions = raw_demotions if isinstance(raw_demotions, Mapping) else {}

        all_plugin_ids = [
            str(row.get("plugin_id"))
            for row in plugin_rows
            if isinstance(row.get("plugin_id"), str) and row.get("plugin_id")
        ]
        plugin_metas = _snapshot_plugin_meta_sync(all_plugin_ids)

        from plugin.server.application.runtime.lazy_activation_service import (
            PROJECT_SOURCE,
            _get_denied_plugin_ids,
            _is_service_enabled,
            _is_standard_plugin_type,
            detect_standby_blocking_capabilities,
            has_static_entries_preview,
        )
        from plugin.server.infrastructure.autostart_approvals import (
            get_autostart_pending_snapshot_status,
        )

        autostart_pending_ids, autostart_store_readable = (
            get_autostart_pending_snapshot_status()
        )
        denied_ids = _get_denied_plugin_ids(all_plugin_ids)

        advisories: list[RuntimeAdvisory] = []

        def _attach_dismissal(
            aid: str,
            *,
            audience: AdvisoryAudience,
            code: str,
            severity: AdvisorySeverity,
            plugin_id: str | None = None,
            pool_id: str | None = None,
            params: dict[str, Any] | None = None,
            estimated_savings_mb: float | None = None,
            evidence: dict[str, Any] | None = None,
            actions: tuple[AdvisoryAction, ...] = (),
            dismissible: bool = True,
        ) -> None:
            dismissed_at = dismissed_map.get(aid)
            advisories.append(
                RuntimeAdvisory(
                    id=aid,
                    audience=audience,
                    code=code,
                    severity=severity,
                    plugin_id=plugin_id,
                    pool_id=pool_id,
                    params=params or {},
                    estimated_savings_mb=estimated_savings_mb,
                    evidence=evidence or {},
                    actions=actions,
                    dismissible=dismissible,
                    dismissed=dismissed_at is not None,
                    dismissed_at=dismissed_at,
                )
            )

        # ------------------------------------------------------------------
        # Per-plugin user & developer advisories
        # ------------------------------------------------------------------
        for row in plugin_rows:
            pid = str(row.get("plugin_id") or "").strip()
            if not pid:
                continue
            if target_plugin_id is not None and pid != target_plugin_id:
                continue

            display_name = str(row.get("name") or pid)
            running = bool(row.get("running", False))
            running_mode = str(row.get("running_isolation_mode") or "")
            eligibility = row.get("eligibility") if isinstance(row.get("eligibility"), Mapping) else {}
            placement = row.get("placement") if isinstance(row.get("placement"), Mapping) else None
            override = row.get("user_override") if isinstance(row.get("user_override"), Mapping) else None
            watchdog = row.get("watchdog_profile") if isinstance(row.get("watchdog_profile"), Mapping) else {}
            lazy = row.get("lazy_activation") if isinstance(row.get("lazy_activation"), Mapping) else {}
            if placement is not None and "active_demotion" in placement:
                raw_active_demotion = placement.get("active_demotion")
                demotion = raw_active_demotion if isinstance(raw_active_demotion, Mapping) else None
            else:
                raw_demotion = demotions.get(pid) if isinstance(demotions.get(pid), Mapping) else None
                current_version = str(row.get("version") or eligibility.get("plugin_version") or "").strip()
                demoted_version = str(raw_demotion.get("plugin_version") or "").strip() if raw_demotion else ""
                if (
                    raw_demotion is not None
                    and current_version
                    and demoted_version
                    and current_version != demoted_version
                ):
                    demotion = None
                else:
                    demotion = raw_demotion
            proc = process_by_plugin.get(pid)
            pmeta = plugin_metas.get(pid) or {}

            proc_uss = _safe_float(proc.get("memory_uss_mb"), -1.0) if proc else -1.0
            proc_rss = _safe_float(proc.get("memory_mb"), -1.0) if proc else -1.0
            measured_mb = proc_uss if proc_uss > 0 else (proc_rss if proc_rss > 0 else None)

            # 1) User: consolidate eligible dedicated plugin into shared pool
            locked_dedicated = bool(
                override
                and override.get("lock_assignment") is True
                and override.get("target_mode") == "dedicated"
            )
            if (
                shared_host_enabled
                and running
                and running_mode == "dedicated"
                and bool(eligibility.get("technically_eligible", False))
                and bool(eligibility.get("auto_shared_eligible", False))
                and demotion is None
                and not locked_dedicated
            ):
                target_pool = _pick_target_shared_pool(eligibility, pools_by_id)
                if target_pool is not None:
                    est_mb = round(
                        max(20.0, (measured_mb or (_DEFAULT_SAVINGS_SHARED_MB / 0.72)) * 0.72),
                        1,
                    )
                    aid = _make_advisory_id("user", "USER_CONSOLIDATE_TO_SHARED", pid)
                    _attach_dismissal(
                        aid,
                        audience="user",
                        code="USER_CONSOLIDATE_TO_SHARED",
                        severity="action",
                        plugin_id=pid,
                        pool_id=target_pool,
                        params={
                            "plugin_id": pid,
                            "plugin_name": display_name,
                            "pool_id": target_pool,
                            "mb": est_mb,
                        },
                        estimated_savings_mb=est_mb,
                        evidence={
                            "current_mode": running_mode,
                            "target_pool": target_pool,
                            "measured_memory_mb": measured_mb,
                        },
                        actions=(
                            AdvisoryAction(
                                action_id="assign_shared",
                                kind="apply",
                                payload={"plugin_id": pid, "pool_id": target_pool},
                            ),
                        ),
                    )

            # 2) User & Developer: active watchdog demotions
            if demotion is not None:
                reason_code = str(demotion.get("reason_code") or "").strip()
                user_code = _DEMOTION_TO_USER_CODE.get(reason_code, "USER_PLUGIN_DEMOTED_CRASH")
                aid = _make_advisory_id("user", user_code, pid)
                _attach_dismissal(
                    aid,
                    audience="user",
                    code=user_code,
                    severity="warn",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                        "reason_code": reason_code,
                        "plugin_version": str(demotion.get("plugin_version") or ""),
                    },
                    evidence=dict(demotion),
                    actions=(
                        AdvisoryAction(
                            action_id="clear_demotion",
                            kind="apply",
                            payload={"plugin_id": pid},
                        ),
                        AdvisoryAction(
                            action_id="keep_dedicated",
                            kind="apply",
                            payload={"plugin_id": pid},
                        ),
                        AdvisoryAction(
                            action_id="open_logs",
                            kind="navigate",
                            payload={"path": f"/logs/{quote(pid, safe='')}"},
                        ),
                    ),
                )

            # 3) Standby / on_demand capability check (reused for user & developer rules)
            activation_mode = str(lazy.get("activation_mode") or "always")
            idle_seconds = _safe_float(lazy.get("idle_seconds"), -1.0)
            has_watchdog_activity_telemetry = (
                bool(watchdog)
                and isinstance(watchdog.get("active_watchers"), int)
                and not isinstance(watchdog.get("active_watchers"), bool)
                and isinstance(watchdog.get("active_tasks"), int)
                and not isinstance(watchdog.get("active_tasks"), bool)
                and isinstance(watchdog.get("spawned_threads"), int)
                and not isinstance(watchdog.get("spawned_threads"), bool)
            )
            active_watchers = _safe_int(watchdog.get("active_watchers"), 0)
            active_tasks = _safe_int(watchdog.get("active_tasks"), 0)
            spawned_threads = _safe_int(watchdog.get("spawned_threads"), 0)
            pending_reqs = _safe_int(proc.get("pending_requests"), 0) if proc else 0
            has_preview = has_static_entries_preview(pmeta) if pmeta else False
            has_known_preview_schema = (
                _entries_preview_has_known_input_schema(pmeta) if pmeta else False
            )
            config_path_raw = pmeta.get("config_path")
            plugin_dir = Path(str(config_path_raw)).parent if config_path_raw else None
            static_hints = (
                _scan_static_plugin_hints_sync(plugin_dir)
                if plugin_dir is not None and plugin_dir.is_dir()
                else _StaticPluginHints()
            )
            standby_blockers = (
                list(detect_standby_blocking_capabilities(pid, pmeta))
                if pmeta
                else []
            )
            dev_standby_blockers = [
                reason for reason in standby_blockers if reason != "unknown_input_schema"
            ]
            hard_reasons = eligibility.get("hard_blocked_reasons") or ()
            is_source_only = (
                "dev_source_only" in hard_reasons or "source_only_development" in hard_reasons
            )
            standby_base_candidate = (
                activation_mode == "always"
                and not static_hints.scan_incomplete
                and not static_hints.has_background_loop_hint
                and pmeta.get("runtime_enabled") is not False
            )
            is_standard_non_service = (
                (not pmeta or (_is_standard_plugin_type(pmeta) and not _is_service_enabled(pmeta)))
                and "managed_local_service" not in hard_reasons
            )
            user_standby_prereqs = (
                bool(pmeta)
                and pmeta.get("source") != PROJECT_SOURCE
                and _is_standard_plugin_type(pmeta)
                and not _is_service_enabled(pmeta)
                and pmeta.get("runtime_auto_start") is True
                and pmeta.get("runtime_source_missing") is not True
                and pmeta.get("runtime_load_state") != "failed"
                and autostart_store_readable
                and pid not in autostart_pending_ids
                and pid not in denied_ids
                and has_preview
                and has_known_preview_schema
            )

            # 3a) User: enable on-demand idle freeze for long-idle candidate plugins
            if (
                standby_base_candidate
                and not standby_blockers
                and user_standby_prereqs
                and not is_source_only
                and running
                and has_watchdog_activity_telemetry
                and active_watchers == 0
                and active_tasks == 0
                and spawned_threads <= 1
                and pending_reqs == 0
                and idle_seconds >= _USER_IDLE_ON_DEMAND_SECONDS
            ):
                est_mb = (
                    round(max(20.0, measured_mb), 1)
                    if running_mode == "dedicated" and measured_mb is not None
                    else (
                        _DEFAULT_SAVINGS_SHARED_ON_DEMAND_MB
                        if running_mode == "shared"
                        else 55.0
                    )
                )
                aid = _make_advisory_id("user", "USER_ENABLE_ON_DEMAND", pid)
                _attach_dismissal(
                    aid,
                    audience="user",
                    code="USER_ENABLE_ON_DEMAND",
                    severity="action",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                        "idle_minutes": max(1, int(idle_seconds // 60)),
                        "mb": est_mb,
                    },
                    estimated_savings_mb=est_mb,
                    evidence={
                        "idle_seconds": round(idle_seconds, 1),
                        "running_mode": running_mode,
                        "active_watchers": active_watchers,
                        "active_tasks": active_tasks,
                        "spawned_threads": spawned_threads,
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="enable_on_demand",
                            kind="apply",
                            payload={
                                "plugin_id": pid,
                                "idle_freeze_seconds": _DEFAULT_ON_DEMAND_IDLE_FREEZE_SECONDS,
                            },
                        ),
                    ),
                )

            # 3b) Developer: pure request-response plugin candidate for activation = "on_demand"
            if (
                standby_base_candidate
                and is_standard_non_service
                and not dev_standby_blockers
                and (has_preview or static_hints.has_plugin_entry)
                and (
                    is_source_only
                    or (
                        running
                        and has_watchdog_activity_telemetry
                        and active_watchers == 0
                        and active_tasks == 0
                        and spawned_threads <= 1
                        and idle_seconds >= _DEV_IDLE_ON_DEMAND_SECONDS
                    )
                )
            ):
                aid = _make_advisory_id("developer", "DEV_CANDIDATE_ON_DEMAND", pid)
                _attach_dismissal(
                    aid,
                    audience="developer",
                    code="DEV_CANDIDATE_ON_DEMAND",
                    severity="info",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                        "estimated_savings_mb": 60,
                    },
                    estimated_savings_mb=60.0,
                    evidence={
                        "idle_seconds": round(idle_seconds, 1) if idle_seconds >= 0 else None,
                        "active_watchers": active_watchers,
                        "active_tasks": active_tasks,
                        "spawned_threads": spawned_threads,
                        "toml_snippet": _ON_DEMAND_TOML_SNIPPET,
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="copy_toml_snippet",
                            kind="copy",
                            payload={"text": _ON_DEMAND_TOML_SNIPPET},
                        ),
                    ),
                )

            # 4) Developer: 1B static shared-host blockers
            advisories.extend(
                _build_static_blocker_advisories(
                    plugin_id=pid,
                    eligibility=eligibility,
                    dismissed_map=dismissed_map,
                )
            )

            # 5) Developer: synchronous event-loop blocking in async worker
            blocking_count = _safe_int(watchdog.get("blocking_events_count"), 0)
            max_block_ms = round(_safe_float(watchdog.get("max_blocking_ms"), 0.0), 1)
            lag_p95_ms = round(_safe_float(watchdog.get("event_loop_lag_ms_p95"), 0.0), 1)
            demoted_for_lag = bool(
                demotion and demotion.get("reason_code") == "event_loop_blocking_demotion"
            )
            demotion_metrics = (
                demotion.get("metrics_summary")
                if isinstance(demotion, Mapping)
                and isinstance(demotion.get("metrics_summary"), Mapping)
                else {}
            )
            demotion_evidence = (
                demotion.get("evidence")
                if isinstance(demotion, Mapping)
                and isinstance(demotion.get("evidence"), Mapping)
                else {}
            )
            if (
                blocking_count > 0
                or max_block_ms >= _DEV_SYNC_BLOCK_MS
                or demoted_for_lag
            ):
                offending_entry = str(
                    watchdog.get("last_handler")
                    or demotion_metrics.get("last_handler")
                    or demotion_metrics.get("entry_id")
                    or demotion_evidence.get("last_handler")
                    or demotion_evidence.get("entry_id")
                    or ""
                ).strip()
                aid = _make_advisory_id("developer", "DEV_SYNC_BLOCKING_IN_ASYNC", pid)
                _attach_dismissal(
                    aid,
                    audience="developer",
                    code="DEV_SYNC_BLOCKING_IN_ASYNC",
                    severity="warn",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                        "blocking_events": blocking_count,
                        "max_block_ms": max_block_ms,
                        "lag_p95_ms": lag_p95_ms,
                        "offending_entry": offending_entry,
                    },
                    evidence={
                        "watchdog_profile": dict(watchdog),
                        "demotion": dict(demotion) if demotion else None,
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="open_logs",
                            kind="navigate",
                            payload={"path": f"/logs/{quote(pid, safe='')}"},
                        ),
                    ),
                )

            # 6) Developer: leaked threads on unload / stop
            lingering_threads = _safe_int(watchdog.get("lingering_threads_last_unload"), 0)
            demoted_for_threads = bool(
                demotion and demotion.get("reason_code") == "unclean_stop_threads"
            )
            if lingering_threads <= 0 and demoted_for_threads:
                lingering_threads = (
                    _safe_int(demotion_metrics.get("lingering_threads_last_unload"), 0)
                    or _safe_int(demotion_metrics.get("lingering_threads"), 0)
                    or _safe_int(demotion_evidence.get("lingering_thread_count"), 0)
                    or _safe_int(demotion_evidence.get("lingering_threads_last_unload"), 0)
                    or _safe_int(demotion_evidence.get("lingering_threads"), 0)
                )
            if lingering_threads > 0 or demoted_for_threads:
                aid = _make_advisory_id("developer", "DEV_UNCLEAN_SHUTDOWN_THREADS", pid)
                _attach_dismissal(
                    aid,
                    audience="developer",
                    code="DEV_UNCLEAN_SHUTDOWN_THREADS",
                    severity="warn",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                        "unclean_stop_count": 1,
                        "leaked_threads_count": lingering_threads,
                    },
                    evidence={
                        "lingering_threads_last_unload": lingering_threads,
                        "watchdog_profile": dict(watchdog),
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="open_logs",
                            kind="navigate",
                            payload={"path": f"/logs/{quote(pid, safe='')}"},
                        ),
                    ),
                )

            # 7) Developer: idle wakeup / can_freeze hook hint
            idle_freeze_cfg = lazy.get("idle_freeze_seconds")
            has_scheduled_wake = bool(lazy.get("next_wake_at"))
            last_veto = lazy.get("last_freeze_veto")
            if not static_hints.has_can_freeze_hook and (
                (static_hints.has_background_loop_hint and not has_scheduled_wake)
                or (isinstance(last_veto, Mapping) and not has_scheduled_wake)
            ):
                aid = _make_advisory_id("developer", "DEV_IDLE_WAKEUP_HINT", pid)
                _attach_dismissal(
                    aid,
                    audience="developer",
                    code="DEV_IDLE_WAKEUP_HINT",
                    severity="info",
                    plugin_id=pid,
                    params={
                        "plugin_id": pid,
                        "plugin_name": display_name,
                    },
                    evidence={
                        "activation_mode": activation_mode,
                        "idle_freeze_seconds": idle_freeze_cfg,
                        "python_snippet": _CAN_FREEZE_PYTHON_SNIPPET,
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="copy_can_freeze_snippet",
                            kind="copy",
                            payload={"text": _CAN_FREEZE_PYTHON_SNIPPET},
                        ),
                    ),
                )

        # ------------------------------------------------------------------
        # Process-level & pool-level user advisories
        # ------------------------------------------------------------------
        for proc in processes:
            raw_pid = proc.get("pid")
            proc_pids = proc.get("plugin_ids")
            member_ids = (
                [str(x) for x in proc_pids if isinstance(x, str) and x]
                if isinstance(proc_pids, list)
                else []
            )
            pool_id_val = proc.get("pool_id") if isinstance(proc.get("pool_id"), str) else None
            single_pid = member_ids[0] if len(member_ids) == 1 and pool_id_val is None else None
            if target_plugin_id is not None and single_pid != target_plugin_id:
                continue
            uss_val = _safe_float(proc.get("memory_uss_mb"), -1.0)
            rss_val = _safe_float(proc.get("memory_mb"), -1.0)
            high_mem = (uss_val >= _HIGH_MEMORY_USS_MB) or (
                uss_val < 0 and rss_val >= _HIGH_MEMORY_RSS_MB
            )
            if not high_mem:
                continue
            shown_mb = round(uss_val if uss_val > 0 else rss_val, 1)
            if single_pid is not None:
                aid = _make_advisory_id(
                    "user", "USER_HIGH_MEMORY_PROCESS", single_pid, target_kind="plugin"
                )
            elif pool_id_val:
                aid = _make_advisory_id(
                    "user", "USER_HIGH_MEMORY_PROCESS", pool_id_val, target_kind="pool"
                )
            else:
                aid = _make_advisory_id(
                    "user", "USER_HIGH_MEMORY_PROCESS", str(raw_pid), target_kind="pid"
                )
            actions: list[AdvisoryAction] = []
            if single_pid is not None:
                actions.append(
                    AdvisoryAction(
                        action_id="restart_plugin",
                        kind="apply",
                        payload={"plugin_id": single_pid},
                    )
                )
                actions.append(
                    AdvisoryAction(
                        action_id="open_logs",
                        kind="navigate",
                        payload={"path": f"/logs/{quote(single_pid, safe='')}"},
                    )
                )
            else:
                actions.append(
                    AdvisoryAction(
                        action_id="open_logs",
                        kind="navigate",
                        payload={"path": "/logs/_server"},
                    )
                )
            _attach_dismissal(
                aid,
                audience="user",
                code="USER_HIGH_MEMORY_PROCESS",
                severity="warn",
                plugin_id=single_pid,
                pool_id=pool_id_val,
                params={
                    "pid": _safe_int(raw_pid, 0),
                    "memory_mb": shown_mb,
                    "plugin_id": single_pid or "",
                    "pool_id": pool_id_val or "",
                    "plugin_count": len(member_ids),
                },
                evidence=dict(proc),
                actions=tuple(actions),
            )

        if target_plugin_id is None:
            for pool in pools:
                pool_id_str = str(pool.get("pool_id") or "").strip()
                if not pool_id_str or not bool(pool.get("alive", False)):
                    continue
                plugin_count = _safe_int(pool.get("plugin_count"), 0)
                max_plugins = max(1, _safe_int(pool.get("max_plugins"), 16))
                lag_p95 = round(_safe_float(pool.get("event_loop_lag_ms_p95"), 0.0), 1)
                crowded_by_count = (
                    max_plugins >= 2
                    and plugin_count >= max(_POOL_CROWDED_MIN_PLUGINS, int(max_plugins * _POOL_CROWDED_RATIO))
                )
                crowded_by_lag = plugin_count >= 2 and lag_p95 >= _POOL_CROWDED_LAG_P95_MS
                if not (crowded_by_count or crowded_by_lag):
                    continue
                aid = _make_advisory_id("user", "USER_SHARED_POOL_CROWDED", pool_id_str)
                _attach_dismissal(
                    aid,
                    audience="user",
                    code="USER_SHARED_POOL_CROWDED",
                    severity="warn",
                    pool_id=pool_id_str,
                    params={
                        "pool_id": pool_id_str,
                        "plugin_count": plugin_count,
                        "max_plugins": max_plugins,
                        "lag_p95_ms": lag_p95,
                    },
                    evidence={
                        "plugin_ids": list(pool.get("plugin_ids") or []),
                        "plugin_count": plugin_count,
                        "max_plugins": max_plugins,
                        "event_loop_lag_ms_p95": lag_p95,
                    },
                    actions=(
                        AdvisoryAction(
                            action_id="create_pool_hint",
                            kind="navigate",
                            payload={"action": "open_create_pool", "pool_id": pool_id_str},
                        ),
                    ),
                )

        advisories.sort(
            key=lambda adv: (
                1 if adv.dismissed else 0,
                _SEVERITY_RANK.get(adv.severity, 9),
                -(adv.estimated_savings_mb or 0.0),
                adv.id,
            )
        )
        return advisories

    async def get_advisories(
        self,
        *,
        audience: AdvisoryAudience | None = None,
        plugin_id: str | None = None,
        include_dismissed: bool = False,
        refresh_telemetry: bool = False,
    ) -> dict[str, Any]:
        """Compute structured user & developer advisories from live overview + static scans."""
        norm_pid = str(plugin_id).strip() if isinstance(plugin_id, str) and plugin_id.strip() else None
        overview = await self.scheduler.get_overview(refresh_telemetry=refresh_telemetry)
        snap = await self.policy_store.apolicy_snapshot()
        all_advisories = await asyncio.to_thread(
            self._build_advisories_from_overview_sync,
            overview,
            snap.dismissed_advisories,
            target_plugin_id=norm_pid,
        )

        scoped = [
            adv
            for adv in all_advisories
            if audience is None or adv.audience == audience
        ]
        visible = [adv for adv in scoped if include_dismissed or not adv.dismissed]

        user_active = sum(1 for adv in all_advisories if adv.audience == "user" and not adv.dismissed)
        dev_active = sum(1 for adv in all_advisories if adv.audience == "developer" and not adv.dismissed)
        # Deduplicate per-plugin savings (e.g. consolidate-to-shared and on-demand
        # idle-freeze both target the same dedicated process RSS/USS).
        savings_by_plugin: dict[str, float] = {}
        non_plugin_savings = 0.0
        for adv in all_advisories:
            if adv.audience != "user" or adv.dismissed or not adv.estimated_savings_mb:
                continue
            val = float(adv.estimated_savings_mb)
            if adv.plugin_id:
                savings_by_plugin[adv.plugin_id] = max(savings_by_plugin.get(adv.plugin_id, 0.0), val)
            else:
                non_plugin_savings += val
        est_savings = round(sum(savings_by_plugin.values()) + non_plugin_savings, 1)
        return {
            "advisories": [adv.to_dict() for adv in visible],
            "summary": {
                "total": len(scoped),
                "active": sum(1 for adv in scoped if not adv.dismissed),
                "dismissed": sum(1 for adv in scoped if adv.dismissed),
                "user_active": user_active,
                "developer_active": dev_active,
                "estimated_savings_mb": est_savings,
            },
        }

    async def apply_advisory(
        self,
        advisory_id: str,
        *,
        action_id: str | None = None,
    ) -> dict[str, Any]:
        """Server-verify an advisory against live state and execute its declared action."""
        try:
            aid = validate_advisory_id(advisory_id)
        except ValueError as exc:
            raise ServerDomainError(
                code="INVALID_ADVISORY_ID",
                message=str(exc),
                status_code=400,
                details={"advisory_id": advisory_id},
            ) from exc

        payload = await self.get_advisories(include_dismissed=True, refresh_telemetry=False)
        matched = next(
            (item for item in payload["advisories"] if item["id"] == aid),
            None,
        )
        if matched is None:
            raise ServerDomainError(
                code="ADVISORY_NOT_FOUND",
                message=f"Advisory '{aid}' is no longer active or does not exist",
                status_code=404,
                details={"advisory_id": aid},
            )

        actions = matched.get("actions") or []
        apply_actions = [a for a in actions if isinstance(a, Mapping) and a.get("kind") == "apply"]
        if not apply_actions:
            raise ServerDomainError(
                code="ADVISORY_ACTION_NOT_APPLICABLE",
                message=f"Advisory '{aid}' has no server-side apply action",
                status_code=400,
                details={"advisory_id": aid},
            )

        if action_id is not None and action_id.strip():
            selected = next(
                (a for a in apply_actions if a.get("action_id") == action_id.strip()),
                None,
            )
            if selected is None:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message=f"Action '{action_id}' is not valid for advisory '{aid}'",
                    status_code=400,
                    details={"advisory_id": aid, "action_id": action_id},
                )
        else:
            selected = apply_actions[0]

        chosen_action_id = str(selected["action_id"])
        action_payload = selected.get("payload") if isinstance(selected.get("payload"), Mapping) else {}
        pid = str(action_payload.get("plugin_id") or matched.get("plugin_id") or "").strip()

        if chosen_action_id == "assign_shared":
            pool_id = str(action_payload.get("pool_id") or "").strip()
            if not pid or not pool_id:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message="Missing plugin_id or pool_id for assign_shared",
                    status_code=400,
                )
            result = await self.scheduler.set_assignment(
                pid,
                target_mode="shared",
                pool_id=pool_id,
                lock_assignment=UNSET_FIELD,
                activation_mode=UNSET_FIELD,
                idle_freeze_seconds=UNSET_FIELD,
                apply_now=True,
            )
        elif chosen_action_id == "enable_on_demand":
            if not pid:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message="Missing plugin_id for enable_on_demand",
                    status_code=400,
                )
            idle_sec = _safe_int(
                action_payload.get("idle_freeze_seconds"),
                _DEFAULT_ON_DEMAND_IDLE_FREEZE_SECONDS,
            )
            result = await self.scheduler.set_assignment(
                pid,
                target_mode=UNSET_FIELD,
                pool_id=UNSET_FIELD,
                lock_assignment=UNSET_FIELD,
                activation_mode="on_demand",
                idle_freeze_seconds=idle_sec,
                apply_now=True,
            )
        elif chosen_action_id == "clear_demotion":
            if not pid:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message="Missing plugin_id for clear_demotion",
                    status_code=400,
                )
            result = await self.scheduler.clear_demotion(pid, apply_now=True)
        elif chosen_action_id == "keep_dedicated":
            if not pid:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message="Missing plugin_id for keep_dedicated",
                    status_code=400,
                )
            assignment_res = await self.scheduler.set_assignment(
                pid,
                target_mode="dedicated",
                pool_id=None,
                lock_assignment=True,
                activation_mode=UNSET_FIELD,
                idle_freeze_seconds=UNSET_FIELD,
                apply_now=False,
            )
            # Assignment is already persisted; report partial success clearly if
            # the follow-up dismissal write fails (e.g., busy policy lock) so the
            # caller only retries dismissal rather than re-applying assignment.
            try:
                await self.policy_store.adismiss_advisory(aid)
                result = {"assignment": assignment_res, "dismissed": True}
            except (ServerDomainError, PluginOperationBusy, OSError) as exc:
                err_code = (
                    exc.code
                    if isinstance(exc, ServerDomainError)
                    else (
                        "PLUGIN_OPERATION_BUSY"
                        if isinstance(exc, PluginOperationBusy)
                        else type(exc).__name__
                    )
                )
                logger.warning(
                    "keep_dedicated saved assignment for '{}' but dismissing '{}' failed ({})",
                    pid,
                    aid,
                    err_code,
                )
                result = {
                    "assignment": assignment_res,
                    "dismissed": False,
                    "dismiss_error": err_code,
                }
        elif chosen_action_id == "restart_plugin":
            if not pid:
                raise ServerDomainError(
                    code="ADVISORY_ACTION_NOT_APPLICABLE",
                    message="Missing plugin_id for restart_plugin",
                    status_code=400,
                )
            result = await self.lifecycle_service.reload_plugin(pid, only_if_running=True)
        else:
            raise ServerDomainError(
                code="ADVISORY_ACTION_NOT_APPLICABLE",
                message=f"Unsupported advisory action '{chosen_action_id}'",
                status_code=400,
                details={"advisory_id": aid, "action_id": chosen_action_id},
            )

        undismissed: bool | None = None
        undismiss_error: str | None = None
        restart_skipped = bool(
            chosen_action_id == "restart_plugin"
            and isinstance(result, Mapping)
            and result.get("skipped") is True
        )
        if chosen_action_id != "keep_dedicated" and not restart_skipped and matched.get("dismissed"):
            matched_dismissed_at = matched.get("dismissed_at")
            try:
                undismissed = await self.policy_store.aundismiss_advisory(
                    aid,
                    expected_dismissed_at=matched_dismissed_at if isinstance(matched_dismissed_at, str) else None,
                )
            except (ServerDomainError, PluginOperationBusy, OSError) as exc:
                err_code = (
                    exc.code
                    if isinstance(exc, ServerDomainError)
                    else (
                        "PLUGIN_OPERATION_BUSY"
                        if isinstance(exc, PluginOperationBusy)
                        else type(exc).__name__
                    )
                )
                logger.warning(
                    "apply_advisory '{}' ({}) succeeded but undismiss failed ({})",
                    aid,
                    chosen_action_id,
                    err_code,
                )
                undismissed = False
                undismiss_error = err_code

        response: dict[str, Any] = {
            "success": True,
            "advisory_id": aid,
            "action_id": chosen_action_id,
            "result": result,
        }
        if undismissed is not None:
            response["undismissed"] = undismissed
        if undismiss_error is not None:
            response["undismiss_error"] = undismiss_error
        return response

    async def dismiss_advisory(self, advisory_id: str) -> dict[str, Any]:
        """Persist dismissal for an advisory identifier."""
        try:
            aid = validate_advisory_id(advisory_id)
        except ValueError as exc:
            raise ServerDomainError(
                code="INVALID_ADVISORY_ID",
                message=str(exc),
                status_code=400,
                details={"advisory_id": advisory_id},
            ) from exc
        ts = await self.policy_store.adismiss_advisory(aid)
        return {"success": True, "advisory_id": aid, "dismissed": True, "dismissed_at": ts}

    async def undismiss_advisory(self, advisory_id: str) -> dict[str, Any]:
        """Restore a previously dismissed advisory identifier."""
        try:
            aid = validate_advisory_id(advisory_id)
        except ValueError as exc:
            raise ServerDomainError(
                code="INVALID_ADVISORY_ID",
                message=str(exc),
                status_code=400,
                details={"advisory_id": advisory_id},
            ) from exc
        restored = await self.policy_store.aundismiss_advisory(aid)
        return {"success": True, "advisory_id": aid, "dismissed": False, "restored": restored}


runtime_advisor_service = RuntimeAdvisorService()

__all__ = [
    "AdvisoryAction",
    "AdvisoryActionKind",
    "AdvisoryAudience",
    "AdvisorySeverity",
    "RuntimeAdvisorService",
    "RuntimeAdvisory",
    "analyze_plugin_dir_runtime_advisories",
    "runtime_advisor_service",
]
