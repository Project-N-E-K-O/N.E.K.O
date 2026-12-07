# -*- coding: utf-8 -*-
"""Guard: ``stream_text`` must never read bare ``user_message`` after boxing.

In ``main_logic/omni_offline_client/_streaming.py``, ``stream_text`` appends
``user_message`` to ``self._conversation_history`` and boxes it into
``user_message_ref = [user_message]`` so mid-turn replacements
(``_evict_old_images`` and ``_finalize_history_replacement``) rebind
``user_message_ref[0]`` in place.

Any downstream code in ``stream_text`` that keeps using bare ``user_message``
(or a pre-boxing alias, or a closure capturing it) silently holds a stale
``HumanMessage`` anchor whenever the turn's history entry is replaced. This
guard pins two layers of defense:

1. ``del user_message`` immediately follows ``user_message_ref = [user_message]``
   so any runtime access raises ``UnboundLocalError`` / ``NameError`` on the
   first test run, even on plain text-only turns.
2. No statement after boxing (including cold error/cancellation branches and
   nested closures) references bare ``user_message`` or a pre-boxing alias.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.repo_ast_cache import parse_source_file


REPO_ROOT = Path(__file__).resolve().parents[2]
STREAMING_MODULE_PATH = REPO_ROOT / "main_logic" / "omni_offline_client" / "_streaming.py"


def _find_stream_text_nodes(tree: ast.Module) -> list[ast.AsyncFunctionDef]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "stream_text"
    ]


def _is_boxing_stmt(stmt: ast.stmt) -> bool:
    """Match ``user_message_ref = [user_message]`` (with or without annotation)."""
    if isinstance(stmt, ast.Assign):
        if len(stmt.targets) != 1:
            return False
        target = stmt.targets[0]
        value = stmt.value
    elif isinstance(stmt, ast.AnnAssign):
        target = stmt.target
        value = stmt.value
    else:
        return False
    return (
        isinstance(target, ast.Name)
        and target.id == "user_message_ref"
        and isinstance(value, ast.List)
        and len(value.elts) == 1
        and isinstance(value.elts[0], ast.Name)
        and value.elts[0].id == "user_message"
    )


def _is_del_user_message_stmt(stmt: ast.stmt) -> bool:
    """Match ``del user_message`` (including multi-target delete containing it)."""
    if not isinstance(stmt, ast.Delete):
        return False
    return any(isinstance(t, ast.Name) and t.id == "user_message" for t in stmt.targets)


def _extract_target_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Name):
        names.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            names.update(_extract_target_names(elt))
    elif isinstance(node, ast.Starred):
        names.update(_extract_target_names(node.value))
    return names


def _extract_pattern_names(pattern: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
    return names


def _collect_local_bindings(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Return names locally bound in ``func``'s own scope (excluding globals/nonlocals)."""
    bound: set[str] = set()
    args = func.args
    for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
        bound.add(arg.arg)
    if args.vararg is not None:
        bound.add(args.vararg.arg)
    if args.kwarg is not None:
        bound.add(args.kwarg.arg)

    nonlocal_or_global: set[str] = set()

    def _walk_body(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.Nonlocal, ast.Global)):
                nonlocal_or_global.update(stmt.names)
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound.add(stmt.name)
                continue
            if isinstance(stmt, ast.ClassDef):
                bound.add(stmt.name)
                continue
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    bound.add(alias.asname or alias.name.split(".")[0])
                continue
            if isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name != "*":
                        bound.add(alias.asname or alias.name)
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    bound.update(_extract_target_names(target))
            elif isinstance(stmt, ast.AnnAssign):
                bound.update(_extract_target_names(stmt.target))
            elif isinstance(stmt, ast.AugAssign):
                bound.update(_extract_target_names(stmt.target))
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    bound.update(_extract_target_names(target))
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                bound.update(_extract_target_names(stmt.target))
                _walk_body(stmt.body)
                _walk_body(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        bound.update(_extract_target_names(item.optional_vars))
                _walk_body(stmt.body)
            elif isinstance(stmt, (ast.If, ast.While)):
                _walk_body(stmt.body)
                _walk_body(stmt.orelse)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                _walk_body(stmt.body)
                for handler in stmt.handlers:
                    if handler.name:
                        bound.add(handler.name)
                    _walk_body(handler.body)
                _walk_body(stmt.orelse)
                _walk_body(stmt.finalbody)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    bound.update(_extract_pattern_names(case.pattern))
                    _walk_body(case.body)

            # Walrus expressions inside non-nested expressions bind in the enclosing function.
            for sub in _iter_same_scope_exprs(stmt):
                if isinstance(sub, ast.NamedExpr):
                    bound.update(_extract_target_names(sub.target))

    _walk_body(func.body)
    return bound - nonlocal_or_global


def _iter_same_scope_exprs(node: ast.AST):
    """Yield expression nodes in the current scope without entering nested scopes."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(cur, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # Comprehensions have their own scope except for walrus targets,
            # which Python binds in the enclosing function scope.
            for sub in ast.walk(cur):
                if isinstance(sub, ast.NamedExpr):
                    yield sub
            continue
        yield cur
        stack.extend(ast.iter_child_nodes(cur))


def _expr_embeds_tracked_name(expr: ast.AST | None, tracked: set[str]) -> bool:
    """Return True when ``expr`` evaluates to or directly embeds a tracked name."""
    if expr is None:
        return False
    if isinstance(expr, ast.Name):
        return expr.id in tracked
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return any(_expr_embeds_tracked_name(elt, tracked) for elt in expr.elts)
    if isinstance(expr, ast.Dict):
        return any(
            _expr_embeds_tracked_name(k, tracked) or _expr_embeds_tracked_name(v, tracked)
            for k, v in zip(expr.keys, expr.values)
        )
    if isinstance(expr, ast.IfExp):
        return (
            _expr_embeds_tracked_name(expr.body, tracked)
            or _expr_embeds_tracked_name(expr.orelse, tracked)
        )
    if isinstance(expr, ast.NamedExpr):
        return _expr_embeds_tracked_name(expr.value, tracked)
    if isinstance(expr, (ast.Subscript, ast.Starred)):
        return _expr_embeds_tracked_name(expr.value, tracked)
    if isinstance(expr, ast.BoolOp):
        return any(_expr_embeds_tracked_name(v, tracked) for v in expr.values)
    if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        inner_tracked = set(tracked)
        for idx, gen in enumerate(expr.generators):
            iter_tracked = tracked if idx == 0 else inner_tracked
            target_names = _extract_target_names(gen.target)
            if _expr_embeds_tracked_name(gen.iter, iter_tracked):
                # A GeneratorExp keeps its outermost iterator frame alive across
                # boxing even if its element transforms the item (e.g. .content).
                if isinstance(expr, ast.GeneratorExp):
                    return True
                inner_tracked |= target_names
            else:
                inner_tracked -= target_names
        if isinstance(expr, ast.DictComp):
            return (
                _expr_embeds_tracked_name(expr.key, inner_tracked)
                or _expr_embeds_tracked_name(expr.value, inner_tracked)
            )
        return _expr_embeds_tracked_name(expr.elt, inner_tracked)
    return False


def _collect_pre_box_aliases(pre_box_stmts: list[ast.stmt]) -> set[str]:
    """Find local names aliased directly to ``user_message`` before boxing."""
    tracked = {"user_message"}
    assignments: list[tuple[set[str], ast.AST | None]] = []

    def _gather(stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, ast.Assign):
                targets: set[str] = set()
                for t in stmt.targets:
                    targets.update(_extract_target_names(t))
                assignments.append((targets, stmt.value))
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                assignments.append((_extract_target_names(stmt.target), stmt.value))
            for sub in _iter_same_scope_exprs(stmt):
                if isinstance(sub, ast.NamedExpr):
                    assignments.append((_extract_target_names(sub.target), sub.value))
            for attr in ("body", "orelse", "finalbody"):
                child_stmts = getattr(stmt, attr, None)
                if isinstance(child_stmts, list):
                    _gather(child_stmts)
            if isinstance(stmt, (ast.Try, ast.TryStar)):
                for handler in stmt.handlers:
                    _gather(handler.body)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    _gather(case.body)

    _gather(pre_box_stmts)
    changed = True
    while changed:
        changed = False
        for targets, value in assignments:
            if _expr_embeds_tracked_name(value, tracked):
                new_names = targets - tracked - {"user_message_ref"}
                if new_names:
                    tracked.update(new_names)
                    changed = True
    return tracked


def _scan_node_for_forbidden(
    node: ast.AST,
    forbidden: set[str],
    *,
    allow_rebind: bool,
    violations: list[str],
) -> None:
    """Recursively report unshadowed references to ``forbidden`` names."""
    if not forbidden:
        return

    if isinstance(node, ast.Name):
        if node.id in forbidden and (not allow_rebind or isinstance(node.ctx, ast.Load)):
            violations.append(
                f"line {node.lineno}: forbidden reference to '{node.id}' ({type(node.ctx).__name__})"
            )
        return

    if isinstance(node, ast.Nonlocal):
        for name in node.names:
            if name in forbidden:
                violations.append(
                    f"line {node.lineno}: nested function declares 'nonlocal {name}'"
                )
        return

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # Default values and decorators evaluate in the enclosing scope.
        for dec in node.decorator_list:
            _scan_node_for_forbidden(dec, forbidden, allow_rebind=allow_rebind, violations=violations)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                _scan_node_for_forbidden(
                    default, forbidden, allow_rebind=allow_rebind, violations=violations
                )
        shadowed = _collect_local_bindings(node)
        inner_forbidden = forbidden - shadowed
        for stmt in node.body:
            _scan_node_for_forbidden(stmt, inner_forbidden, allow_rebind=True, violations=violations)
        return

    if isinstance(node, ast.Lambda):
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                _scan_node_for_forbidden(
                    default, forbidden, allow_rebind=allow_rebind, violations=violations
                )
        shadowed = {
            a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        }
        if node.args.vararg is not None:
            shadowed.add(node.args.vararg.arg)
        if node.args.kwarg is not None:
            shadowed.add(node.args.kwarg.arg)
        _scan_node_for_forbidden(
            node.body, forbidden - shadowed, allow_rebind=True, violations=violations
        )
        return

    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        # Outermost generator iter runs in the enclosing scope; targets shadow
        # subsequent clauses and the element expression(s).
        inner_forbidden = set(forbidden)
        for idx, gen in enumerate(node.generators):
            _scan_node_for_forbidden(
                gen.iter,
                forbidden if idx == 0 else inner_forbidden,
                allow_rebind=allow_rebind if idx == 0 else True,
                violations=violations,
            )
            inner_forbidden -= _extract_target_names(gen.target)
            for cond in gen.ifs:
                _scan_node_for_forbidden(cond, inner_forbidden, allow_rebind=True, violations=violations)
        if isinstance(node, ast.DictComp):
            _scan_node_for_forbidden(node.key, inner_forbidden, allow_rebind=True, violations=violations)
            _scan_node_for_forbidden(node.value, inner_forbidden, allow_rebind=True, violations=violations)
        else:
            _scan_node_for_forbidden(node.elt, inner_forbidden, allow_rebind=True, violations=violations)
        return

    if isinstance(node, ast.ClassDef):
        for dec in node.decorator_list:
            _scan_node_for_forbidden(dec, forbidden, allow_rebind=allow_rebind, violations=violations)
        for base in node.bases:
            _scan_node_for_forbidden(base, forbidden, allow_rebind=allow_rebind, violations=violations)
        for kw in node.keywords:
            _scan_node_for_forbidden(kw.value, forbidden, allow_rebind=allow_rebind, violations=violations)
        # Class bodies do not introduce a closure scope for methods, so scan statements directly.
        for stmt in node.body:
            _scan_node_for_forbidden(stmt, forbidden, allow_rebind=True, violations=violations)
        return

    for child in ast.iter_child_nodes(node):
        _scan_node_for_forbidden(child, forbidden, allow_rebind=allow_rebind, violations=violations)


def _scan_pre_box_node(
    node: ast.AST,
    forbidden: set[str],
    violations: list[str],
) -> None:
    """Reject deferred scopes defined before boxing that capture ``forbidden`` names.

    Preserves comprehension target shadowing for eager comprehensions so
    ``[lambda: user_message.content for user_message in self._history]`` is
    accepted, while ``GeneratorExp`` and tainted loop targets are flagged.
    """
    if not forbidden:
        return

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        _scan_node_for_forbidden(node, forbidden, allow_rebind=True, violations=violations)
        return

    if isinstance(node, ast.GeneratorExp):
        # Outermost generator iter evaluates eagerly before boxing (e.g.
        # ``any(p for p in user_message.content)``), while its filters, inner
        # generators, and element expression execute lazily when consumed.
        inner_forbidden = set(forbidden)
        for idx, gen in enumerate(node.generators):
            if idx == 0:
                _scan_pre_box_node(gen.iter, forbidden, violations)
                iter_forbidden = forbidden
            else:
                _scan_node_for_forbidden(
                    gen.iter, inner_forbidden, allow_rebind=True, violations=violations
                )
                iter_forbidden = inner_forbidden
            target_names = _extract_target_names(gen.target)
            if _expr_embeds_tracked_name(gen.iter, iter_forbidden):
                inner_forbidden |= target_names
            else:
                inner_forbidden -= target_names
            for cond in gen.ifs:
                _scan_node_for_forbidden(
                    cond, inner_forbidden, allow_rebind=True, violations=violations
                )
        _scan_node_for_forbidden(
            node.elt, inner_forbidden, allow_rebind=True, violations=violations
        )
        return

    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp)):
        inner_forbidden = set(forbidden)
        for idx, gen in enumerate(node.generators):
            iter_forbidden = forbidden if idx == 0 else inner_forbidden
            _scan_pre_box_node(gen.iter, iter_forbidden, violations)
            target_names = _extract_target_names(gen.target)
            if _expr_embeds_tracked_name(gen.iter, iter_forbidden):
                inner_forbidden |= target_names
            else:
                inner_forbidden -= target_names
            for cond in gen.ifs:
                _scan_pre_box_node(cond, inner_forbidden, violations)
        if isinstance(node, ast.DictComp):
            _scan_pre_box_node(node.key, inner_forbidden, violations)
            _scan_pre_box_node(node.value, inner_forbidden, violations)
        else:
            _scan_pre_box_node(node.elt, inner_forbidden, violations)
        return

    for child in ast.iter_child_nodes(node):
        _scan_pre_box_node(child, forbidden, violations)


def _scan_pre_box_nested_scopes(
    stmts: list[ast.stmt],
    forbidden: set[str],
    violations: list[str],
) -> None:
    """Reject closures and generators defined before boxing that capture ``user_message``."""
    for stmt in stmts:
        _scan_pre_box_node(stmt, forbidden, violations)


def _find_bare_user_message_violations(tree: ast.Module) -> list[str]:
    """Return every violation of the ``user_message_ref`` invariant in ``stream_text``."""
    stream_text_nodes = _find_stream_text_nodes(tree)
    if len(stream_text_nodes) != 1:
        return [f"expected exactly 1 async def stream_text, found {len(stream_text_nodes)}"]

    stream_text = stream_text_nodes[0]
    box_indices = [
        idx for idx, stmt in enumerate(stream_text.body) if _is_boxing_stmt(stmt)
    ]
    if len(box_indices) != 1:
        return [
            f"expected exactly 1 top-level 'user_message_ref = [user_message]' in stream_text, "
            f"found {len(box_indices)}"
        ]

    box_idx = box_indices[0]
    violations: list[str] = []

    del_idx = box_idx + 1
    if del_idx >= len(stream_text.body) or not _is_del_user_message_stmt(stream_text.body[del_idx]):
        violations.append(
            f"line {stream_text.body[box_idx].lineno}: 'del user_message' must immediately "
            f"follow 'user_message_ref = [user_message]'"
        )
        post_box_start = box_idx + 1
    else:
        post_box_start = del_idx + 1

    forbidden = _collect_pre_box_aliases(stream_text.body[:box_idx])
    _scan_pre_box_nested_scopes(stream_text.body[:box_idx], forbidden, violations)

    for stmt in stream_text.body[post_box_start:]:
        _scan_node_for_forbidden(stmt, forbidden, allow_rebind=False, violations=violations)

    return violations


def _check_source(source: str) -> list[str]:
    return _find_bare_user_message_violations(ast.parse(source))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    text_copy = user_message.content\n"
            "    self._history.append(user_message)\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    def helper():\n"
            "        return user_message_ref[0]\n"
            "    self._commit(user_message_ref[0], text_copy)\n",
            id="clean_ref_and_del",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    def format_msg(user_message):\n"
            "        return user_message.content\n"
            "    fn = lambda user_message: user_message.content\n"
            "    xs = [user_message.content for user_message in self._history]\n"
            "    return format_msg(user_message_ref[0]), fn(user_message_ref[0]), xs\n",
            id="shadowed_in_nested_param_lambda_and_comp",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    def pre_outer(user_message):\n"
            "        def inner():\n"
            "            return user_message.content\n"
            "        return inner()\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    return pre_outer(user_message_ref[0])\n",
            id="pre_box_shadowed_nested_closure",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    callbacks = [lambda: user_message.content for user_message in self._history]\n"
            "    gen = (user_message.content for user_message in self._history)\n"
            "    lines = (line for line in user_message.content.splitlines())\n"
            "    meta_val = user_message.metadata['k']\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    return callbacks, list(gen), list(lines), meta_val, user_message_ref[0]\n",
            id="pre_box_comp_and_genexp_shadowing",
        ),
    ],
)
def test_guard_accepts_safe_patterns(source: str):
    assert _check_source(source) == []


@pytest.mark.parametrize(
    ("source", "expected_fragment"),
    [
        pytest.param(
            "async def other():\n    pass\n",
            "expected exactly 1 async def stream_text",
            id="missing_stream_text",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    self._commit(user_message)\n",
            "expected exactly 1 top-level 'user_message_ref = [user_message]'",
            id="missing_boxing_stmt",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    self._commit(user_message_ref[0])\n",
            "'del user_message' must immediately follow",
            id="missing_del_user_message",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    x = 1\n"
            "    del user_message\n"
            "    self._commit(user_message_ref[0])\n",
            "'del user_message' must immediately follow",
            id="del_not_immediately_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    try:\n"
            "        self._commit(user_message_ref[0])\n"
            "    except RuntimeError:\n"
            "        self._settle(user_message)\n",
            "forbidden reference to 'user_message'",
            id="bare_read_in_cold_except_branch",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    def helper():\n"
            "        return user_message\n"
            "    helper()\n",
            "forbidden reference to 'user_message'",
            id="nested_def_captures_outer_user_message",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    fn = lambda: user_message\n"
            "    fn()\n",
            "forbidden reference to 'user_message'",
            id="lambda_captures_outer_user_message",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    late = lambda: user_message\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    late()\n",
            "forbidden reference to 'user_message'",
            id="pre_box_closure_captures_user_message",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    saved = user_message\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(saved)\n",
            "forbidden reference to 'saved'",
            id="pre_box_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    saved = [user_message]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(saved[0])\n",
            "forbidden reference to 'saved'",
            id="pre_box_list_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    saved = (msg for msg in [user_message])\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(next(saved))\n",
            "forbidden reference to 'saved'",
            id="pre_box_genexp_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    saved = [msg for msg in [user_message]]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(saved[0])\n",
            "forbidden reference to 'saved'",
            id="pre_box_listcomp_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    saved = [box[0] for box in [(user_message,)]]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(saved[0])\n",
            "forbidden reference to 'saved'",
            id="pre_box_listcomp_subscript_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    box = [user_message]\n"
            "    saved = [*box]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    self._settle(saved[0])\n",
            "forbidden reference to 'saved'",
            id="pre_box_starred_alias_read_after_boxing",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    callbacks = [lambda: user_message.content for _ in self._history]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    return [cb() for cb in callbacks]\n",
            "forbidden reference to 'user_message'",
            id="pre_box_listcomp_unshadowed_lambda_capture",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    callbacks = [lambda: msg for msg in [user_message]]\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    return [cb() for cb in callbacks]\n",
            "forbidden reference to 'msg'",
            id="pre_box_listcomp_tainted_target_lambda_capture",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    xs = [x for x in [user_message]]\n"
            "    return xs\n",
            "forbidden reference to 'user_message'",
            id="comprehension_outer_iter_reads_user_message",
        ),
        pytest.param(
            "async def stream_text(self):\n"
            "    user_message = HumanMessage(content='hi')\n"
            "    user_message_ref = [user_message]\n"
            "    del user_message\n"
            "    def helper(flag):\n"
            "        if flag:\n"
            "            nonlocal user_message\n"
            "            user_message = None\n"
            "    helper(True)\n",
            "nonlocal user_message",
            id="nested_nonlocal_user_message",
        ),
    ],
)
def test_guard_rejects_unsafe_patterns(source: str, expected_fragment: str):
    violations = _check_source(source)
    assert violations, "expected guard to report a violation"
    assert any(expected_fragment in msg for msg in violations), violations


def test_streaming_stream_text_guards_against_bare_user_message():
    """Real source guard on ``main_logic/omni_offline_client/_streaming.py``."""
    assert STREAMING_MODULE_PATH.is_file(), f"missing {STREAMING_MODULE_PATH}"
    tree = parse_source_file(STREAMING_MODULE_PATH)
    violations = _find_bare_user_message_violations(tree)
    assert violations == [], (
        "main_logic/omni_offline_client/_streaming.py violates the user_message_ref "
        "guard:\n  " + "\n  ".join(violations)
    )
