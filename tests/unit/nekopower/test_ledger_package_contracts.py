# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Structural, facade, late-binding, and single-writer contracts for ``nekopower/host/ledger/``.

Guards the five-domain mixin package split of ``Ledger`` so:
- All original ``nekopower.host.ledger`` top-level symbols keep exact identity.
- Monkeypatches on ``nekopower.host.ledger.<attr>`` reach every domain submodule via
  ``_ledger_facade`` late binding without snapshotting stale imports.
- Mixin methods stay strictly disjoint across the four domains and ``Ledger``.
- Fresh imports of the facade or any submodule avoid circular imports, heavy SDKs,
  and import-time threads.
- Single-writer SQLite execution stays off the asyncio event loop thread.
"""

from __future__ import annotations

import ast
import importlib
import json
import logging
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.source_words import decode_source, spelled_out
from tests.process_isolation import child_process_env

REPO_ROOT = Path(__file__).resolve().parents[3]
HOST_DIR = REPO_ROOT / "nekopower" / "host"
PKG_DIR = HOST_DIR / "ledger"
LEGACY_LEDGER_FILE = HOST_DIR / "ledger.py"
TESTS_DIR = REPO_ROOT / "tests"

FACADE_MODULE_PATH = "nekopower.host.ledger"
FACADE_ALIAS = "_ledger_facade"
OWNER_SUBMODULES = frozenset({"schema"})
PURE_MIXIN_MODULES = frozenset({"commissions", "sessions", "events", "untold"})
EXPECTED_DOMAIN_MODULES = OWNER_SUBMODULES | PURE_MIXIN_MODULES
EXPECTED_PACKAGE_MODULES = frozenset({"__init__"}) | EXPECTED_DOMAIN_MODULES
EXPECTED_MIXIN_BASES = (
    ("schema", "SchemaLifecycleMixin"),
    ("commissions", "CommissionsMixin"),
    ("sessions", "SessionsMixin"),
    ("events", "EventsMixin"),
    ("untold", "UntoldMixin"),
)
# 233: the journal of a session (set_read_cursor, run_of, subscribe_rows, _tell_rows_written, _session_changed,
# _moved_to_session). 236: subscribe_moves, _tell_moved, _run_of.
# 239: the partners of a session (partners_told, partner_ruling), and the accounts sessions work with (note_shown_changed).
# 240: read. 241: last_event_of. 242: one column of a session written out of what is in it (rewrite_session).
# 243: a question that is held let go of (outbox_let_go). 244: what the user said taken back (take_back_said).
# 252: what is to be said to a task agent (to_tell_add, to_tell_answer, to_tell_move, to_tell_waiting, to_tell_settle, _to_tell,
# _settle_to_tell, _fill_to_tell). 254: what of it a page shows as not told (to_tell_unsaid, _unsaid).
# 255: the event that shows an answer, written once it is given (to_tell_noted).
# 256: the event that shows what the user said as a commission ends, written where there is none yet (_shown_by).
# 258: what a commission is taken up again for taken back, and that as it was before (take_back_going_on, _take_back).
# 262: what the user said that is not heard yet, and that it waits no more (unheard, _unheard, waits_no_more, _waits_no_more).
# 263: whether something can be put on record this moment, found out by doing so (takes_writes).
# 264: a commission with which run of it that is and since which row it stands so, read as one (get_as_of).
# 265: what is on record of a page's request, by its number (request_on_record).
# 266: whether a commission was told more since the user took it back (_told_since).
# 269: what the user said to the commissions one goes on with, that it is told what none of them heard, and that it is said
# nowhere else once a session has that (said_along, to_tell_carry, _said_nowhere_else). 271: nor what it was given
# (carried_from), nor what went with one that is over (_carried_no_further). 273: what a session's conversation holds, a copy's
# as well (_conversation_of, _opened), and when what is carried along was said first (_first_said_at: 274).
EXPECTED_TOTAL_LEDGER_METHODS = 274

# Minimum baseline of configurable/hookable facade symbols routed through
# ``_ledger_facade.<attr>`` across all five domain submodules. Any additional
# targets patched under ``tests/`` are merged automatically by the AST harvester.
BASELINE_LATE_BOUND_SYMBOLS = frozenset({
    "AS_OPENED",
    "_ADDED_COLUMNS",
    "_ADDED_SESSION_COLUMNS",
    "_AGENTS_SINCE_VERSION",
    "_BUSY_TIMEOUT_SECONDS",
    "_INBOUND_STATE_SINCE_VERSION",
    "_LEADERS_SINCE_VERSION",
    "_NO_READS_SINCE_VERSION",
    "_PRESETS_SINCE_VERSION",
    "_SCHEMA",
    "_SCHEMA_VERSION",
    "_SESSIONS_SINCE_VERSION",
    "_TO_TELL_SINCE_VERSION",
    "_covers",
    "_hour_used",
    "backfill_inbound_state_conn",
    "body_hash",
    "call_audit",
    "extract_capability_target",
    "growth",
    "is_external_taint_tool",
    "new_commission_id",
    "new_cron_job_id",
    "new_session_id",
    "parse_cursor",
    "question_text",
    "read_before",
    "read_timeline",
    "read_waits",
    "same_directory",
    "session_idle_lifetime",
    "sqlite3",
})

# Stdlib and sibling-host imports originally present on ``nekopower.host.ledger``.
EXPECTED_COMPAT_IMPORTS = frozenset({
    "asyncio",
    "json",
    "logging",
    "math",
    "os",
    "sqlite3",
    "threading",
    "time",
    "uuid",
    "Callable",
    "Iterable",
    "ThreadPoolExecutor",
    "dataclass",
    "field",
    "fields",
    "replace",
    "Path",
    "Any",
    "TypeVar",
    "call_audit",
    "growth",
    "INBOUND_STATE_COLUMNS",
    "INBOUND_STATE_INDEXES",
    "backfill_inbound_state_conn",
    "same_directory",
    "parse_cursor",
    "question_text",
    "read_before",
    "read_timeline",
    "read_waits",
})

_PATCH_CALL_NAMES = frozenset({"setattr", "delattr", "patch"})
_PATCH_MULTIPLE_CONTROL_KWARGS = frozenset(
    {"target", "spec", "create", "spec_set", "autospec", "new_callable"}
)


def _dotted_attr_chain(expr: ast.AST) -> str | None:
    """Return dotted name for ``a.b.c`` attribute chains rooted at an ``ast.Name``."""
    parts: list[str] = []
    cur: ast.AST = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


def _parse_file(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _is_docstring_stmt(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _call_has_absent_opt_out(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "raising" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
            return True
        if kw.arg == "create" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
        if kw.arg is None and isinstance(kw.value, ast.Dict):
            for key, val in zip(kw.value.keys, kw.value.values):
                if not isinstance(key, ast.Constant) or not isinstance(val, ast.Constant):
                    continue
                if key.value == "raising" and val.value is False:
                    return True
                if key.value == "create" and val.value is True:
                    return True
    return False


def _calls_with_params(tree: ast.AST) -> Iterator[tuple[ast.Call, frozenset[str]]]:
    """Yield every call in ``tree`` with parameter names currently shadowing module aliases."""
    Shadows = dict[str, "tuple[int, int] | None"]

    def imported_in(body: list[ast.stmt]) -> dict[str, tuple[int, int]]:
        bound: dict[str, tuple[int, int]] = {}
        stack: list[ast.AST] = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.asname or alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [alias.asname or alias.name for alias in node.names]
            for name in names:
                at = (node.end_lineno or node.lineno, node.end_col_offset or 0)
                bound[name] = min(bound.get(name, at), at)
            stack.extend(ast.iter_child_nodes(node))
        return bound

    def shadowed_at(call: ast.Call, shadows: Shadows) -> frozenset[str]:
        here = (call.lineno, call.col_offset)
        return frozenset(name for name, after in shadows.items() if after is None or here < after)

    def visit(node: ast.AST, params: Shadows) -> Iterator[tuple[ast.Call, frozenset[str]]]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            names = {
                arg.arg
                for arg in (
                    *args.posonlyargs,
                    *args.args,
                    *args.kwonlyargs,
                    *([args.vararg] if args.vararg else []),
                    *([args.kwarg] if args.kwarg else []),
                )
            }
            outside = [
                *getattr(node, "decorator_list", []),
                *args.defaults,
                *(default for default in args.kw_defaults if default is not None),
            ]
            for expr in outside:
                yield from visit(expr, params)
            body = node.body if isinstance(node.body, list) else [node.body]
            imports = imported_in(body)
            inner: Shadows = dict(params)
            for name in names:
                inner[name] = imports.get(name)
            for name, at in imports.items():
                if name in inner and name not in names:
                    earlier = inner[name]
                    inner[name] = at if earlier is None else min(earlier, at)
            for stmt in body:
                yield from visit(stmt, inner)
            return
        if isinstance(node, ast.Call):
            yield node, shadowed_at(node, params)
        for child in ast.iter_child_nodes(node):
            yield from visit(child, params)

    yield from visit(tree, {})


def _facade_has(attr: str) -> bool:
    return hasattr(importlib.import_module(FACADE_MODULE_PATH), attr)


def _harvest_facade_patch_targets(
    tests_root: Path, *, present: Callable[[str], bool] = _facade_has
) -> tuple[dict[str, set[str]], int]:
    """AST-harvest every attribute tests patch on ``nekopower.host.ledger``."""
    targets: dict[str, set[str]] = {}
    scanned = 0
    for path in sorted(tests_root.rglob("*.py")):
        rel_parts = path.relative_to(tests_root).parts
        if "__pycache__" in rel_parts:
            continue
        scanned += 1
        raw = path.read_bytes()
        try:
            text = spelled_out(decode_source(raw))
        except (SyntaxError, ValueError):
            continue
        if "nekopower" not in text or not re.search(r"\bledger\b", text):
            continue  # no way to reach the facade without both names
        try:
            tree = ast.parse(raw, filename=str(path))
        except (SyntaxError, ValueError):
            continue

        ledger_aliases: set[str] = set()
        host_aliases: set[str] = set()
        patch_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == FACADE_MODULE_PATH:
                        ledger_aliases.add(alias.asname or FACADE_MODULE_PATH)
                    elif alias.name == "nekopower.host":
                        host_aliases.add(alias.asname or "nekopower.host")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "nekopower.host":
                    for alias in node.names:
                        if alias.name == "ledger":
                            ledger_aliases.add(alias.asname or "ledger")
                elif node.module == "nekopower":
                    for alias in node.names:
                        if alias.name == "host":
                            host_aliases.add(alias.asname or "host")
                elif node.module in ("unittest.mock", "mock"):
                    for alias in node.names:
                        if alias.name == "patch":
                            patch_aliases.add(alias.asname or "patch")
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                for arg in node.value.args:
                    if isinstance(arg, ast.Constant) and arg.value == FACADE_MODULE_PATH:
                        for target in node.targets:
                            if isinstance(target, ast.Name):
                                ledger_aliases.add(target.id)

        def _is_facade_expr(expr: ast.AST, params: frozenset[str]) -> bool:
            if isinstance(expr, ast.Name) and expr.id in ledger_aliases and expr.id not in params:
                return True
            if isinstance(expr, ast.Attribute) and expr.attr == "ledger":
                if (
                    isinstance(expr.value, ast.Name)
                    and expr.value.id in host_aliases
                    and expr.value.id not in params
                ):
                    return True
                if isinstance(expr.value, ast.Attribute) and ast.unparse(expr.value) == "nekopower.host":
                    return True
            return False

        def _is_patch_receiver(expr: ast.AST) -> bool:
            if isinstance(expr, ast.Name):
                return expr.id == "patch" or expr.id in patch_aliases
            if isinstance(expr, ast.Attribute):
                return expr.attr == "patch"
            return False

        def _is_patch_call(call: ast.Call) -> bool:
            if isinstance(call.func, ast.Attribute):
                if call.func.attr in _PATCH_CALL_NAMES:
                    return True
                if call.func.attr in ("object", "multiple") and _is_patch_receiver(call.func.value):
                    return True
                return False
            if isinstance(call.func, ast.Name):
                return call.func.id in _PATCH_CALL_NAMES or call.func.id in patch_aliases
            return False

        def _is_patch_multiple_call(call: ast.Call) -> bool:
            return (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "multiple"
                and _is_patch_receiver(call.func.value)
            )

        rel = path.relative_to(tests_root).as_posix()
        for node, params in _calls_with_params(tree):
            if not _is_patch_call(node):
                continue
            may_create = _call_has_absent_opt_out(node)

            def _note(attr: str, call: ast.Call = node, opt_out: bool = may_create) -> None:
                if opt_out and not present(attr):
                    return
                targets.setdefault(attr, set()).add(f"{rel}:{call.lineno}")

            # String form: patch("nekopower.host.ledger.<attr>", ...) / setattr("nekopower.host.ledger.<attr>", ...)
            str_candidates: list[ast.AST] = []
            if node.args:
                str_candidates.append(node.args[0])
            for kw in node.keywords:
                if kw.arg == "target":
                    str_candidates.append(kw.value)
            for cand in str_candidates:
                if (
                    isinstance(cand, ast.Constant)
                    and isinstance(cand.value, str)
                    and cand.value.startswith(FACADE_MODULE_PATH + ".")
                ):
                    rest = cand.value[len(FACADE_MODULE_PATH) + 1 :]
                    attr = rest.split(".", 1)[0]
                    if attr:
                        _note(attr)

            # Object form: monkeypatch.setattr(ledger_mod, "<attr>", ...) / patch.object(ledger_mod, "<attr>", ...)
            obj_target: ast.AST | None = node.args[0] if node.args else None
            for kw in node.keywords:
                if kw.arg == "target":
                    obj_target = kw.value
            if _is_patch_multiple_call(node) and obj_target is not None:
                is_str_facade = (
                    isinstance(obj_target, ast.Constant)
                    and isinstance(obj_target.value, str)
                    and obj_target.value == FACADE_MODULE_PATH
                )
                if is_str_facade or _is_facade_expr(obj_target, params):
                    for kw in node.keywords:
                        if kw.arg is None:
                            if isinstance(kw.value, ast.Dict):
                                for key in kw.value.keys:
                                    if (
                                        isinstance(key, ast.Constant)
                                        and isinstance(key.value, str)
                                        and key.value
                                        and key.value not in _PATCH_MULTIPLE_CONTROL_KWARGS
                                    ):
                                        _note(key.value)
                            continue
                        if kw.arg not in _PATCH_MULTIPLE_CONTROL_KWARGS:
                            _note(kw.arg)
            elif obj_target is not None and _is_facade_expr(obj_target, params):
                attr_node: ast.AST | None = node.args[1] if len(node.args) >= 2 else None
                for kw in node.keywords:
                    if kw.arg in ("name", "attribute"):
                        attr_node = kw.value
                if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str) and attr_node.value:
                    _note(attr_node.value)

    return targets, scanned


def _check_patch_routing_in_tree(
    tree: ast.Module,
    *,
    filename: str,
    patched_symbols: set[str] | frozenset[str],
) -> list[str]:
    """Return violations where ``patched_symbols`` bypass ``_ledger_facade`` late binding."""
    violations: list[str] = []
    owner_aliases: set[str] = set()
    facade_aliases: set[str] = set()

    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                local_name = alias.asname or alias.name
                # Any module-level from-import of a patched symbol snapshots its binding.
                if alias.name in patched_symbols:
                    violations.append(
                        f"{filename}:{node.lineno}: module-level from-import of patched symbol "
                        f"{alias.name!r} snapshots it; read via {FACADE_ALIAS}.{alias.name}"
                    )
                if (node.level == 1 and mod == "" and alias.name in OWNER_SUBMODULES) or (
                    mod == FACADE_MODULE_PATH and alias.name in OWNER_SUBMODULES
                ):
                    owner_aliases.add(local_name)
                if mod == "nekopower.host" and alias.name == "ledger":
                    facade_aliases.add(local_name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if any(alias.name == f"{FACADE_MODULE_PATH}.{om}" for om in OWNER_SUBMODULES):
                    owner_aliases.add(alias.asname or alias.name)
                elif alias.name == FACADE_MODULE_PATH:
                    facade_aliases.add(alias.asname or alias.name)

    def _arg_names(args: ast.arguments) -> set[str]:
        return {
            arg.arg
            for arg in (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                *([args.vararg] if args.vararg else []),
                *([args.kwarg] if args.kwarg else []),
            )
        }

    def _collect_fn_bound(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
        bound = _arg_names(fn.args)
        stack: list[ast.AST] = list(fn.body)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(n.name)
                continue
            if isinstance(n, ast.Lambda):
                continue
            if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                # In Python 3, comprehension loop targets are scoped to the comprehension
                # (handled separately in ``_visit_body``); only walrus targets (``:=``)
                # bind in the enclosing function scope (PEP 572).
                comp_stack: list[ast.AST] = list(ast.iter_child_nodes(n))
                while comp_stack:
                    cn = comp_stack.pop()
                    if isinstance(cn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                        continue
                    if isinstance(cn, ast.NamedExpr) and isinstance(cn.target, ast.Name):
                        bound.add(cn.target.id)
                    comp_stack.extend(ast.iter_child_nodes(cn))
                continue
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                bound.add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                bound.add(n.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    bound.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                for a in n.names:
                    bound.add(a.asname or a.name)
            stack.extend(ast.iter_child_nodes(n))
        return bound

    def _is_facade_import_from(node: ast.ImportFrom) -> bool:
        mod = node.module or ""
        return (node.level == 0 and mod == FACADE_MODULE_PATH) or (node.level == 1 and mod == "")

    def _collect_fn_owner_imports(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
        owners: set[str] = set()
        stack: list[ast.AST] = list(fn.body)
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(n, ast.ImportFrom) and _is_facade_import_from(n):
                for a in n.names:
                    if a.name in OWNER_SUBMODULES:
                        owners.add(a.asname or a.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if any(a.name == f"{FACADE_MODULE_PATH}.{om}" for om in OWNER_SUBMODULES):
                        owners.add(a.asname or a.name)
            stack.extend(ast.iter_child_nodes(n))
        return owners

    def _check_def_time_expr(expr: ast.AST | None, context: str) -> None:
        if expr is None:
            return
        for sub in ast.walk(expr):
            if isinstance(sub, ast.Attribute) and sub.attr in patched_symbols:
                chain = _dotted_attr_chain(sub.value)
                if chain in facade_aliases:
                    violations.append(
                        f"{filename}:{sub.lineno}: def-time facade read {chain}.{sub.attr} "
                        f"in {context} freezes the value at import time"
                    )
                    continue
                if chain in owner_aliases:
                    violations.append(
                        f"{filename}:{sub.lineno}: def-time owner read {chain}.{sub.attr} "
                        f"in {context} bypasses the facade"
                    )
                    continue
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and sub.id in patched_symbols:
                violations.append(
                    f"{filename}:{sub.lineno}: bare read of patched symbol {sub.id!r} in {context}"
                )

    def _visit_body(node: ast.AST, scopes: list[set[str]], local_owner_aliases: dict[str, int]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                _check_def_time_expr(dec, f"decorator of {node.name}")
            for default in node.args.defaults:
                _check_def_time_expr(default, f"default arg of {node.name}")
            for kw_default in node.args.kw_defaults:
                _check_def_time_expr(kw_default, f"kw-default arg of {node.name}")
            # Annotations are stringified via ``from __future__ import annotations`` and are not evaluated.
            inner = _collect_fn_bound(node)
            fn_owner_aliases = dict(local_owner_aliases)
            fn_depth = len(scopes) + 1
            for owner_alias in _collect_fn_owner_imports(node):
                fn_owner_aliases[owner_alias] = fn_depth
            for stmt in node.body:
                _visit_body(stmt, [*scopes, inner], fn_owner_aliases)
            return

        if isinstance(node, ast.Lambda):
            for default in node.args.defaults:
                if scopes:
                    _visit_body(default, scopes, local_owner_aliases)
                else:
                    _check_def_time_expr(default, "default arg of lambda")
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    if scopes:
                        _visit_body(kw_default, scopes, local_owner_aliases)
                    else:
                        _check_def_time_expr(kw_default, "kw-default arg of lambda")
            _visit_body(node.body, [*scopes, _arg_names(node.args)], local_owner_aliases)
            return

        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                _check_def_time_expr(base, f"base of {node.name}")
            for kw in node.keywords:
                _check_def_time_expr(kw.value, f"keyword of {node.name}")
            for dec in node.decorator_list:
                _check_def_time_expr(dec, f"decorator of {node.name}")
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _visit_body(member, scopes, local_owner_aliases)
                elif isinstance(member, ast.Assign):
                    _check_def_time_expr(member.value, f"class attribute in {node.name}")
                elif isinstance(member, ast.AnnAssign):
                    _check_def_time_expr(member.value, f"class attribute in {node.name}")
            return

        if isinstance(node, ast.AnnAssign):
            # Skip ``node.annotation`` (unevaluated under postponed annotations); inspect target/value only.
            if scopes:
                _visit_body(node.target, scopes, local_owner_aliases)
                if node.value is not None:
                    _visit_body(node.value, scopes, local_owner_aliases)
            else:
                _check_def_time_expr(node.value, "module-level annotated assignment")
            return

        if not scopes and isinstance(node, ast.Assign):
            _check_def_time_expr(node.value, "module-level assignment")
            return

        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            comp_scopes = list(scopes)
            for gen in node.generators:
                _visit_body(gen.iter, comp_scopes, local_owner_aliases)
                bound = {
                    sub.id
                    for sub in ast.walk(gen.target)
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store)
                }
                comp_scopes = [*comp_scopes, bound]
                for cond in gen.ifs:
                    _visit_body(cond, comp_scopes, local_owner_aliases)
            if isinstance(node, ast.DictComp):
                _visit_body(node.key, comp_scopes, local_owner_aliases)
                _visit_body(node.value, comp_scopes, local_owner_aliases)
            else:
                _visit_body(node.elt, comp_scopes, local_owner_aliases)
            return

        if scopes and isinstance(node, ast.ImportFrom):
            if _is_facade_import_from(node):
                for alias in node.names:
                    if alias.name in OWNER_SUBMODULES:
                        local_owner_aliases[alias.asname or alias.name] = len(scopes)
            else:
                for alias in node.names:
                    if alias.name in patched_symbols:
                        violations.append(
                            f"{filename}:{node.lineno}: in-function from-import of patched symbol "
                            f"{alias.name!r} bypasses the facade; read via {FACADE_ALIAS}.{alias.name}"
                        )
            return

        if scopes and isinstance(node, ast.Import):
            for alias in node.names:
                if any(alias.name == f"{FACADE_MODULE_PATH}.{om}" for om in OWNER_SUBMODULES):
                    local_owner_aliases[alias.asname or alias.name] = len(scopes)
                elif alias.name in patched_symbols:
                    violations.append(
                        f"{filename}:{node.lineno}: in-function import of patched module "
                        f"{alias.name!r} bypasses the facade; read via {FACADE_ALIAS}.{alias.name}"
                    )
            return

        if isinstance(node, ast.Attribute) and node.attr in patched_symbols:
            chain = _dotted_attr_chain(node.value)
            if chain in local_owner_aliases:
                owner_depth = local_owner_aliases[chain]
                root_name = chain.split(".", 1)[0]
                if not any(root_name in s for s in scopes[owner_depth:]):
                    violations.append(
                        f"{filename}:{node.lineno}: read of patched symbol {node.attr!r} through owner module "
                        f"{chain!r} bypasses the facade"
                    )
                    return

        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in patched_symbols:
            if not any(node.id in s for s in scopes):
                violations.append(
                    f"{filename}:{node.lineno}: bare global read of patched symbol {node.id!r}; "
                    f"read via {FACADE_ALIAS}.{node.id}"
                )
            return

        for child in ast.iter_child_nodes(node):
            _visit_body(child, scopes, local_owner_aliases)

    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        _visit_body(stmt, [], {alias: 0 for alias in owner_aliases})

    return violations


# ---------------------------------------------------------------------------
# 1. Package layout, mixin disjointness, and facade structure
# ---------------------------------------------------------------------------


def test_package_layout_mixins_disjoint_and_facade_shape() -> None:
    """Enforce five-domain mixin split shape, disjoint methods, and slim facade assembly."""
    assert not LEGACY_LEDGER_FILE.exists(), "Legacy nekopower/host/ledger.py must be removed"
    assert PKG_DIR.is_dir(), "nekopower/host/ledger/ package directory must exist"

    py_files = {p.stem: p for p in PKG_DIR.glob("*.py")}
    assert set(py_files) == EXPECTED_PACKAGE_MODULES, (
        f"Unexpected package modules: {set(py_files) ^ EXPECTED_PACKAGE_MODULES}"
    )

    # 1. Validate pure mixin modules (commissions, sessions, events, untold) and SchemaLifecycleMixin in schema.
    mixin_classes: dict[str, str] = {}
    method_owner: dict[str, str] = {}

    for stem, expected_cls_name in EXPECTED_MIXIN_BASES:
        tree = _parse_file(py_files[stem])
        mixin_defs: list[ast.ClassDef] = []
        for stmt in tree.body:
            if _is_docstring_stmt(stmt) or isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.ClassDef) and stmt.name.endswith("Mixin"):
                mixin_defs.append(stmt)
                continue
            if stem in PURE_MIXIN_MODULES:
                pytest.fail(
                    f"{stem}.py has disallowed top-level statement {type(stmt).__name__} at line {stmt.lineno}"
                )
        assert len(mixin_defs) == 1, f"{stem}.py must define exactly one *Mixin class"
        cls = mixin_defs[0]
        assert cls.name == expected_cls_name, f"{stem}.py expected {expected_cls_name}, found {cls.name}"
        assert cls.bases == [], f"{stem}.py mixin {cls.name} must have empty bases"
        mixin_classes[stem] = cls.name

        for member in cls.body:
            if _is_docstring_stmt(member):
                continue
            assert isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)), (
                f"{stem}.py mixin {cls.name} body must contain methods only "
                f"(found {type(member).__name__} at L{member.lineno})"
            )
            assert member.name != "__init__", f"{stem}.py mixin {cls.name} must not define __init__"
            assert member.name not in method_owner, (
                f"Method {member.name!r} clashes between {method_owner[member.name]} and {stem}"
            )
            method_owner[member.name] = stem

    # 2. Validate ``__init__.py`` facade assembly.
    init_tree = _parse_file(py_files["__init__"])
    non_doc_stmts = [s for s in init_tree.body if not _is_docstring_stmt(s)]
    init_classes = [s for s in non_doc_stmts if isinstance(s, ast.ClassDef)]
    assert len(init_classes) == 1 and init_classes[0].name == "Ledger"
    assert non_doc_stmts[-1] is init_classes[0], "Ledger must be the final top-level statement in __init__.py"

    relative_mixin_imports: dict[str, tuple[str, int]] = {}
    schema_reexport_lineno: int | None = None
    for stmt in non_doc_stmts[:-1]:
        assert isinstance(stmt, (ast.Import, ast.ImportFrom)), (
            f"__init__.py must contain only imports before Ledger (found {type(stmt).__name__} at L{stmt.lineno})"
        )
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 1:
            if stmt.module == "schema" and any(a.name == "Commission" for a in stmt.names):
                schema_reexport_lineno = stmt.lineno
            if stmt.module in EXPECTED_DOMAIN_MODULES:
                for alias in stmt.names:
                    local = alias.asname or alias.name
                    if local.endswith("Mixin"):
                        relative_mixin_imports[local] = (stmt.module, stmt.lineno)

    assert schema_reexport_lineno is not None, "__init__.py must re-export schema definitions"

    ledger_cls = init_classes[0]
    base_names: list[str] = []
    for base in ledger_cls.bases:
        assert isinstance(base, ast.Name), f"Ledger base must be plain Name, got {ast.dump(base)}"
        base_names.append(base.id)
    assert base_names == [cls_name for _, cls_name in EXPECTED_MIXIN_BASES]

    for stem, cls_name in EXPECTED_MIXIN_BASES:
        imp = relative_mixin_imports.get(cls_name)
        assert imp is not None and imp[0] == stem, (
            f"Ledger base {cls_name} must be imported via `from .{stem} import {cls_name}`"
        )
        assert imp[1] > schema_reexport_lineno, (
            f"Mixin import `from .{stem} import {cls_name}` must appear after schema re-exports"
        )

    ledger_own_methods: set[str] = set()
    ledger_own_attrs: set[str] = set()
    for member in ledger_cls.body:
        if _is_docstring_stmt(member):
            continue
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert member.name not in method_owner, (
                f"Method {member.name!r} clashes between {method_owner[member.name]} and Ledger"
            )
            method_owner[member.name] = "__init__"
            ledger_own_methods.add(member.name)
        elif isinstance(member, ast.Assign):
            for target in member.targets:
                assert isinstance(target, ast.Name)
                ledger_own_attrs.add(target.id)
        elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
            ledger_own_attrs.add(member.target.id)
        else:
            pytest.fail(f"Unexpected member {type(member).__name__} in Ledger body at L{member.lineno}")

    assert ledger_own_methods == {"__init__"}
    assert ledger_own_attrs == {"_SESSIONS_OF_AGENT", "_EXECUTION_EVENT_TYPES"}
    assert len(method_owner) == EXPECTED_TOTAL_LEDGER_METHODS


# ---------------------------------------------------------------------------
# 2. Facade runtime identities and shared logger
# ---------------------------------------------------------------------------


def test_facade_runtime_identities_and_shared_logger() -> None:
    """Every re-exported symbol keeps exact identity and all submodules share the package logger."""
    facade = importlib.import_module(FACADE_MODULE_PATH)
    schema_mod = importlib.import_module(f"{FACADE_MODULE_PATH}.schema")
    commissions_mod = importlib.import_module(f"{FACADE_MODULE_PATH}.commissions")

    assert facade.__file__ is not None
    assert Path(facade.__file__).resolve().parent == PKG_DIR.resolve()
    assert facade.Ledger.__module__ == FACADE_MODULE_PATH

    # Every top-level definition in schema.py (except SchemaLifecycleMixin) must be re-exported by identity.
    schema_tree = _parse_file(PKG_DIR / "schema.py")
    defined_in_schema: set[str] = set()
    for stmt in schema_tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name != "SchemaLifecycleMixin":
                defined_in_schema.add(stmt.name)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    defined_in_schema.add(target.id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            defined_in_schema.add(stmt.target.id)

    assert len(defined_in_schema) >= 120, f"Unexpectedly small schema symbol set: {len(defined_in_schema)}"
    for name in sorted(defined_in_schema):
        assert hasattr(facade, name), f"Schema symbol {name!r} missing on {FACADE_MODULE_PATH}"
        assert getattr(facade, name) is getattr(schema_mod, name), (
            f"Facade symbol {name!r} lost identity with schema.{name}"
        )

    for name in sorted(EXPECTED_COMPAT_IMPORTS):
        assert hasattr(facade, name), f"Compatibility import {name!r} missing on {FACADE_MODULE_PATH}"

    # Shared package logger and facade binding across every domain submodule.
    assert facade.logger is schema_mod.logger
    assert facade.logger.name == FACADE_MODULE_PATH
    assert commissions_mod.logger is facade.logger

    for stem in sorted(EXPECTED_DOMAIN_MODULES):
        sub = importlib.import_module(f"{FACADE_MODULE_PATH}.{stem}")
        assert getattr(sub, FACADE_ALIAS, None) is facade, (
            f"{stem}.{FACADE_ALIAS} must bind the {FACADE_MODULE_PATH} facade module"
        )
        if hasattr(sub, "logger"):
            assert sub.logger is facade.logger, f"{stem}.logger must be the shared package logger"


# ---------------------------------------------------------------------------
# 3. AST late-binding contract & self-tests
# ---------------------------------------------------------------------------


def test_patch_routing_contract_across_ledger_package() -> None:
    """Every patched or baseline late-bound symbol on ``nekopower.host.ledger`` must route via ``_ledger_facade``."""
    patched_map, scanned = _harvest_facade_patch_targets(TESTS_DIR)
    assert scanned >= 100, f"expected >= 100 test files scanned, got {scanned}"

    facade = importlib.import_module(FACADE_MODULE_PATH)
    guarded = set(patched_map) | set(BASELINE_LATE_BOUND_SYMBOLS)
    for sym in sorted(guarded):
        assert hasattr(facade, sym), (
            f"Guarded facade symbol {sym!r} missing from {FACADE_MODULE_PATH} ({sorted(patched_map.get(sym, ()))})"
        )

    violations: list[str] = []
    checked_modules: set[str] = set()
    for py_path in sorted(PKG_DIR.glob("*.py")):
        stem = py_path.stem
        if stem == "__init__":
            continue
        checked_modules.add(stem)
        tree = _parse_file(py_path)
        violations.extend(
            _check_patch_routing_in_tree(
                tree,
                filename=py_path.relative_to(REPO_ROOT).as_posix(),
                patched_symbols=guarded,
            )
        )

    assert checked_modules == EXPECTED_DOMAIN_MODULES
    assert violations == [], "\n".join(violations)


@pytest.mark.parametrize(
    ("bad_source", "expected_fragment"),
    [
        (
            "from .schema import new_commission_id\nclass M:\n    def f(self): return new_commission_id()\n",
            "module-level from-import",
        ),
        (
            "from nekopower.host.ledger import body_hash\nclass M:\n    def f(self): return body_hash('x')\n",
            "module-level from-import",
        ),
        (
            "from nekopower.host.paths import same_directory\nclass M:\n    def f(self): return same_directory('a', 'b')\n",
            "module-level from-import",
        ),
        (
            "from . import schema\nclass M:\n    def f(self): return schema.new_session_id()\n",
            "through owner module",
        ),
        (
            "from nekopower.host import ledger as _ledger_facade\n"
            "class M:\n"
            "    def f(self, t=_ledger_facade._BUSY_TIMEOUT_SECONDS): return t\n",
            "def-time facade read",
        ),
        (
            "from nekopower.host import ledger as _ledger_facade\n"
            "class M:\n"
            "    _FROZEN = _ledger_facade._SCHEMA_VERSION\n",
            "def-time facade read",
        ),
        (
            "class M:\n    def f(self): return _BUSY_TIMEOUT_SECONDS\n",
            "bare global read",
        ),
        (
            "import sqlite3\nclass M:\n    def f(self): return sqlite3.connect(':memory:')\n",
            "bare global read",
        ),
        (
            "class M:\n    def f(self):\n        from .schema import body_hash\n        return body_hash('x')\n",
            "in-function from-import",
        ),
        (
            "class M:\n    def f(self):\n        import sqlite3\n        return sqlite3.connect(':memory:')\n",
            "in-function import of patched module",
        ),
        (
            "from . import schema as shared\n"
            "class M:\n"
            "    def f(self, probe=shared._covers): return probe\n",
            "def-time owner read",
        ),
    ],
)
def test_patch_routing_guard_catches_violation_forms(bad_source: str, expected_fragment: str) -> None:
    """Self-test: the AST checker rejects every snapshot and facade-bypass pattern."""
    patched = {
        "new_commission_id",
        "new_session_id",
        "body_hash",
        "same_directory",
        "_BUSY_TIMEOUT_SECONDS",
        "_SCHEMA_VERSION",
        "_covers",
        "sqlite3",
    }
    tree = ast.parse(bad_source, filename="<synthetic>")
    found = _check_patch_routing_in_tree(tree, filename="<synthetic>", patched_symbols=patched)
    assert found and any(expected_fragment in msg for msg in found), f"expected {expected_fragment!r}, got {found}"


def test_patch_routing_guard_accepts_late_facade_read_and_annotations() -> None:
    """Self-test: valid late-binding facade reads, annotations, and local shadowing pass cleanly."""
    good_source = (
        "from __future__ import annotations\n"
        "import sqlite3\n"
        "from nekopower.host import ledger as _ledger_facade\n"
        "class M:\n"
        "    def f(self, conn: sqlite3.Connection) -> sqlite3.Row | None:\n"
        "        row: sqlite3.Row | None = None\n"
        "        timeout = _ledger_facade._BUSY_TIMEOUT_SECONDS\n"
        "        _ = _ledger_facade.sqlite3.Row\n"
        "        return row if timeout > 0 else None\n"
        "    def g(self, body_hash: str) -> str:\n"
        "        fn = lambda new_session_id: new_session_id\n"
        "        from nekopower.host.ledger import new_commission_id\n"
        "        return fn(body_hash) + new_commission_id()\n"
    )
    tree = ast.parse(good_source, filename="<synthetic>")
    found = _check_patch_routing_in_tree(
        tree,
        filename="<synthetic>",
        patched_symbols={"_BUSY_TIMEOUT_SECONDS", "sqlite3", "body_hash", "new_session_id", "new_commission_id"},
    )
    assert found == []


def test_patch_routing_guard_covers_schema_helper_calls() -> None:
    """Self-test: a helper inside ``schema.py`` calling a patched helper by bare name is caught."""
    source = (
        "def session_idle_lifetime(session, default_lifetime=None): return 10.0\n"
        "class Agent:\n"
        "    def shelved(self, session, now, lifetime):\n"
        "        return session_idle_lifetime(session, lifetime)\n"
    )
    tree = ast.parse(source, filename="<synthetic schema>")
    found = _check_patch_routing_in_tree(
        tree,
        filename="<synthetic schema>",
        patched_symbols={"session_idle_lifetime"},
    )
    assert found and all("bare global read" in msg for msg in found)


def test_harvester_recognizes_aliased_mock_patch_without_matching_plain_calls(tmp_path: Path) -> None:
    """Self-test: harvester tracks aliased ``patch`` calls without false positives on plain helpers."""
    (tmp_path / "test_aliased.py").write_text(
        "from unittest.mock import patch as mock_patch\n"
        'mock_patch("nekopower.host.ledger._BUSY_TIMEOUT_SECONDS", 1.0)\n',
        encoding="utf-8",
    )
    (tmp_path / "test_plain.py").write_text(
        "def helper(name, val): return name, val\n"
        'helper("nekopower.host.ledger._NOT_PATCHED", 1)\n',
        encoding="utf-8",
    )
    targets, scanned = _harvest_facade_patch_targets(tmp_path)
    assert scanned == 2
    assert "_BUSY_TIMEOUT_SECONDS" in targets
    assert "_NOT_PATCHED" not in targets


def test_harvester_keeps_may_create_patches_of_attributes_the_facade_has(tmp_path: Path) -> None:
    """Self-test: ``raising=False`` / ``create=True`` drops only attributes absent from the facade."""
    (tmp_path / "test_opt_out.py").write_text(
        "from nekopower.host import ledger\n"
        "def test_x(monkeypatch):\n"
        '    monkeypatch.setattr(ledger, "_EXISTING", 1, raising=False)\n'
        '    monkeypatch.setattr(ledger, "_ABSENT", 1, raising=False)\n'
        '    monkeypatch.setattr("nekopower.host.ledger._EXISTING_TOO", 1, raising=False)\n',
        encoding="utf-8",
    )
    targets, _scanned = _harvest_facade_patch_targets(
        tmp_path, present=lambda attr: attr in {"_EXISTING", "_EXISTING_TOO"}
    )
    assert set(targets) == {"_EXISTING", "_EXISTING_TOO"}


def test_harvester_respects_fixture_shadowing_and_reimports(tmp_path: Path) -> None:
    """Self-test: a ``host`` fixture shadows ``from nekopower import host`` until re-imported."""
    (tmp_path / "test_fixture.py").write_text(
        "from nekopower import host\n"
        "def test_fixture(host, monkeypatch):\n"
        '    monkeypatch.setattr(host.ledger, "_INSTANCE_METHOD", None)\n'
        "def test_module(monkeypatch):\n"
        '    monkeypatch.setattr(host.ledger, "_BUSY_TIMEOUT_SECONDS", 1.0)\n'
        "def test_lambda(monkeypatch):\n"
        '    (lambda host: monkeypatch.setattr(host.ledger, "_IN_LAMBDA", 0))(None)\n'
        "def test_imported_again(host, monkeypatch):\n"
        "    from nekopower import host\n"
        '    monkeypatch.setattr(host.ledger, "_IMPORTED_AGAIN", 0)\n'
        "def test_nested_import_only(host, monkeypatch):\n"
        "    def inner():\n"
        "        from nekopower import host\n"
        "        return host\n"
        '    monkeypatch.setattr(host.ledger, "_STILL_SHADOWED", 0)\n'
        "def test_before_and_after(host, monkeypatch):\n"
        '    monkeypatch.setattr(host.ledger, "_BEFORE_IMPORT", 0, raising=False)\n'
        "    from nekopower import host\n"
        '    monkeypatch.setattr(host.ledger, "_AFTER_IMPORT", 0)\n',
        encoding="utf-8",
    )
    targets, _scanned = _harvest_facade_patch_targets(tmp_path, present=lambda _attr: True)
    assert set(targets) == {"_BUSY_TIMEOUT_SECONDS", "_IMPORTED_AGAIN", "_AFTER_IMPORT"}


# ---------------------------------------------------------------------------
# 4. Runtime monkeypatch sentinels across all four domains
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_facade_monkeypatch_reaches_all_four_domains_at_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """End-to-end sentinel check: monkeypatching ``nekopower.host.ledger`` reaches all four domains."""
    from nekopower.host import ledger as facade
    from nekopower.host.ledger import commissions as commissions_mod

    now = 1_700_000_000.0
    ledger = facade.Ledger(tmp_path / "ledger.db", clock=lambda: now)

    try:
        # Domain 1 (schema): ``_BUSY_TIMEOUT_SECONDS`` and ``sqlite3`` during ``open()``,
        # ``_covers`` during ``note_stop_owed()``, and ``session_idle_lifetime`` in ``Agent.shelved()``.
        connect_timeouts: list[float | None] = []
        real_connect = facade.sqlite3.connect

        class _SqliteProxy:
            Row = facade.sqlite3.Row
            IntegrityError = facade.sqlite3.IntegrityError

            @staticmethod
            def connect(*args: Any, **kwargs: Any) -> Any:
                connect_timeouts.append(kwargs.get("timeout"))
                return real_connect(*args, **kwargs)

        monkeypatch.setattr(facade, "_BUSY_TIMEOUT_SECONDS", 7.25)
        monkeypatch.setattr(facade, "sqlite3", _SqliteProxy)
        await ledger.open()
        assert connect_timeouts == [7.25]

        covers_calls: list[tuple[int, int]] = []
        ledger.note_stop_owed(5, "first-stop")
        monkeypatch.setattr(
            facade,
            "_covers",
            lambda held, wanted: (covers_calls.append((held, wanted)), True)[1],
        )
        ledger.note_stop_owed(9, "second-stop")
        assert covers_calls == [(5, 9)]
        ledger.clear_stop_owed()

        # Domain 2 (commissions): ``new_commission_id`` and ``new_cron_job_id``.
        monkeypatch.setattr(facade, "new_commission_id", lambda: "cm_sentinel_001")
        created, was_created = await ledger.create(
            lanlan_name="lanlan",
            title="Sentinel commission",
            dispatch_text="do work",
            source="dispatch",
            route="task_agent",
        )
        assert was_created is True and created.id == "cm_sentinel_001"

        monkeypatch.setattr(facade, "new_cron_job_id", lambda: "cron_sentinel_001")
        cron_job = await ledger.cron_create(
            name="sentinel-job",
            schedule="*/5 * * * *",
            prompt="ping",
            lanlan_name="lanlan",
        )
        assert cron_job.id == "cron_sentinel_001"

        # Domain 3 (sessions) + Domain 1 helper (Agent.shelved): ``new_session_id`` and ``session_idle_lifetime``.
        monkeypatch.setattr(facade, "new_session_id", lambda: "ss_sentinel_001")
        session = await ledger.create_session(
            lanlan_name="lanlan",
            name="sentinel-session",
            kind="single",
            workdir=str(tmp_path),
        )
        assert session.id == "ss_sentinel_001"

        lifetime_calls: list[tuple[str, float | None]] = []

        def fake_lifetime(sess: Any, default: float | None = None) -> float:
            lifetime_calls.append((sess.id, default))
            return 0.0

        monkeypatch.setattr(facade, "session_idle_lifetime", fake_lifetime)
        agent = await ledger.agent_of(session.id)
        assert agent is not None
        assert agent.shelved(session, now=now + 1.0, lifetime=3600.0) == "idle"
        assert await ledger.session_alive(session, now=now + 1.0) is False
        assert len(lifetime_calls) >= 2 and all(sid == "ss_sentinel_001" for sid, _ in lifetime_calls)

        # Domain 4 (events): ``body_hash`` in ``message_add()`` and ``is_external_taint_tool`` in taint check.
        monkeypatch.setattr(facade, "new_session_id", lambda: "ss_sentinel_002")
        peer_session = await ledger.create_session(
            lanlan_name="lanlan",
            name="sentinel-peer",
            kind="single",
            workdir=str(tmp_path),
        )
        monkeypatch.setattr(facade, "body_hash", lambda _text: "sentinel-digest-abc")
        msg, refusal, _wait = await ledger.message_add(
            from_session=session.id,
            from_commission=None,
            to_session=peer_session.id,
            body="hello peer",
            depth=0,
            notify_when_done=False,
            notice_after=60.0,
            limits=facade.MessageLimits(target_interval=0.0, per_hour=10, queue_max=10, dedup_seconds=60.0),
        )
        assert refusal == "" and msg is not None and msg.body_hash == "sentinel-digest-abc"

        taint_calls: list[tuple[str, str]] = []
        monkeypatch.setattr(
            facade,
            "is_external_taint_tool",
            lambda tool_name, target: (taint_calls.append((tool_name, target)), tool_name == "custom_ext")[1],
        )
        synthetic_rows = [
            {
                "commission_id": "cm_sentinel_001",
                "type": "tool_start",
                "payload": json.dumps(
                    {"tool_name": "custom_ext", "tool_call_id": "call-1", "capability_target": "ext"}
                ),
            },
            {
                "commission_id": "cm_sentinel_001",
                "type": "tool_end",
                "payload": json.dumps({"tool_name": "custom_ext", "tool_call_id": "call-1", "is_error": False}),
            },
        ]
        assert facade.Ledger._events_have_external_success(synthetic_rows) is True  # type: ignore[arg-type]
        assert taint_calls == [("custom_ext", "ext")]

        # Shared logger caplog routing from a split submodule.
        with caplog.at_level(logging.WARNING, logger=FACADE_MODULE_PATH):
            commissions_mod.logger.warning("ledger-sentinel-warning")
        assert any(r.name == FACADE_MODULE_PATH and r.message == "ledger-sentinel-warning" for r in caplog.records)
    finally:
        await ledger.close()


# ---------------------------------------------------------------------------
# 5. Fresh import isolation & single-writer off-loop SQLite contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry_module",
    [
        "nekopower.host.ledger",
        "nekopower.host.ledger.schema",
        "nekopower.host.ledger.commissions",
        "nekopower.host.ledger.sessions",
        "nekopower.host.ledger.events",
    ],
)
def test_fresh_import_entry_forms_no_heavy_sdks_or_threads(entry_module: str, tmp_path: Path) -> None:
    """Every entry form imports cleanly with no circular imports, heavy SDKs, or stray threads."""
    program = (
        "import importlib, multiprocessing, sys, threading\n"
        f"mod = importlib.import_module({entry_module!r})\n"
        "facade = importlib.import_module('nekopower.host.ledger')\n"
        "assert hasattr(facade, 'Ledger') and hasattr(facade, 'Commission')\n"
        "heavy = sorted(name for name in ('openai', 'anthropic', 'httpx', 'httpx2', 'bs4', 'PIL', 'tiktoken',"
        " 'utils.config_manager', 'utils.logger_config', 'utils.llm_client') if name in sys.modules)\n"
        "print('heavy=' + ','.join(heavy))\n"
        "print('threads=' + str(threading.active_count()))\n"
        "print('children=' + str(len(multiprocessing.active_children())))\n"
    )
    env = {**child_process_env(tmp_path), "PYTHONIOENCODING": "utf-8"}
    completed = subprocess.run(
        [sys.executable, "-c", program],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    lines = dict(line.split("=", 1) for line in completed.stdout.strip().splitlines() if "=" in line)
    assert lines["heavy"] == "", f"Unexpected heavy imports for {entry_module}: {lines['heavy']}"
    assert lines["threads"] == "1", f"Import of {entry_module} spawned threads: {lines['threads']}"
    assert lines["children"] == "0", f"Import of {entry_module} spawned children: {lines['children']}"


@pytest.mark.asyncio
async def test_single_writer_executor_runs_off_event_loop_thread(tmp_path: Path) -> None:
    """``Ledger`` keeps a single worker thread and runs all SQLite transactions off the event loop."""
    from nekopower.host.ledger import Ledger

    loop_thread = threading.current_thread()
    ledger = Ledger(tmp_path / "ledger.db")

    # Lazy open: constructing Ledger neither starts an executor nor opens SQLite.
    assert ledger._executor is None
    assert ledger._conn is None

    try:
        connect_threads: list[threading.Thread] = []
        orig_connect = ledger._connect

        def _spy_connect():
            connect_threads.append(threading.current_thread())
            return orig_connect()

        ledger._connect = _spy_connect  # type: ignore[method-assign]
        seen_threads: list[threading.Thread] = []

        def probe(_conn: Any) -> int:
            seen_threads.append(threading.current_thread())
            return 1

        assert await ledger.run(probe) == 1
        assert await ledger.run(probe) == 1

        assert ledger._executor is not None
        assert ledger._executor._max_workers == 1
        assert len(connect_threads) == 1
        assert len(seen_threads) == 2
        assert connect_threads[0] is seen_threads[0]
        assert seen_threads[0] is seen_threads[1]
        assert connect_threads[0] is not loop_thread
        assert connect_threads[0].name.startswith("nekopower-ledger")
    finally:
        await ledger.close()

    with pytest.raises(RuntimeError, match="the ledger is closed"):
        await ledger.open()


def test_patch_harvester_and_guard_handle_patch_multiple_and_dotted_owner_chains(tmp_path: Path) -> None:
    """Self-test: AST harvester collects ``patch.multiple`` (kwargs + ``**dict``) and guard catches in-function & dotted owner reads."""
    sample_test = tmp_path / "test_sample_multiple.py"
    sample_test.write_text(
        "from unittest.mock import patch, patch as mock_patch\n"
        "import unittest.mock as mock_mod\n"
        "import nekopower.host.ledger as ledger_mod\n"
        "class Helper:\n"
        "    def multiple(self, target, **kw): return target, kw\n"
        "def test_demo():\n"
        "    with patch.multiple('nekopower.host.ledger', sqlite3=1, **{'body_hash': 2, 'nonexistent_opt': 3, 'create': True}):\n"
        "        pass\n"
        "    with mock_patch.multiple(ledger_mod, new_commission_id=lambda: 'c1'):\n"
        "        pass\n"
        "    with mock_mod.patch.multiple(ledger_mod, new_session_id=lambda: 's1'):\n"
        "        pass\n"
        "    Helper().multiple(ledger_mod, unrelated_from_ctor=1)\n"
        "    helper = Helper()\n"
        "    helper.multiple(ledger_mod, unrelated_from_var=1)\n",
        encoding="utf-8",
    )
    harvested, scanned = _harvest_facade_patch_targets(tmp_path)
    assert scanned == 1
    assert {"sqlite3", "body_hash", "new_commission_id", "new_session_id"}.issubset(harvested)
    assert "create" not in harvested
    assert "nonexistent_opt" not in harvested
    assert "unrelated_from_ctor" not in harvested
    assert "unrelated_from_var" not in harvested

    bad_submodule = ast.parse(
        "import nekopower.host.ledger.schema\n"
        "from . import schema as mod_s\n"
        "def f():\n"
        "    return nekopower.host.ledger.schema.sqlite3\n"
        "def g(x=nekopower.host.ledger.schema.sqlite3):\n"
        "    return x\n"
        "def h():\n"
        "    from . import schema as s\n"
        "    return s.sqlite3\n"
        "def k():\n"
        "    import nekopower.host.ledger.schema\n"
        "    return nekopower.host.ledger.schema.sqlite3\n"
        "def shadowed(nekopower):\n"
        "    return nekopower.host.ledger.schema.sqlite3\n"
        "def after_comp(items):\n"
        "    _ = [mod_s.sqlite3 for mod_s in items]\n"
        "    return mod_s.sqlite3\n"
        "def closure_before_local_import():\n"
        "    def inner_read():\n"
        "        return mod_s.sqlite3\n"
        "    def inner_shadowed(mod_s):\n"
        "        return mod_s.sqlite3\n"
        "    from . import schema as mod_s\n"
        "    return inner_read(), inner_shadowed(object())\n",
        filename="bad_dotted.py",
    )
    violations = _check_patch_routing_in_tree(
        bad_submodule,
        filename="bad_dotted.py",
        patched_symbols=frozenset({"sqlite3"}),
    )
    assert any("bad_dotted.py:4:" in v and "through owner module 'nekopower.host.ledger.schema'" in v for v in violations), violations
    assert any("bad_dotted.py:5:" in v and "def-time owner read nekopower.host.ledger.schema.sqlite3" in v for v in violations), violations
    assert any("bad_dotted.py:9:" in v and "through owner module 's'" in v for v in violations), violations
    assert any("bad_dotted.py:12:" in v and "through owner module 'nekopower.host.ledger.schema'" in v for v in violations), violations
    assert not any("bad_dotted.py:14:" in v for v in violations), violations
    assert not any("bad_dotted.py:16:" in v for v in violations), violations
    assert any("bad_dotted.py:17:" in v and "through owner module 'mod_s'" in v for v in violations), violations
    assert any("bad_dotted.py:20:" in v and "through owner module 'mod_s'" in v for v in violations), violations
    assert not any("bad_dotted.py:22:" in v for v in violations), violations
