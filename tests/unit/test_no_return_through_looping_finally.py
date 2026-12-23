# -*- coding: utf-8 -*-
"""Regression: no ``return`` from a ``try`` whose ``finally`` contains a ``while``.

CPython keeps the pending return value while the finally block runs. Nuitka
4.3.1 does not when that finally contains a ``while`` loop: the compiled
function returns None, silently ends the process, or segfaults. The frozen
Windows build hit exactly this in ``_run_worker`` (wake-word release smoke got
None back from every worker), and only the frozen binary shows it -- source
runs and unit tests stay green. Store the value and return after the
try/finally instead.
"""
import ast
import re
from pathlib import Path

from tests.repo_ast_cache import parse_source_file, read_source_file


REPO_ROOT = Path(__file__).resolve().parents[2]

# Everything else under the repo root can end up in a Nuitka bundle.
_SKIPPED_TOP_LEVEL = frozenset({"tests", "frontend", "node_modules", "build", "dist", "docs"})
# Local environments and caches at any depth hold third-party code, not ours.
_SKIPPED_ANY_LEVEL = frozenset({"node_modules", "site-packages", "__pycache__", "venv", "env"})

_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _own_nodes(statements):
    """Walk statements without entering nested function or class bodies.

    A nested def's own return never passes through the enclosing finally, so
    the def is skipped whether it sits directly in the try or deeper.
    """
    stack = [node for node in statements if not isinstance(node, _NESTED_SCOPES)]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, _NESTED_SCOPES))


def _offending_lines(tree: ast.Module) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Try, ast.TryStar)) or not node.finalbody:
            continue
        guarded = node.body + node.handlers + node.orelse
        if (any(isinstance(n, ast.Return) for n in _own_nodes(guarded))
                and any(isinstance(n, ast.While) for n in _own_nodes(node.finalbody))):
            lines.append(node.lineno)
    return lines


_FINALLY_LINE = re.compile(r"^([ \t\f]*)finally\b", re.MULTILINE)
# Statement keywords that never start a line in the middle of an expression.
_STATEMENT = r"(?:(?:async +)?def|class|return|while|with|try|except|elif|raise|import|assert|del|pass|break|continue)\b"
# With one of these around, a line's indentation may not be what it looks like.
_HIDDEN_LAYOUT = re.compile(r"\"\"\"|'''|\\\n|[\t\f]")


def may_use_in_finally(source: str, keyword: str) -> bool:
    """Whether some ``finally`` block in ``source`` may contain ``keyword``.

    Text only, and wrong in one direction only: a "no" is certain, so the file
    need not be parsed. A block lasts at most until the first statement that is
    not indented deeper than its ``finally``; when strings or continuation
    lines could hide where that is, the answer is "maybe".
    """
    for match in _FINALLY_LINE.finditer(source):
        end = re.compile(rf"^ {{0,{len(match[1])}}}{_STATEMENT}", re.MULTILINE).search(source, match.end())
        block = source[match.start():end.start() if end else len(source)]
        if _HIDDEN_LAYOUT.search(block) or re.search(rf"(?<![A-Za-z_]){keyword}\b", block):
            return True
    return False


def _packaged_sources(root: Path = REPO_ROOT):
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).parts
        if parts[0] in _SKIPPED_TOP_LEVEL:
            continue
        dirs = parts[:-1]
        if any(part.startswith(".") or part in _SKIPPED_ANY_LEVEL for part in dirs):
            continue
        yield path


def test_detector_flags_the_frozen_build_shape():
    tree = ast.parse(
        "async def f():\n"
        "    try:\n"
        "        return 1\n"
        "    finally:\n"
        "        while busy():\n"
        "            await tick()\n"
    )
    assert _offending_lines(tree) == [2]


def test_detector_accepts_return_after_finally():
    tree = ast.parse(
        "async def f():\n"
        "    try:\n"
        "        result = 1\n"
        "    finally:\n"
        "        while busy():\n"
        "            await tick()\n"
        "    return result\n"
    )
    assert _offending_lines(tree) == []


def test_detector_ignores_return_inside_nested_def():
    tree = ast.parse(
        "def f():\n"
        "    try:\n"
        "        def helper():\n"
        "            return 1\n"
        "        class Box:\n"
        "            def get(self):\n"
        "                return 2\n"
        "        register(helper, Box)\n"
        "    finally:\n"
        "        while busy():\n"
        "            tick()\n"
    )
    assert _offending_lines(tree) == []


def test_text_check_never_rules_out_a_finally_that_uses_the_keyword():
    block = "def f():\n    try:\n        g()\n    finally:\n"
    for body in (
        "        while busy():\n            tick()\n",
        # Less indented than the finally, but still inside it.
        "        x = \"\"\"\nreturn home\n\"\"\"\n        while busy():\n            tick()\n",
        "        x = 'a\\\nreturn b'\n        while busy():\n            tick()\n",
        "        x = [\n  1,\n# return\n]\n        while busy():\n            tick()\n",
    ):
        assert may_use_in_finally(block + body, "while"), body
        ast.parse(block + body)
    tabbed = (block + "        while busy():\n            tick()\n").replace("    ", "\t")
    assert may_use_in_finally(tabbed, "while")
    assert not may_use_in_finally(block + "        done()\n    return 1\n\n\nwhile busy():\n    tick()\n", "while")


def test_packaged_sources_skip_local_environments(tmp_path):
    kept = ["launcher.py", "main_logic/worker.py", "plugin/plugins/demo/main.py"]
    dropped = [
        "venv/Lib/site.py", "env/lib/x.py", ".venv/Lib/y.py",
        "plugin/plugins/demo/.venv/Lib/z.py", "plugin/vendor/site-packages/pkg/a.py",
        "utils/__pycache__/b.py", "tests/unit/test_c.py",
    ]
    for rel in kept + dropped:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    found = sorted(p.relative_to(tmp_path).as_posix() for p in _packaged_sources(tmp_path))
    assert found == sorted(kept)


def test_repository_has_no_return_through_looping_finally():
    violations = []
    for path in _packaged_sources():
        source = read_source_file(path)
        if "return" not in source or not may_use_in_finally(source, "while"):
            continue
        try:
            tree = parse_source_file(path)
        except SyntaxError:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        violations.extend(f"{rel}:{line}" for line in _offending_lines(tree))
    assert not violations, (
        "return inside try whose finally has a while loop (Nuitka 4.3 returns None): "
        + ", ".join(violations)
    )
