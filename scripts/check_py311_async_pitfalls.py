#!/usr/bin/env python3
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
"""Static check: forbid Python 3.11 asyncio pitfalls in new/modified code.

Two rules, enforced as a diff-only ratchet in CI so existing code is not
flagged until touched while newly added code cannot re-introduce either bug:

ASYNC_WAIT_FOR_LOOP
    Inside a ``while`` loop (without crossing into a nested ``def``,
    ``async def``, ``class``, or ``lambda``), calling ``asyncio.wait_for(...)``
    whose first argument (positional or ``fut=``) is a call to ``.wait()``,
    ``.get()``, or ``.recv()`` is flagged. In Python 3.11, ``asyncio.wait_for``
    can swallow an outer ``task.cancel()`` if the inner awaitable completes on
    the same event-loop turn. Use Python 3.11's native
    ``async with asyncio.timeout(...):`` instead.

ASYNC_FIRE_AND_FORGET
    A bare expression statement (``ast.Expr``) whose value is a direct call to
    ``asyncio.create_task(...)``, ``<loop>.create_task(...)``, or
    ``asyncio.ensure_future(...)`` drops the returned ``Task``/``Future``.
    In Python 3.11, the event loop keeps only weak references to tasks, so a
    fire-and-forget task can be garbage-collected mid-flight. Retain the task
    in a module/instance ``set`` and attach ``add_done_callback(tasks.discard)``.
    Calls whose return value is assigned, returned, awaited, passed as an
    argument, appended/added to a container, yielded, or created on a
    ``TaskGroup`` are allowed.

Diff-ratchet enforcement
------------------------
In default mode (or when ``--base`` is passed), only statements whose line span
overlaps lines added/modified in ``HEAD`` relative to the merge-base with
``--base`` (default ``origin/main``) are flagged, and source bytes are read
directly from ``HEAD`` so unstaged working-tree edits cannot skew line numbers.
An explicitly supplied ``--base`` that cannot be resolved (or has no common
ancestor with ``HEAD``) exits with code ``2``; omitting ``--base`` skips with
exit ``0`` when the default ref is absent in a local shallow clone.
Explicit file or directory paths without ``--base`` scan all working-tree lines
in those targets, and ``--full`` scans the whole working tree (minus excluded
directories).

Suppression
-----------
Append ``# noqa: ASYNC_WAIT_FOR_LOOP`` or ``# noqa: ASYNC_FIRE_AND_FORGET``
(plus a short rationale) to any line spanned by the flagged call. Bare
``# noqa`` also matches.

Output
------
Every violation prints as ``path:line:col  CODE  message``.
Exit 1 on any violation, 0 otherwise (2 on unexpected git failure).

Usage:
    python scripts/check_py311_async_pitfalls.py [--base origin/main]
    python scripts/check_py311_async_pitfalls.py [paths...]
    python scripts/check_py311_async_pitfalls.py --full [paths...]
"""
from __future__ import annotations

import argparse
import ast
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path
from typing import Iterable, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent

CODE_WAIT_FOR_LOOP = "ASYNC_WAIT_FOR_LOOP"
CODE_FIRE_AND_FORGET = "ASYNC_FIRE_AND_FORGET"

WAIT_FOR_METHODS = frozenset({"wait", "get", "recv"})

LOOP_RECEIVER_EXACT = frozenset({
    "loop",
    "event_loop",
    "eventloop",
    "get_running_loop",
    "get_event_loop",
    "new_event_loop",
})
LOOP_RECEIVER_SUFFIX = ("_loop",)

# Always-skipped cache, virtualenv, VCS, build, and vendored trees.
JUNK_DIRS = frozenset({
    ".venv",
    "venv",
    ".git",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
    "node_modules",
    ".claude",
    "deps",
})

# Policy-excluded subtrees relative to the scan root (tests and third-party
# plugin payloads). Explicitly passing a file or a directory inside one of
# these subtrees opts in to scanning it.
EXCLUDED_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("tests",),
    ("plugin", "tests"),
    ("plugin", "plugins"),
)

Violation = tuple[int, int, str, str]

_NOQA_PREFIX_RE = re.compile(r"#\s*noqa\b(.*)$")
_NOQA_CODES_RE = re.compile(
    r"^\s*:\s*([A-Za-z0-9_]+(?:\s*,\s*[A-Za-z0-9_]+)*)(?=\s|$|#|[-—–:(])"
)
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _extract_comments(source_bytes: bytes) -> dict[int, str]:
    """Map 1-based line numbers to their Python comment token text."""
    comments: dict[int, str] = {}
    try:
        for tok in tokenize.tokenize(io.BytesIO(source_bytes).readline):
            if tok.type == tokenize.COMMENT:
                comments[tok.start[0]] = tok.string
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
        # Caller falls back to raw source lines if tokenization fails.
        return {}
    return comments


