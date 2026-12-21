"""Timing points in the product that the simulated clock does not reach.

The clock takeover (``sim_clock`` / ``sim_loop``) covers, without knowing the
call sites, everything that reads the wall clock through Python
(``datetime.now``, ``time.time``, ``date.today`` ...), ``time.monotonic``, and
every ``asyncio`` timer. New code that uses those needs nothing from nekobox.

What it cannot cover is code that reaches real time some other way. This
module finds those places by reading the source (``ast``, no import of the
product), and ``timing_registry.json`` records, for each file, how many there
are and why that is acceptable or how it is handled. The guard test
(``tests/unit/test_nekobox_timing_guard.py``) fails when the scan finds more
than the registry lists, so a new blind spot is looked at by a person before
it silently makes long simulated runs wrong.

Kinds reported:

- ``thread_sleep``     -- ``time.sleep``: a real wait, usually in a thread
- ``thread_timer``     -- ``threading.Timer`` / ``sched.scheduler`` / ``signal.alarm``
- ``real_cpu_clock``   -- ``time.perf_counter`` / ``process_time`` / ``thread_time``:
  fine for measuring how long something took, wrong as a cooldown
- ``blocking_timeout`` -- a non-awaited ``.wait(timeout)`` or a ``timeout=`` keyword on
  ``.get`` / ``.put`` / ``.join`` / ``.acquire`` / ``.result``: a thread-level wait in real time
- ``file_mtime``       -- reads or sets a file's modification time (stamped by
  the OS in real time)
- ``sql_clock``        -- SQL that asks the database for the current time

Update the registry after reviewing a change::

    uv run python -m tests.nekobox.clock.timing_inventory --write
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY_PATH = Path(__file__).with_name("timing_registry.json")

#: What a long memory run exercises: the memory package, the memory server,
#: and the main-server modules a text conversation and its session lifecycle
#: go through. Voice (ASR/TTS) modules are out of scope: speech is off.
SCAN_ROOTS: tuple[str, ...] = (
    "memory",
    "app/memory_server",
    "main_logic/cross_server.py",
    "main_logic/core/lifecycle.py",
    "main_logic/core/client_bootstrap.py",
    "main_logic/core/session_shutdown.py",
    "main_logic/core/session_lifecycle.py",
    "main_logic/core/manager.py",
    "main_logic/core/streaming.py",
    "main_logic/core/turn.py",
    "main_logic/core/reply_turn.py",
    "main_logic/core/greeting.py",
    "main_logic/core/proactive.py",
    "main_logic/core/proactive_context.py",
    "main_logic/core/proactive_stream.py",
    "main_logic/core/context_append.py",
    "main_logic/omni_offline_client",
    "main_logic/proactive_chat",
    "utils/file_utils.py",
    "utils/token_tracker",
    "utils/recent_file.py",
    "utils/logger_config.py",
    "utils/holiday_cache.py",
    "utils/frontend_utils.py",
)

KINDS: tuple[str, ...] = (
    "thread_sleep",
    "thread_timer",
    "real_cpu_clock",
    "blocking_timeout",
    "file_mtime",
    "sql_clock",
)

_TIMER_CALLS = frozenset({"threading.Timer", "sched.scheduler", "signal.alarm", "signal.setitimer"})
_TIMER_MODULES = frozenset(call.split(".", 1)[0] for call in _TIMER_CALLS)
_CPU_CLOCKS = frozenset({"perf_counter", "perf_counter_ns", "process_time", "process_time_ns", "thread_time", "thread_time_ns"})
_MTIME_FUNCTIONS = frozenset({"getmtime", "getctime", "getatime", "utime"})
_MTIME_ATTRIBUTES = frozenset({"st_mtime", "st_mtime_ns", "st_ctime", "st_ctime_ns", "st_atime", "st_atime_ns"})
_BLOCKING_METHODS = frozenset({"wait", "join", "acquire", "get", "put", "result"})
_SQL_CLOCK_MARKERS = ("current_timestamp", "datetime('now'", 'datetime("now"', "strftime('%s'", "julianday('now'", "unixepoch(")


def iter_source_files(repo_root: Path = REPO_ROOT, roots: tuple[str, ...] = SCAN_ROOTS) -> Iterator[Path]:
    for root in roots:
        path = repo_root / root
        if path.is_file():
            yield path
        elif path.is_dir():
            yield from sorted(item for item in path.rglob("*.py") if "__pycache__" not in item.parts)


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


class _Scanner(ast.NodeVisitor):
    def __init__(self) -> None:
        self.found: list[tuple[str, int, str]] = []
        self._awaited: set[int] = set()
        #: local names bound to the ``time`` module or to functions taken from it
        self._time_modules = {"time"}
        self._time_functions: dict[str, str] = {}
        #: local names bound to a module that has thread timers, and to what was taken from one
        self._timer_modules = {name: name for name in _TIMER_MODULES}
        self._timer_names: dict[str, str] = {}

    def _add(self, kind: str, node: ast.AST, detail: str) -> None:
        self.found.append((kind, getattr(node, "lineno", 0), detail))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "time":
                self._time_modules.add(alias.asname or "time")
            elif alias.name in _TIMER_MODULES:
                self._timer_modules[alias.asname or alias.name] = alias.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "time":
            for alias in node.names:
                self._time_functions[alias.asname or alias.name] = alias.name
        elif node.module in _TIMER_MODULES:
            for alias in node.names:
                self._timer_names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        self.generic_visit(node)

    def _timer_call(self, func: ast.AST, name: str) -> str:
        """The real dotted name when this call starts a thread timer, else ''.

        Sees through ``import threading as th`` and ``from threading import Timer``.
        """
        if isinstance(func, ast.Name):
            resolved = self._timer_names.get(func.id, "")
        else:
            head, _, rest = name.partition(".")
            resolved = f"{self._timer_modules[head]}.{rest}" if head in self._timer_modules and rest else ""
        return resolved if resolved in _TIMER_CALLS else ""

    def visit_Await(self, node: ast.Await) -> None:
        if isinstance(node.value, ast.Call):
            self._awaited.add(id(node.value))
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in _MTIME_ATTRIBUTES:
            self._add("file_mtime", node, node.attr)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            lowered = node.value.lower()
            if any(marker in lowered for marker in _SQL_CLOCK_MARKERS) and (
                "select" in lowered or "insert" in lowered or "update" in lowered or "default" in lowered
            ):
                self._add("sql_clock", node, "SQL reads the database clock")

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = _dotted(func)
        tail = name.rsplit(".", 1)[-1] if name else ""
        head = name.split(".", 1)[0] if name else ""
        from_time = (head in self._time_modules and name.count(".") == 1) or (
            isinstance(func, ast.Name) and func.id in self._time_functions
        )
        time_function = self._time_functions.get(tail, tail) if isinstance(func, ast.Name) else tail
        if from_time and time_function == "sleep":
            self._add("thread_sleep", node, name)
        elif from_time and time_function in _CPU_CLOCKS:
            self._add("real_cpu_clock", node, name)
        elif self._timer_call(func, name):
            self._add("thread_timer", node, self._timer_call(func, name))
        elif tail in _MTIME_FUNCTIONS and isinstance(func, ast.Attribute):
            self._add("file_mtime", node, name or tail)
        elif (
            isinstance(func, ast.Attribute)
            and func.attr in _BLOCKING_METHODS
            and id(node) not in self._awaited
            and not name.startswith("asyncio.")
        ):
            has_timeout_keyword = any(keyword.arg == "timeout" for keyword in node.keywords)
            # ``event.wait(5)``; ``.join(x)`` with one argument is almost always ``str.join``.
            positional_timeout = func.attr == "wait" and len(node.args) == 1
            if has_timeout_keyword or positional_timeout:
                self._add("blocking_timeout", node, f"{name or func.attr}(timeout)")
        self.generic_visit(node)


def scan_file(path: Path) -> list[tuple[str, int, str]]:
    try:
        tree = ast.parse(path.read_bytes().decode("utf-8-sig"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    scanner = _Scanner()
    # Mark awaited calls first: visiting order would otherwise see a call before its Await.
    for node in ast.walk(tree):
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
            scanner._awaited.add(id(node.value))
        elif (
            isinstance(node, ast.Call)
            and _dotted(node.func).startswith("asyncio.")
            and _dotted(node.func) != "asyncio.to_thread"
        ):
            # asyncio.wait_for(event.wait(), 5): the inner call makes a coroutine, it does not block here.
            # Not so for to_thread: its arguments are worked out in the calling
            # thread, so to_thread(consume, queue.get(timeout=60)) does block.
            for argument in node.args:
                if isinstance(argument, ast.Call):
                    scanner._awaited.add(id(argument))
    scanner.visit(tree)
    return scanner.found


def scan(repo_root: Path = REPO_ROOT, roots: tuple[str, ...] = SCAN_ROOTS) -> dict[str, dict[str, list[int]]]:
    """``{relative file: {kind: [line, ...]}}`` for every file with at least one finding."""
    result: dict[str, dict[str, list[int]]] = {}
    for path in iter_source_files(repo_root, roots):
        findings = scan_file(path)
        if not findings:
            continue
        relative = path.relative_to(repo_root).as_posix()
        per_kind: dict[str, list[int]] = {}
        for kind, line, _detail in findings:
            per_kind.setdefault(kind, []).append(line)
        result[relative] = {kind: sorted(lines) for kind, lines in sorted(per_kind.items())}
    return result


def load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    return json.loads(path.read_bytes().decode("utf-8"))


def compare(found: dict[str, dict[str, list[int]]], registry: dict[str, Any]) -> list[str]:
    """Findings the registry does not account for, one readable line each."""
    registered: dict[str, dict[str, Any]] = registry.get("files", {})
    problems: list[str] = []
    for file, kinds in sorted(found.items()):
        for kind, lines in kinds.items():
            entry = (registered.get(file) or {}).get(kind)
            allowed = int(entry.get("count", 0)) if isinstance(entry, dict) else 0
            if len(lines) > allowed:
                where = ", ".join(f"{file}:{line}" for line in lines)
                problems.append(f"{kind}: {len(lines)} found, {allowed} registered -> {where}")
    return problems


def build_registry(found: dict[str, dict[str, list[int]]], previous: dict[str, Any]) -> dict[str, Any]:
    """A registry matching ``found``, keeping the handling notes of entries that still exist."""
    old_files: dict[str, dict[str, Any]] = previous.get("files", {})
    files: dict[str, dict[str, Any]] = {}
    for file, kinds in sorted(found.items()):
        files[file] = {}
        for kind, lines in kinds.items():
            old = (old_files.get(file) or {}).get(kind) or {}
            files[file][kind] = {
                "count": len(lines),
                "handling": old.get("handling", "TODO: say why this is acceptable or how it is handled"),
            }
    return {
        "_readme": previous.get("_readme", ""),
        "kinds": previous.get("kinds", {}),
        "files": files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List timing points the simulated clock does not reach.")
    parser.add_argument("--write", action="store_true", help="rewrite timing_registry.json to match the source")
    args = parser.parse_args(argv)
    found = scan()
    registry = load_registry() if REGISTRY_PATH.exists() else {}
    if args.write:
        updated = build_registry(found, registry)
        REGISTRY_PATH.write_bytes((json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        todo = sum(1 for kinds in updated["files"].values() for entry in kinds.values() if entry["handling"].startswith("TODO"))
        print(f"wrote {REGISTRY_PATH} ({len(updated['files'])} files, {todo} entries still need a handling note)")
        return 0
    problems = compare(found, registry)
    for problem in problems:
        print(problem)
    print(f"{sum(len(lines) for kinds in found.values() for lines in kinds.values())} timing points in {len(found)} files; "
          f"{len(problems)} not covered by the registry")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