def _has_noqa(comment: str, code: str) -> bool:
    """Return True if ``comment`` carries bare ``# noqa`` or lists ``code``.

    Accepts ``# noqa: CODE``, comma-separated lists like
    ``# noqa: F401, CODE``, and trailing rationales using ``#``, ``-``,
    ``—``, ``(``, or plain text after the code list.
    """
    m = _NOQA_PREFIX_RE.search(comment)
    if not m:
        return False
    rest = m.group(1)
    stripped = rest.lstrip()
    if stripped.startswith(":"):
        cm = _NOQA_CODES_RE.match(rest)
        if not cm:
            return False
        codes = {c.strip() for c in cm.group(1).split(",") if c.strip()}
        return code in codes
    # Bare noqa comment optionally followed by a separator and rationale.
    return stripped == "" or stripped[0] in ("#", "-", "—", "–", "(")


def _tail_name(node: ast.expr) -> str:
    """Return the rightmost identifier of an expression, or empty string."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call):
        return _tail_name(node.func)
    if isinstance(node, ast.Subscript):
        return _tail_name(node.value)
    return ""


def _is_loop_receiver(node: ast.expr) -> bool:
    """Return True when ``node`` looks like an asyncio event loop receiver."""
    tail = _tail_name(node).lower()
    if not tail:
        return False
    if tail in LOOP_RECEIVER_EXACT:
        return True
    return any(tail.endswith(suffix) for suffix in LOOP_RECEIVER_SUFFIX)


def _first_wait_for_arg(call: ast.Call) -> ast.expr | None:
    """Return the awaitable argument passed to ``asyncio.wait_for``."""
    if call.args:
        return call.args[0]
    for kw in call.keywords:
        if kw.arg == "fut":
            return kw.value
    return None


def _wait_for_target_method(expr: ast.expr | None) -> str | None:
    """Return ``'wait'``/``'get'``/``'recv'`` if ``expr`` calls one of them."""
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr in WAIT_FOR_METHODS
    ):
        return expr.func.attr
    return None


def _arg_names(args: ast.arguments) -> set[str]:
    """Return every parameter name bound by a function or lambda signature."""
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _collect_target_names(target: ast.AST, out: set[str]) -> None:
    """Collect bare variable names bound by an assignment/for/with target."""
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_target_names(elt, out)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, out)


def _collect_pattern_names(pattern: ast.pattern, out: set[str]) -> None:
    """Collect variable names bound by a PEP 634 ``match`` pattern."""
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            out.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            out.add(node.rest)


def _annotations_are_postponed(tree: ast.Module) -> bool:
    """Return True if ``tree`` enables ``from __future__ import annotations``."""
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            continue
        if (
            isinstance(stmt, ast.ImportFrom)
            and stmt.level == 0
            and stmt.module == "__future__"
        ):
            if any(alias.name == "annotations" for alias in stmt.names):
                return True
            continue
        break
    return False


def _eager_func_annotations(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.expr]:
    """Return parameter and return annotation expressions on ``node``."""
    exprs: list[ast.expr] = []
    for arg in (
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ):
        if arg.annotation is not None:
            exprs.append(arg.annotation)
    if node.args.vararg is not None and node.args.vararg.annotation is not None:
        exprs.append(node.args.vararg.annotation)
    if node.args.kwarg is not None and node.args.kwarg.annotation is not None:
        exprs.append(node.args.kwarg.annotation)
    if node.returns is not None:
        exprs.append(node.returns)
    return exprs


def _collect_function_local_bindings(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    future_annotations: bool = False,
) -> set[str]:
    """Return names bound as locals in ``func`` under Python lexical scoping.

    Includes parameters plus any name bound directly in ``func.body``
    (assignments, imports, nested defs/classes, ``for``, ``with``,
    ``except ... as``, ``match`` patterns, and PEP 572 walrus ``:=`` targets
    even inside comprehensions), excluding names declared ``global`` or
    ``nonlocal`` in ``func``.
    """
    bound: set[str] = _arg_names(func.args)
    declared_outer: set[str] = set()

    def _scan_walrus_in_comp(comp_node: ast.AST) -> None:
        comp_stack: list[ast.AST] = list(ast.iter_child_nodes(comp_node))
        while comp_stack:
            cur = comp_stack.pop()
            if isinstance(
                cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                continue
            if isinstance(cur, ast.NamedExpr):
                bound.add(cur.target.id)
            comp_stack.extend(ast.iter_child_nodes(cur))

    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared_outer.update(node.names)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            stack.extend(node.decorator_list)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.extend(node.args.defaults)
                stack.extend(d for d in node.args.kw_defaults if d is not None)
                if not future_annotations:
                    stack.extend(_eager_func_annotations(node))
            else:
                stack.extend(node.bases)
                stack.extend(kw.value for kw in node.keywords)
            continue
        if isinstance(node, ast.Lambda):
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            _scan_walrus_in_comp(node)
            continue
        if isinstance(node, ast.Assign):
            for t in node.targets:
                _collect_target_names(t, bound)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            _collect_target_names(node.target, bound)
        elif isinstance(node, ast.NamedExpr):
            bound.add(node.target.id)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _collect_target_names(node.target, bound)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    _collect_target_names(item.optional_vars, bound)
        elif isinstance(node, ast.ExceptHandler):
            if node.name:
                bound.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.match_case):
            _collect_pattern_names(node.pattern, bound)
        stack.extend(ast.iter_child_nodes(node))

    return bound - declared_outer


class _ScopeAliases:
    """Per-scope aliases for ``asyncio`` helpers and active ``TaskGroup``s."""

    __slots__ = (
        "asyncio_mods",
        "wait_for",
        "create_task",
        "ensure_future",
        "task_group_ctors",
        "task_groups",
        "kind",
    )

    def __init__(
        self,
        asyncio_mods: set[str],
        wait_for: set[str],
        create_task: set[str],
        ensure_future: set[str],
        task_group_ctors: set[str] | None = None,
        task_groups: set[str] | None = None,
        kind: str = "module",
    ) -> None:
        self.asyncio_mods = asyncio_mods
        self.wait_for = wait_for
        self.create_task = create_task
        self.ensure_future = ensure_future
        self.task_group_ctors = set(task_group_ctors) if task_group_ctors else set()
        self.task_groups = set(task_groups) if task_groups else set()
        self.kind = kind

    def copy(self, *, kind: str) -> _ScopeAliases:
        return _ScopeAliases(
            set(self.asyncio_mods),
            set(self.wait_for),
            set(self.create_task),
            set(self.ensure_future),
            set(self.task_group_ctors),
            set(self.task_groups),
            kind=kind,
        )

    def discard(self, name: str) -> None:
        self.asyncio_mods.discard(name)
        self.wait_for.discard(name)
        self.create_task.discard(name)
        self.ensure_future.discard(name)
        self.task_group_ctors.discard(name)
        self.task_groups.discard(name)

    def merge_branches(self, other: _ScopeAliases) -> _ScopeAliases:
        """Merge two mutually exclusive branch states into the post-branch state.

        Reachable ``asyncio`` aliases are unioned so subsequent calls on either
        path remain checked; ``TaskGroup`` exemptions are intersected so a
        branch-local exemption never leaks across paths.
        """
        return _ScopeAliases(
            self.asyncio_mods | other.asyncio_mods,
            self.wait_for | other.wait_for,
            self.create_task | other.create_task,
            self.ensure_future | other.ensure_future,
            self.task_group_ctors & other.task_group_ctors,
            self.task_groups & other.task_groups,
            kind=self.kind,
        )


class _AsyncPitfallsVisitor(ast.NodeVisitor):
    """AST visitor collecting Python 3.11 async pitfall violations."""

    def __init__(
        self,
        source_lines: list[str],
        changed_lines: set[int] | None,
        comments: dict[int, str],
        *,
        future_annotations: bool = False,
    ) -> None:
        self._source_lines = source_lines
        self._changed_lines = changed_lines
        self._comments = comments
        self._future_annotations = future_annotations
        self._in_while = False
        self._scopes: list[_ScopeAliases] = [
            _ScopeAliases({"asyncio"}, set(), set(), set(), kind="module")
        ]
        self.violations: list[Violation] = []

    @property
    def _scope(self) -> _ScopeAliases:
        return self._scopes[-1]

    def _enclosing_non_class_scope(self) -> _ScopeAliases:
        for scope in reversed(self._scopes):
            if scope.kind != "class":
                return scope
        return self._scopes[0]

    def _push_scope(self, *, kind: str) -> _ScopeAliases:
        # In Python, class bodies do not act as lexical closures for methods,
        # lambdas, or comprehensions defined inside them.
        parent = self._scope if kind == "class" else self._enclosing_non_class_scope()
        child = parent.copy(kind=kind)
        self._scopes.append(child)
        return child

    def _pop_scope(self) -> None:
        self._scopes.pop()

    def _discard_names(self, names: Iterable[str]) -> None:
        for name in names:
            self._scope.discard(name)

    def _discard_target(self, target: ast.AST) -> None:
        names: set[str] = set()
        _collect_target_names(target, names)
        self._discard_names(names)

    def _span_in_diff(self, start: int, end: int) -> bool:
        if self._changed_lines is None:
            return True
        return any(ln in self._changed_lines for ln in range(start, end + 1))

    def _span_has_noqa(self, start: int, end: int, code: str) -> bool:
        last = min(end, len(self._source_lines))
        for ln in range(start, last + 1):
            comment = self._comments.get(ln)
            if comment is not None and _has_noqa(comment, code):
                return True
        return False

    def _record(self, node: ast.AST, code: str, message: str) -> None:
        start = getattr(node, "lineno", 0)
        if start <= 0:
            return
        end = getattr(node, "end_lineno", None) or start
        if not self._span_in_diff(start, end):
            return
        if self._span_has_noqa(start, end, code):
            return
        col = (getattr(node, "col_offset", 0) or 0) + 1
        self.violations.append((start, col, code, message))

    def _is_asyncio_attr(self, func: ast.expr, attr_name: str) -> bool:
        if not isinstance(func, ast.Attribute) or func.attr != attr_name:
            return False
        value = func.value
        if isinstance(value, ast.Name) and value.id in self._scope.asyncio_mods:
            return True
        # Late-bound facade spelling used across split packages, e.g.
        # ``_core_facade.asyncio.create_task(...)``.
        return isinstance(value, ast.Attribute) and value.attr == "asyncio"

    def _is_wait_for_call(self, call: ast.Call) -> bool:
        func = call.func
        if self._is_asyncio_attr(func, "wait_for"):
            return True
        return isinstance(func, ast.Name) and func.id in self._scope.wait_for

    def _is_task_group_ctor_call(self, expr: ast.expr) -> bool:
        if not isinstance(expr, ast.Call):
            return False
        func = expr.func
        if self._is_asyncio_attr(func, "TaskGroup"):
            return True
        return isinstance(func, ast.Name) and func.id in self._scope.task_group_ctors

    def _fire_and_forget_label(self, call: ast.Call) -> str | None:
        func = call.func
        if self._is_asyncio_attr(func, "create_task"):
            return "asyncio.create_task()"
        if self._is_asyncio_attr(func, "ensure_future"):
            return "asyncio.ensure_future()"
        if isinstance(func, ast.Attribute) and func.attr == "create_task":
            if (
                isinstance(func.value, ast.Name)
                and func.value.id in self._scope.task_groups
            ):
                return None
            if _is_loop_receiver(func.value):
                return "loop.create_task()"
            return None
        if isinstance(func, ast.Name):
            if func.id in self._scope.create_task:
                return "asyncio.create_task()"
            if func.id in self._scope.ensure_future:
                return "asyncio.ensure_future()"
        return None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            self._scope.discard(bound)
            if alias.name == "asyncio" or (
                alias.asname is None and alias.name.startswith("asyncio.")
            ):
                self._scope.asyncio_mods.add(bound)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module == "asyncio":
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                self._scope.discard(bound)
                if alias.name == "wait_for":
                    self._scope.wait_for.add(bound)
                elif alias.name == "create_task":
                    self._scope.create_task.add(bound)
                elif alias.name == "ensure_future":
                    self._scope.ensure_future.add(bound)
                elif alias.name == "TaskGroup":
                    self._scope.task_group_ctors.add(bound)
        else:
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                self._scope.discard(bound)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self._discard_target(target)
            self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
            self._discard_target(node.target)
        self.visit(node.target)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        self._discard_target(node.target)
        self.visit(node.target)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        name = node.target.id
        self._scope.discard(name)
        if self._scope.kind == "comp":
            for scope in reversed(self._scopes[:-1]):
                if scope.kind != "comp":
                    scope.discard(name)
                    break
        self.visit(node.target)

    def _visit_for(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self._discard_target(node.target)
        self.visit(node.target)
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_For(self, node: ast.For) -> None:
        self._visit_for(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_for(node)

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        before = self._scope.copy(kind=self._scope.kind)
        for stmt in node.body:
            self.visit(stmt)
        after_body = self._scope
        if node.orelse:
            self._scopes[-1] = before.copy(kind=before.kind)
            for stmt in node.orelse:
                self.visit(stmt)
            after_else = self._scope
            self._scopes[-1] = after_body.merge_branches(after_else)
        else:
            self._scopes[-1] = before.merge_branches(after_body)

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        added_task_groups: list[str] = []
        for item in node.items:
            self.visit(item.context_expr)
            is_tg = isinstance(node, ast.AsyncWith) and self._is_task_group_ctor_call(
                item.context_expr
            )
            if item.optional_vars is not None:
                self._discard_target(item.optional_vars)
                if is_tg and isinstance(item.optional_vars, ast.Name):
                    self._scope.task_groups.add(item.optional_vars.id)
                    added_task_groups.append(item.optional_vars.id)
                self.visit(item.optional_vars)
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            for name in added_task_groups:
                self._scope.task_groups.discard(name)

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self._scope.discard(node.name)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Match(self, node: ast.Match) -> None:
        self.visit(node.subject)
        for case in node.cases:
            names: set[str] = set()
            _collect_pattern_names(case.pattern, names)
            self._discard_names(names)
            if case.guard is not None:
                self.visit(case.guard)
            for stmt in case.body:
                self.visit(stmt)

    def _visit_comp(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
    ) -> None:
        if node.generators:
            self.visit(node.generators[0].iter)
        self._push_scope(kind="comp")
        try:
            for idx, gen in enumerate(node.generators):
                if idx > 0:
                    self.visit(gen.iter)
                self._discard_target(gen.target)
                self.visit(gen.target)
                for if_expr in gen.ifs:
                    self.visit(if_expr)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)
        finally:
            self._pop_scope()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comp(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comp(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comp(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comp(node)

    def visit_While(self, node: ast.While) -> None:
        prev_in_while = self._in_while
        self._in_while = True
        try:
            self.visit(node.test)
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._in_while = prev_in_while
        # ``while ... else:`` runs once after normal loop termination.
        for stmt in node.orelse:
            self.visit(stmt)

    def _visit_scoped_def(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    ) -> None:
        # Decorators, defaults, and class bases evaluate in the enclosing scope.
        for dec in node.decorator_list:
            self.visit(dec)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in node.args.defaults:
                self.visit(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    self.visit(kw_default)
            if not self._future_annotations:
                for annotation in _eager_func_annotations(node):
                    self.visit(annotation)
        else:
            for base in node.bases:
                self.visit(base)
            for kw in node.keywords:
                self.visit(kw.value)

        # Defining a function or class binds its name in the enclosing scope.
        self._scope.discard(node.name)

        prev_in_while = self._in_while
        self._in_while = False
        if isinstance(node, ast.ClassDef):
            self._push_scope(kind="class")
        else:
            self._push_scope(kind="func")
            self._discard_names(
                _collect_function_local_bindings(
                    node,
                    future_annotations=self._future_annotations,
                )
            )
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._pop_scope()
            self._in_while = prev_in_while

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped_def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped_def(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_scoped_def(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)
        prev_in_while = self._in_while
        self._in_while = False
        self._push_scope(kind="func")
        self._discard_names(_arg_names(node.args))
        try:
            self.visit(node.body)
        finally:
            self._pop_scope()
            self._in_while = prev_in_while

    def visit_Expr(self, node: ast.Expr) -> None:
        if isinstance(node.value, ast.Call):
            label = self._fire_and_forget_label(node.value)
            if label is not None:
                self._record(
                    node.value,
                    CODE_FIRE_AND_FORGET,
                    f"discarded return value of {label}; Python 3.11 keeps only "
                    "weak references to tasks so fire-and-forget tasks may be "
                    "GC'd mid-flight. Store the task in a set with "
                    "`add_done_callback(tasks.discard)`, or append "
                    f"`# noqa: {CODE_FIRE_AND_FORGET}` with a rationale.",
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self._in_while and self._is_wait_for_call(node):
            method = _wait_for_target_method(_first_wait_for_arg(node))
            if method is not None:
                self._record(
                    node,
                    CODE_WAIT_FOR_LOOP,
                    f"asyncio.wait_for(...{method}()) inside a `while` loop can "
                    "swallow outer task cancellation on Python 3.11; use "
                    "`async with asyncio.timeout(...):` instead, or append "
                    f"`# noqa: {CODE_WAIT_FOR_LOOP}` with a rationale.",
                )
        self.generic_visit(node)


def find_violations(
    tree: ast.Module,
    source_lines: list[str],
    changed_lines: set[int] | None,
    *,
    comments: dict[int, str] | None = None,
) -> list[Violation]:
    """Return ``(lineno, col, code, message)`` violations in ``tree``.

    ``changed_lines`` is the set of 1-based line numbers added/modified in the
    diff; a violation is only reported if its line span overlaps the set.
    ``None`` scans every line.
    """
    if comments is None:
        comments = _extract_comments("\n".join(source_lines).encode("utf-8"))
    visitor = _AsyncPitfallsVisitor(
        source_lines,
        changed_lines,
        comments,
        future_annotations=_annotations_are_postponed(tree),
    )
    visitor.visit(tree)
    return visitor.violations


# ---------------------------------------------------------------------------
# git diff plumbing (mirrors scripts/check_docstring_no_cjk.py)
# ---------------------------------------------------------------------------


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        sys.exit(2)
    return result.stdout


def _resolve_merge_base(base: str, *, strict: bool = False) -> str | None:
    """Return merge-base SHA between ``base`` and ``HEAD``, or ``None``.

    When ``strict`` is False (default omitted ``--base``), prints a skip note
    to stderr when ``base`` is missing or lacks common history with ``HEAD``.
    When ``strict`` is True (explicit ``--base``), prints an error message so
    the caller exits non-zero instead of silently passing.
    """
    rev_check = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", base],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if rev_check.returncode != 0:
        if strict:
            print(
                f"py311-async-pitfalls: base ref `{base}` not found.",
                file=sys.stderr,
            )
        else:
            print(
                f"py311-async-pitfalls: base ref `{base}` not found; skipping. "
                "(Set $PY311_ASYNC_PITFALLS_BASE or pass --base to override.)",
                file=sys.stderr,
            )
        return None

    mb = subprocess.run(
        ["git", "merge-base", base, "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )
    if mb.returncode != 0 or not mb.stdout.strip():
        if strict:
            print(
                f"py311-async-pitfalls: no common ancestor with `{base}` "
                "(shallow clone or unrelated history).",
                file=sys.stderr,
            )
        else:
            print(
                f"py311-async-pitfalls: no common ancestor with `{base}` "
                "(shallow clone or unrelated history); skipping.",
                file=sys.stderr,
            )
        return None
    return mb.stdout.strip()


def _git_show_head_bytes(rel_path: str) -> bytes | None:
    """Read raw bytes of ``HEAD:<rel_path>`` directly from git."""
    result = subprocess.run(
        ["git", "show", f"HEAD:{rel_path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        print(
            f"{_safe_display_path(Path(rel_path))}: skipped -- {err}",
            file=sys.stderr,
        )
        return None
    return result.stdout


def _changed_py_entries(merge_base: str) -> list[tuple[str, str | None]]:
    """Return ``(new_path, old_path_or_none)`` for Python files touched in HEAD.

    ``old_path`` is kept only when the rename source was also an enforced
    ``.py`` file, so moving a file out of an excluded subtree (e.g. ``tests/``
    or ``plugin/plugins/``) into enforced code checks all its lines.
    """
    out = _git(
        "-c",
        "diff.renames=true",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--name-status",
        "-B",
        "-M",
        "-z",
        merge_base,
        "HEAD",
    )
    tokens = out.split("\0")
    entries: list[tuple[str, str | None]] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        if not status:
            idx += 1
            continue
        kind = status[0]
        if kind in ("R", "C"):
            if idx + 2 >= len(tokens):
                break
            old_path = tokens[idx + 1]
            new_path = tokens[idx + 2]
            idx += 3
            if new_path.endswith(".py"):
                if old_path.endswith(".py") and (
                    not _is_excluded(REPO_ROOT / old_path)
                    or _is_excluded(REPO_ROOT / new_path)
                ):
                    entries.append((new_path, old_path))
                else:
                    entries.append((new_path, None))
        else:
            if idx + 1 >= len(tokens):
                break
            path = tokens[idx + 1]
            idx += 2
            if kind == "D":
                continue
            if path.endswith(".py"):
                entries.append((path, None))
    return entries


def _added_lines(
    merge_base: str,
    path: str,
    old_path: str | None = None,
) -> set[int]:
    """1-based line numbers in the NEW file added or modified by the diff."""
    if old_path is not None:
        diff = _git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--unified=0",
            f"{merge_base}:{old_path}",
            f"HEAD:{path}",
        )
    else:
        diff = _git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--unified=0",
            merge_base,
            "HEAD",
            "--",
            path,
        )
    lines: set[int] = set()
    for ln in diff.splitlines():
        m = _HUNK_HEADER_RE.match(ln)
        if not m:
            continue
        start = int(m.group(1))
        count = int(m.group(2)) if m.group(2) is not None else 1
        lines.update(range(start, start + count))
    return lines


# ---------------------------------------------------------------------------
# File iteration / parsing / reporting
# ---------------------------------------------------------------------------


def _matches_excluded_prefix(parts: tuple[str, ...]) -> bool:
    for prefix in EXCLUDED_PREFIXES:
        if len(parts) >= len(prefix) and parts[: len(prefix)] == prefix:
            return True
    return False


def _is_excluded(path: Path, *, root: Path | None = None) -> bool:
    """Return True if ``path`` lies under a junk dir or policy-excluded subtree.

    Matches only components relative to ``root`` (default ``REPO_ROOT``) so
    parent directories outside the checkout (e.g. a worktree under ``.claude``
    or a temp dir containing ``tests``) never suppress scanning.
    """
    base = REPO_ROOT if root is None else root
    try:
        rel_parts = path.resolve().relative_to(base.resolve()).parts
    except ValueError:
        try:
            rel_parts = path.relative_to(base).parts
        except ValueError:
            return False
    dir_parts = rel_parts[:-1] if path.suffix == ".py" else rel_parts
    if set(dir_parts) & JUNK_DIRS:
        return True
    return _matches_excluded_prefix(dir_parts)


def _iter_python_files(paths: Iterable[Path]) -> Iterator[Path]:
    """Yield Python files for explicit CLI paths or ``--full`` mode.

    Explicitly passed files are always scanned. Explicitly passed directories
    prune junk directories during traversal and apply ``EXCLUDED_PREFIXES``
    relative to ``REPO_ROOT`` unless the target itself is already inside an
    excluded subtree (so passing ``plugin/plugins/foo`` scans that plugin).
    """
    seen: set[Path] = set()
    resolved_repo = REPO_ROOT.resolve()
    for target in paths:
        if target.is_file():
            if target.suffix == ".py":
                resolved = target.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    yield target
            continue
        if not target.is_dir():
            continue
        resolved_target = target.resolve()
        try:
            target_repo_parts = resolved_target.relative_to(resolved_repo).parts
            inside_repo = True
        except ValueError:
            target_repo_parts = ()
            inside_repo = False
        explicitly_excluded_target = inside_repo and _matches_excluded_prefix(
            target_repo_parts
        )
        for dirpath, dirnames, filenames in os.walk(target):
            current_dir = Path(dirpath)
            rel_to_target = current_dir.resolve().relative_to(resolved_target).parts
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d in JUNK_DIRS:
                    continue
                if not explicitly_excluded_target:
                    if inside_repo:
                        cand_parts = (*target_repo_parts, *rel_to_target, d)
                    else:
                        cand_parts = (*rel_to_target, d)
                    if _matches_excluded_prefix(cand_parts):
                        continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs
            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                file_path = current_dir / fname
                resolved_file = file_path.resolve()
                if resolved_file not in seen:
                    seen.add(resolved_file)
                    yield file_path


def _safe_display_path(path: Path) -> str:
    """Format raw surrogate-escaped paths safely for strict text streams."""
    return (
        path.as_posix()
        .encode("utf-8", errors="surrogateescape")
        .decode("utf-8", errors="backslashreplace")
    )


def _decode_source_lines(raw: bytes) -> list[str]:
    """Decode raw Python source bytes using PEP 263 / UTF-8-BOM detection."""
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    except (SyntaxError, LookupError):
        encoding = "utf-8-sig"
    if raw.startswith(b"\xef\xbb\xbf") and encoding.lower().replace("_", "-") == "utf-8":
        encoding = "utf-8-sig"
    return raw.decode(encoding, errors="replace").splitlines()


def _parse_bytes(
    raw: bytes,
    display_path: Path,
) -> tuple[ast.Module | None, list[str], dict[int, str]]:
    """AST-parse raw Python source bytes (handles UTF-8 BOM & cookies)."""
    try:
        tree = ast.parse(raw, filename=str(display_path))
    except (SyntaxError, ValueError) as exc:
        lineno = getattr(exc, "lineno", None)
        loc = f":{lineno}" if lineno else ""
        msg = getattr(exc, "msg", None) or str(exc)
        print(
            f"{_safe_display_path(display_path)}{loc}: parse error -- {msg}",
            file=sys.stderr,
        )
        return None, [], {}
    return tree, _decode_source_lines(raw), _extract_comments(raw)


def _parse_file(path: Path) -> tuple[ast.Module | None, list[str], dict[int, str]]:
    """Read and AST-parse ``path`` from raw bytes (handles UTF-8 BOM & cookies)."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        print(f"{_safe_display_path(path)}: skipped -- {exc}", file=sys.stderr)
        return None, [], {}
    return _parse_bytes(raw, path)


def _report(path: Path, violations: list[Violation]) -> int:
    try:
        rel = path.relative_to(REPO_ROOT)
    except ValueError:
        rel = path
    safe_rel = _safe_display_path(rel)
    for lineno, col, code, msg in violations:
        print(f"{safe_rel}:{lineno}:{col}  {code}  {msg}")
    return len(violations)


def _diff_entry_selected(file_path: Path, filters: list[Path]) -> bool:
    """Return True if a diff-mode file should be scanned under ``filters``.

    With no filters, default exclusions apply. With explicit filters:
    - An exact file filter opts in even if the file lives in an excluded tree.
    - A directory filter whose own path is already inside an excluded subtree
      (e.g. ``tests`` or ``plugin/plugins/demo``) opts in to that subtree
      while still skipping junk directories inside it.
    - Any other directory filter (including repo root ``.`` or ``plugin``)
      keeps default exclusions active.
    """
    if not filters:
        return not _is_excluded(file_path)

    resolved_file = file_path.resolve()
    resolved_repo = REPO_ROOT.resolve()
    for flt in filters:
        resolved_flt = flt.resolve()
        if resolved_file == resolved_flt:
            return True
        try:
            rel_to_flt = resolved_file.relative_to(resolved_flt)
        except ValueError:
            continue
        dir_parts_in_flt = rel_to_flt.parts[:-1]
        if set(dir_parts_in_flt) & JUNK_DIRS:
            continue
        try:
            flt_repo_parts = resolved_flt.relative_to(resolved_repo).parts
        except ValueError:
            flt_repo_parts = ()
        if _matches_excluded_prefix(flt_repo_parts):
            return True
        if not _is_excluded(file_path):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Forbid Python 3.11 asyncio pitfalls (wait_for in while loops and "
            "fire-and-forget tasks) in new/modified code or explicit paths."
        )
    )
    parser.add_argument(
        "--base",
        default=None,
        help=(
            "Base ref for git diff mode (default: origin/main when no paths "
            "are given; override via $PY311_ASYNC_PITFALLS_BASE)."
        ),
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Scan all lines instead of only git diff added lines.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help=(
            "Files/directories to scan directly (all lines unless --base is "
            "also supplied; defaults to repo root with --full)."
        ),
    )
    args = parser.parse_args(argv)

    total = 0

    if args.full or (args.paths and args.base is None):
        raw_targets = args.paths or ["."]
        targets = [
            Path(p) if Path(p).is_absolute() else REPO_ROOT / p for p in raw_targets
        ]
        for file in _iter_python_files(targets):
            tree, lines, comments = _parse_file(file)
            if tree is None:
                continue
            total += _report(file, find_violations(tree, lines, None, comments=comments))
    else:
        explicit_base = args.base is not None
        base = (
            args.base
            if explicit_base
            else os.environ.get("PY311_ASYNC_PITFALLS_BASE", "origin/main")
        )
        merge_base = _resolve_merge_base(base, strict=explicit_base)
        if merge_base is None:
            return 2 if explicit_base else 0
        filters = [
            Path(p) if Path(p).is_absolute() else REPO_ROOT / p for p in args.paths
        ]
        for rel, old_rel in _changed_py_entries(merge_base):
            file = REPO_ROOT / rel
            if not _diff_entry_selected(file, filters):
                continue
            changed = _added_lines(merge_base, rel, old_path=old_rel)
            if not changed:
                continue
            raw = _git_show_head_bytes(rel)
            if raw is None:
                continue
            tree, lines, comments = _parse_bytes(raw, file)
            if tree is None:
                continue
            total += _report(
                file,
                find_violations(tree, lines, changed, comments=comments),
            )

    if total:
        print(
            f"\n{total} Python 3.11 async pitfall violation(s) found.\n"
            "Fix with `async with asyncio.timeout(...):` or retain task "
            "references in a set with `add_done_callback(tasks.discard)`. "
            f"To justify a rare exemption, append `# noqa: {CODE_WAIT_FOR_LOOP}` "
            f"or `# noqa: {CODE_FIRE_AND_FORGET}` with a rationale.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
