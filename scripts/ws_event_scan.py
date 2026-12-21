"""Collect wire discriminators reaching application WebSocket send sites.

The def-use analysis follows mappings, serializers, aliases, local functions,
directly imported frame factories and display adapters.
Opaque external values are pass-throughs; a newly constructed frame with an
unresolved discriminator is an error. No application code is imported.
"""

from __future__ import annotations

import ast
import json
import operator
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterator


# Registry members whose Python name differs from their wire value. Every
# other member is named after its value in upper case. ASSISTANT_RESPONSE still
# sends the historical "gemini_response"; step 2 of that rename changes the
# value to "assistant_response" and removes this entry.
RENAMED_WIRE_MEMBERS = {"ASSISTANT_RESPONSE": "gemini_response"}


def wire_name(member: str) -> str:
    """Return the wire value of a registry member name."""
    return RENAMED_WIRE_MEMBERS.get(member, member.lower())


@dataclass(frozen=True)
class Event:
    protocol: str
    name: str | None
    line: int
    fields: frozenset[str] | None = None
    source: Path | None = None
    reference_only: bool = False


@dataclass(frozen=True)
class _ListBranch:
    statement: ast.If | ast.For | ast.While | ast.AsyncFor | ast.Try | ast.TryStar | ast.expr
    yes: list[_ListEdit]
    no: list[_ListEdit]
    outside: bool | None
    stops: tuple[ast.stmt | ast.expr, ...] = ()
    repetitions: int | None = 1
    iterable: ast.expr | None = None


@dataclass(frozen=True)
class _RowUpdate:
    statement: ast.AST
    patch: ast.expr
    certain: bool
    call: ast.Call | None = None
    default_key: str | None = None
    iteration: ast.For | None = None


@dataclass(frozen=True)
class _Invocation:
    statement: ast.Call
    edits: list[_ListEdit] = field(default_factory=list)
    arguments: frozenset[ast.expr] = frozenset()


# Bind both parameters and factory calls. Two calls to a parameterless
# function may return separate mutable lists from the same source location.
# Replays identify a loop's current row by integer index so that two
# snapshots of the same row still share field updates.
_Bindings = dict[ast.arg | ast.Call | ast.For, ast.expr | int]
_Mutation = ast.Call | ast.Dict | ast.Subscript | ast.AugAssign
_ListEdit = _Mutation | _ListBranch | _Invocation
_VALUE_COMPARISONS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
}
_LIST_METHODS = {"append", "clear", "extend", "insert", "pop", "remove", "reverse", "sort"}
_LIST_READERS = {
    "all", "any", "bool", "enumerate", "frozenset", "iter", "len", "list", "max", "min",
    "print", "repr", "reversed", "set", "sorted", "str", "tuple", "zip",
}
# A row has separate cutoffs for its construction and delivery. A factory's
# return can appear below its caller or be forwarded by a second helper.
_Selection = tuple[ast.expr, ast.expr | None, _Bindings | None, ast.expr | None]
_Arguments = tuple[tuple[ast.arg | ast.Call | ast.For, ast.expr | int], ...]
_Row = tuple[ast.expr, _Arguments]
_Slots = tuple[frozenset[_Row], ...]
# Merge alternatives by length and slot, not by path. None collects rows whose
# offsets are unknown. Retain those for iteration, never guess an index.
_Batches = dict[int | None, _Slots]
_SnapshotCache = dict[tuple[ast.AST, ast.AST, ast.AST | None, _Arguments], _Batches]
_MAX_BATCH_LENGTHS = 16
_MAX_BATCH_SLOTS = 256


def _slot(bindings: _Bindings | None, *items: ast.expr) -> frozenset[_Row]:
    # An extend can join rows returned by different calls of the same helper.
    args = tuple((bindings or {}).items())
    return frozenset((item, args) for item in items)


def _add_batch(result: _Batches, slots: _Slots, *, fixed: bool = True) -> None:
    width = len(slots)
    if not fixed or width > _MAX_BATCH_SLOTS or (width not in result and len(result) >= _MAX_BATCH_LENGTHS):
        result[None] = (frozenset().union(*result.get(None, ()), *slots),)
    elif width in result:
        result[width] = tuple(old | new for old, new in zip(result[width], slots))
    else:
        result[width] = slots


def _members(batches: _Batches, index: int | None = None) -> Iterator[_Row]:
    for width, slots in batches.items():
        if index is None:
            for slot in slots:
                yield from slot
        elif width is not None and -width <= index < width:
            yield from slots[index]


def _name(expr: ast.AST) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    if isinstance(expr, ast.Call) and _name(expr.func) == "getattr" and len(expr.args) > 1:
        return _string(expr.args[1]) or ""
    return ""


def _string(expr: ast.AST | None) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    return None


def _binding(expr: ast.AST) -> str:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute) and (owner := _binding(expr.value)):
        return owner + "." + expr.attr
    return ""


def _arg(call: ast.Call, index: int, *names: str) -> ast.expr | None:
    if index < len(call.args):
        return call.args[index]
    return next((kw.value for kw in call.keywords if kw.arg in names), None)


# Direct WebSocket boundaries and application ports that forward a frame.
_SINKS = {
    "send_json": 0, "send_text": 0, "send_turn_end": 0, "send_frame": 0,
    "_send_to_voice_owner": 0, "_send_to_socket_if_new": 1,
    "_broadcast_to_all_connected": 0, "_broadcast_payload": 0, "_post_display": 0,
}

# These keyword arguments carry frames independently of the positional payload.
_KEYWORD_FRAMES = {
    "send_turn_end": "desktop_payload",
    "_fail_closed_voice_route": "voice_owner_notice",
}

# These factories have callers in another module or feed a queue. Look only at
# their returned top-level envelopes, never nested plugin or message content.
_FACTORIES = {
    "card_frame", "closed_frame", "chat_blocks_frame", "_control_frame",
    "visit_line_payload", "visit_line_payload_from_record", "_audio_chunk_header",
    "build_credentials_message", "to_ws", "_stream_payload", "bind_replay_frames",
}

_MARKERS = tuple(name.encode() for name in (
    *_SINKS, *_KEYWORD_FRAMES, *_FACTORIES, ".send", "put_nowait", "_enqueue", "WsEventType",
))


def may_send(source: bytes) -> bool:
    """Avoid parsing unrelated backend modules in the full-tree CI check."""
    return any(marker in source for marker in _MARKERS)


_NamedFunction = ast.FunctionDef | ast.AsyncFunctionDef
_Function = _NamedFunction | ast.Lambda


def _main_dispatch_tests(endpoint: _NamedFunction) -> Iterator[ast.expr]:
    """Only an endpoint's dispatch branches prove a main action is handled.

    Early handlers finish the current frame. The remaining if/elif chain has
    a fallback for unknown actions. Nested read-only/superseded filters,
    ingress checks and logging must still be spell-checked, but cannot stand
    in for the active connection's handler.
    """
    for loop in ast.walk(endpoint):
        if not isinstance(loop, ast.While):
            continue
        for stmt in loop.body:
            if not isinstance(stmt, ast.If):
                continue
            branches = [stmt]
            while len(stmt.orelse) == 1 and isinstance(stmt.orelse[0], ast.If):
                stmt = stmt.orelse[0]
                branches.append(stmt)
            for branch in branches:
                if stmt.orelse or isinstance(branch.body[-1], (ast.Continue, ast.Return, ast.Break)):
                    yield branch.test


_Env = dict[str, list[ast.AST]]


@dataclass
class _Loop:
    may_skip: bool
    exits: list[_Env] = field(default_factory=list)
    resumes: list[_Env] = field(default_factory=list)
    stops: list[ast.stmt] = field(default_factory=list)


def _edit_position(edit: _ListEdit) -> tuple[int, int]:
    if isinstance(edit, _ListBranch):
        return edit.statement.lineno, edit.statement.col_offset
    # Arguments and right-hand sides read the previous state.
    node = edit.statement if isinstance(edit, _Invocation) else edit
    if isinstance(node, ast.Dict):
        node = node.values[0]
    return node.end_lineno, node.end_col_offset


def _ordered_edits(*histories: list[_ListEdit]) -> list[_ListEdit]:
    """One object can be passed under multiple names in the same call."""
    if len(histories) == 1:
        return histories[0]
    by_site = {}
    for history in histories:
        for edit in history:
            site = edit.statement if isinstance(edit, (_ListBranch, _Invocation)) else edit
            prior = by_site.get(site)
            if isinstance(edit, _ListBranch) and isinstance(prior, _ListBranch):
                edit = replace(edit, yes=_ordered_edits(prior.yes, edit.yes), no=_ordered_edits(prior.no, edit.no),
                               outside=edit.outside if prior.outside == edit.outside else None)
            elif isinstance(edit, _Invocation) and isinstance(prior, _Invocation):
                edit = replace(edit, arguments=prior.arguments | edit.arguments,
                               edits=_ordered_edits(prior.edits, edit.edits))
            by_site[site] = edit
    return sorted(by_site.values(), key=_edit_position)


@dataclass
class _BatchScope:
    """Edits recorded in this scope. Captured lists change only at calls."""

    edits: dict[ast.AST, list[_ListEdit]] = field(default_factory=lambda: defaultdict(list))
    offsets: list[dict[ast.AST, int]] = field(default_factory=list)
    assertion_stops: list[tuple[int, dict[ast.expr, _Env]]] = field(default_factory=list)

    def add(self, batch: ast.AST, edit: _ListEdit) -> None:
        history = self.edits[batch]
        if self.offsets:
            self.offsets[-1].setdefault(batch, len(history))
        if (history and isinstance(edit, _Invocation) and isinstance(history[-1], _Invocation)
                and history[-1].statement is edit.statement):
            history[-1:] = _ordered_edits(history[-1:], [edit])
        else:
            history.append(edit)

    def end_arm(self) -> dict[ast.AST, list[_ListEdit]]:
        changes = {}
        for batch, offset in self.offsets.pop().items():
            changes[batch] = self.edits[batch][offset:]
            del self.edits[batch][offset:]
        return changes


def _merge_batches(result: _Batches, other: _Batches) -> None:
    for width, slots in other.items():
        _add_batch(result, slots, fixed=width is not None)


def _concat(left: _Batches, right: _Batches) -> _Batches:
    result: _Batches = {}
    for width, slots in left.items():
        for added, values in right.items():
            _add_batch(result, slots + values, fixed=width is not None and added is not None)
    return result


class _Flow(ast.NodeVisitor):
    def __init__(self, path: Path, root: Path | None = None):
        self.path = path.as_posix()
        self.root = root
        self.imports: dict[ast.AST, tuple[str, ...]] = {}
        self.modules: dict[Path, _Flow] = {}
        self.env: _Env = {}
        self.sources: dict[ast.AST, list[ast.AST]] = {}
        self.updates: dict[ast.AST, list[ast.expr]] = defaultdict(list)
        self.pending_updates: dict[tuple[ast.For | ast.Subscript, _Function | None], list[_RowUpdate]] = defaultdict(list)
        self.row_updates: dict[tuple[ast.AST, _Arguments], list[_RowUpdate]] = defaultdict(list)
        self.scopes: dict[_Function | None, _BatchScope] = defaultdict(_BatchScope)
        self.owners: dict[ast.AST, _Function | None] = {}
        self.list_methods: dict[ast.Call, str] = {}
        self.conditional_calls: set[ast.Call] = set()
        self.effects: dict[_Function, dict[ast.AST, list[_ListEdit]]] = {}
        self.capture_names: dict[tuple[_Function, ast.AST], str] = {}
        self.free_extensions: dict[tuple[_Function, _Function | None], set[ast.Name]] = defaultdict(set)
        self.extension_inputs: dict[tuple[ast.Call, ast.Name], list[ast.AST]] = {}
        self.loops: list[_Loop | None] = []
        self.exit_finalizers: dict[ast.stmt | ast.expr, list[ast.Try | ast.TryStar]] = defaultdict(list)
        self.pending_finally: list[_Function | None] = []
        self.first_only: set[ast.For] = set()
        self.loop_values: dict[ast.AST, list[ast.AST]] = {}
        self.iterables: dict[ast.For, ast.expr] = {}
        self.captured: dict[ast.AST, _Function] = {}
        self.enclosing: dict[ast.Call, list[ast.For]] = defaultdict(list)
        self.callers: dict[_Function, list[ast.Call]] = defaultdict(list)
        self.functions: dict[str, list[_NamedFunction]] = defaultdict(list)
        self.returns: dict[_Function, list[ast.expr]] = defaultdict(list)
        self.arguments: dict[ast.Call, _Bindings] = defaultdict(dict)
        self.returned_lists: dict[ast.Call, ast.List | ast.arg] = {}
        self.coroutines: dict[ast.Call, ast.AsyncFunctionDef | None] = {}
        self.generators: set[_Function] = set()
        # True when the prefix is still pending on every continuing path.
        self.pending_generators: dict[ast.Call, bool] = {}
        self.shared_consumers: dict[ast.Call, ast.Call] = {}
        self.class_names: set[str] = set()
        self.class_parent: _Env | None = None
        self.unbound: list[ast.Name] = []
        self.function: _Function | None = None
        self.calls: list[ast.Call] = []
        self.comparisons: list[tuple[str, ast.Compare]] = []

    def visit_FunctionDef(self, node: _Function) -> None:
        self._visit_defaults(node.args)
        # Even an unreachable yield makes this function lazy. Nested bodies
        # belong to their own scope and are checked when we visit them.
        pending_nodes = [node.body] if isinstance(node, ast.Lambda) else list(node.body)
        while pending_nodes:
            part = pending_nodes.pop()
            if isinstance(part, (ast.Yield, ast.YieldFrom)):
                self.generators.add(node)
                break
            if not isinstance(part, (_Function, ast.ClassDef)):
                pending_nodes.extend(ast.iter_child_nodes(part))
        if not isinstance(node, ast.Lambda):
            self.functions[node.name].append(node)
        outer, self.function = self.function, node
        # Defaults see the class namespace, but methods close over its parent.
        local, parent = self.env, self.class_parent
        env = local if parent is None else parent
        self.env, self.class_parent = env.copy(), None
        pending = len(self.unbound)
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            self.owners[arg] = node
            self.env[arg.arg] = [arg]
        loops, self.loops = self.loops, []
        if isinstance(node, ast.Lambda):
            self.visit(node.body)
            self.returns[node].append(node.body)
        else:
            self._suite(node.body)
        self.loops = loops
        # A closure can refer to an outer payload assigned after its definition.
        for reference in self.unbound[pending:]:
            if reference.id in self.env:
                self.sources.setdefault(reference, self.env[reference.id])
        self.effects[node] = {obj: edits for obj, edits in self.scopes[node].edits.items()
                              if self.owners.get(obj) is not node}
        # Only a free extension source follows a rebinding in the defining scope.
        for edits in self.scopes[node].edits.values():
            for edit in edits:
                if isinstance(edit, ast.Call) and self.list_methods.get(edit) == "extend" and edit.args:
                    source = edit.args[0]
                elif isinstance(edit, ast.AugAssign) and isinstance(edit.op, ast.Add):
                    source = edit.value
                else:
                    continue
                if isinstance(source, ast.Name) and source.id in env and self.sources.get(source) is env[source.id]:
                    self.free_extensions[node, outer].add(source)
        # A closure reads a name, not the object held when it was defined.
        # Retain a name only for direct mutations of one free list variable.
        for batch, edits in self.effects[node].items():
            if not isinstance(batch, ast.List) or self.owners.get(batch) is not outer:
                continue
            names = {e.func.value.id if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute)
                     and isinstance(e.func.value, ast.Name) else None for e in edits}
            if len(names) == 1 and (name := names.pop()) and env.get(name) == [batch] and self.env.get(name) is env[name]:
                self.capture_names[node, batch] = name
        self.env, self.class_parent, self.function = local, parent, outer

    visit_AsyncFunctionDef = visit_FunctionDef

    visit_Lambda = visit_FunctionDef

    def visit_Return(self, node: ast.Return) -> None:
        if self.function and node.value:
            self.returns[self.function].append(node.value)
            self.visit(node.value)

    def _suite(self, statements: list[ast.stmt]) -> bool:
        """Stop when this path leaves the iteration or function."""
        for stmt in statements:
            if isinstance(stmt, (ast.Break, ast.Continue)):
                if self.loops and (loop := self.loops[-1]):
                    paths = loop.exits if isinstance(stmt, ast.Break) else loop.resumes
                    paths.append(self.env.copy())
                    loop.stops.append(stmt)
                return False
            if self.visit(stmt) is False or isinstance(stmt, ast.Return):
                return False
        return True

    def visit_While(self, node: ast.While | ast.AsyncFor) -> bool:
        # The body may run zero times, but only a break skips the else arm.
        self.visit(node.test if isinstance(node, ast.While) else node.iter)
        if isinstance(node, ast.While) and isinstance(node.test, ast.Constant) and not node.test.value:
            return self._suite(node.orelse)
        before = self.env.copy()
        loop = _Loop(may_skip=True)
        self.loops.append(loop)
        edits, exhausted = self._branch_edits(node.body)
        self.loops.pop()
        normal = [before, *loop.resumes]
        if exhausted:
            normal.append(self.env)
        branches = {}
        for batch, changes in edits.items():
            branches[batch] = _ListBranch(node, changes, [], None, tuple(loop.stops), repetitions=None)
            self._record_list_edit(batch, branches[batch])
        return self._finish_loop(node, loop, normal, branches)

    visit_AsyncFor = visit_While

    def visit_Try(self, node: ast.Try | ast.TryStar) -> bool:
        loop = self.loops[-1] if self.loops and node.finalbody else None
        if loop:
            exits, resumes = len(loop.exits), len(loop.resumes)
        if node.finalbody:
            self.pending_finally.append(self.function)
            returned = self.returns[self.function] if self.function else []
            start = len(returned)
        exited: list[_Env] = []
        normal = self._try_paths(node, exited)
        if node.finalbody:
            self.pending_finally.pop()
            # Return selects the object now. The caller sees its contents
            # after the enclosing finalizers, just as on break or continue.
            for value in returned[start:]:
                self.exit_finalizers[value].append(node)
        else:
            return normal
        pending = []
        if loop:
            end_exits, end_resumes = len(loop.exits), len(loop.resumes)
            pending = loop.exits[exits:] + loop.resumes[resumes:]
        if not pending and not exited:
            return self._suite(node.finalbody) and normal

        # A returning arm reaches finally, but never the following statement.
        # Only finalizer writes flow back to the continuing and loop paths.
        current = self.env
        incoming = self._join_paths([current, *pending, *exited])
        self.env = incoming.copy()
        if not self._suite(node.finalbody):
            # A new transfer in finally replaces the interrupted transfers.
            if loop:
                del loop.exits[exits:end_exits]
                del loop.resumes[resumes:end_resumes]
                del loop.stops[exits + resumes:end_exits + end_resumes]
            return False
        # List edits use a separate history. The exit skips the rest of the
        # loop body, but still runs every enclosing finally suite.
        if loop:
            for stop in loop.stops[exits + resumes:end_exits + end_resumes]:
                self.exit_finalizers[stop].append(node)
        changed = {k: v for k, v in self.env.items() if v != incoming.get(k)}
        for path in [current, *pending]:
            path.update(changed)
            for key in incoming.keys() - self.env.keys():
                path.pop(key, None)
        self.env = current
        return normal

    def _try_paths(self, node: ast.Try | ast.TryStar, exited: list[_Env]) -> bool:
        if not node.handlers:
            if len(node.body) == 1:
                return self._suite(node.body)
            # Group only this suite's edits without making a write on the
            # normal path conditional merely because there is a finally.
            histories = self.scopes[self.function].edits
            offsets = {batch: len(edits) for batch, edits in histories.items()}
            normal = self._suite(node.body)
            stops = tuple(node.body[1:])
            for batch, edits in histories.items():
                start = offsets.get(batch, 0)
                if len(edits) > start:
                    edits[start:] = [_ListBranch(node, edits[start:], [], True, stops)]
            return normal

        # A handler may be reached before the first edit, or after a prefix.
        before = self.env.copy()
        scope = self.scopes[self.function]
        messages: dict[ast.expr, _Env] = {}
        scope.assertion_stops.append((node.handlers[0].lineno, messages))
        edits, normal = self._branch_edits(node.body + node.orelse)
        scope.assertion_stops.pop()
        incoming = self._join_paths([before, self.env, *messages.values()])
        paths = []
        (paths if normal else exited).append(self.env)
        # Make interrupted prefixes visible before a handler can prune its
        # loops. Reuse this history in the final join, without replaying it twice.
        scope.offsets.append({})
        stops = (*node.body[1:], *messages)
        if stops:
            for batch, body in edits.items():
                self._record_list_edit(batch, _ListBranch(node, body, [], False, stops))
        handlers = []
        for handler in node.handlers:
            self.env = incoming.copy()
            changes, alive = self._branch_edits(handler.body)
            handlers.append(changes)
            (paths if alive else exited).append(self.env)
        prefixes = scope.end_arm()
        self.env = self._join_paths(paths or [incoming, *exited])
        for batch in set(edits).union(*handlers):
            body = edits.get(batch, [])
            failed = handlers[0].get(batch, [])
            for alternative in handlers[1:]:
                failed = [_ListBranch(node, failed, alternative.get(batch, []), None)]
            self._record_list_edit(batch, _ListBranch(node, body, prefixes.get(batch, []) + failed, None))
        return bool(paths)

    visit_TryStar = visit_Try

    def visit_List(self, node: ast.List) -> None:
        self.owners[node] = self.function
        self.generic_visit(node)

    def _capture(self, node: ast.For | ast.Subscript, sequence: ast.expr) -> bool:
        self.owners[node] = self.function
        # A list owned by an enclosing scope can change before this function
        # runs. Resolve its contents at the calls, not at the definition.
        if self.function and any(
            isinstance(source, ast.List) and self.owners.get(source) is not self.function
            for source in self.origins(sequence)
        ):
            self.captured[node] = self.function
            return True
        return False

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self.generic_visit(node)
        if isinstance(node.ctx, ast.Load):
            self._capture(node, node.value)

    def _bind_unpacked_aliases(self, target: ast.expr, batches: _Batches) -> None:
        """Keep a shared alias only where every fixed row supplies the same object."""
        if (not isinstance(target, (ast.Tuple, ast.List)) or None in batches
                or not all(isinstance(name, ast.Name) for name in target.elts)):
            return
        rows = {row for item, _ in _members(batches) for row in self.origins(item)}
        if not rows or any(not isinstance(row, ast.Tuple) or len(row.elts) != len(target.elts)
                           or any(isinstance(part, ast.Starred) for part in row.elts) for row in rows):
            return
        for index, name in enumerate(target.elts):
            column = {obj for row in rows for obj in self.origins(row.elts[index])}
            self.env[name.id] = list(column) if len(column) == 1 else [name]

    def visit_For(self, node: ast.For) -> bool:
        self.visit(node.iter)
        target, sequence = node.target, node.iter
        if (isinstance(target, (ast.List, ast.Tuple)) and len(target.elts) == 2
                and isinstance(sequence, ast.Call) and _name(sequence.func) == "enumerate" and sequence.args):
            target, sequence = target.elts[1], sequence.args[0]
        name = _binding(target)
        before = self.env.copy()
        captured = self._capture(node, sequence)
        batches = self._literal_batches(sequence, node) if not captured else {}
        may_skip = not batches or 0 in batches or None in batches
        loop = _Loop(may_skip)
        branches = {}
        exhausted = True
        if batches.keys() != {0}:
            self.iterables[node] = sequence
            if name:
                self.env[name] = [node]
            else:
                self._bind_unpacked_aliases(target, batches)
            start = len(self.calls)
            self.loops.append(loop)
            edits, exhausted = self._branch_edits(node.body)
            self.loops.pop()
            if loop.resumes:
                self.env = self._join_paths([self.env, *loop.resumes] if exhausted else loop.resumes)
                exhausted = True
            count = next(iter(batches)) if len(batches) == 1 else None
            if loop.stops and count != 1:
                count = None if exhausted else 1
            side = True if not may_skip else None if exhausted else False
            for batch, changes in edits.items():
                branches[batch] = _ListBranch(node, changes, [], side, tuple(loop.stops), count)
                self._record_list_edit(batch, branches[batch])
            if captured or None in batches:
                for call in self.calls[start:]:
                    self.enclosing[call].append(node)
            if not exhausted:
                self.first_only.add(node)
            if name and exhausted:
                # Only exhaustion ends on the last row. A break keeps the
                # environment at that exact exit, including non-target names.
                slot = ast.copy_location(ast.Subscript(
                    value=sequence, slice=ast.Constant(-1), ctx=ast.Load(),
                ), node)
                self.owners[slot] = self.function
                if captured:
                    self.captured[slot] = self.captured[node]
                # Change surviving bindings only. Earlier reads in the body
                # already point to the original iteration, not the last slot.
                for key, values in self.env.items():
                    if key == name or (not loop.resumes and values != before.get(key)):
                        self.env[key] = [slot if list(self.origins(v)) == [node] else v for v in values]

        normal = [self.env] if exhausted else []
        if may_skip:
            normal.append(before)
        alive = self._finish_loop(node, loop, normal, branches)
        # Check each complete envelope separately, without borrowing a key
        # from another exit. Keep other aliases visible for list selections.
        for key, choices in self.env.items():
            if len(choices) > 1 and (key == name or all(isinstance(x, ast.Dict) for x in choices)):
                marker = ast.copy_location(ast.Name(id=key, ctx=ast.Load()), node)
                self.loop_values[marker] = choices
                self.env[key] = [marker]
        return alive

    def _finish_loop(self, node, loop: _Loop, normal: list[_Env], branches: dict[ast.AST, _ListBranch]) -> bool:
        self.env = self._join_paths(normal)
        if not loop.exits:
            return bool(normal) and self._suite(node.orelse)
        if normal and node.orelse:
            # Exhaustion and zero iterations run else. A break cuts off the
            # same history before both the body suffix and the else arm.
            trailing, alive = self._branch_edits(node.orelse)
            if not alive:
                self.env = {}
            for batch, changes in trailing.items():
                if batch in branches:
                    branches[batch].yes.extend(changes)
                    branches[batch].no.extend(changes)
                else:
                    self._record_list_edit(batch, _ListBranch(node, changes, [], None))
        self.env = self._join_paths([self.env, *loop.exits])
        return True

    @staticmethod
    def _join_paths(paths: list[_Env]) -> _Env:
        if len(paths) == 1:
            return paths[0]
        merged: _Env = {}
        for path in paths:
            for name, values in path.items():
                merged[name] = list(dict.fromkeys([*merged.get(name, []), *values]))
        return merged

    def _record_list_edit(self, batch: ast.AST, edit: _ListEdit) -> None:
        if (isinstance(batch, (ast.List, ast.Call, ast.arg))
                or (isinstance(batch, ast.Tuple) and isinstance(edit, _ListBranch))):
            self.scopes[self.function].add(batch, edit)

    def _branch_edits(self, statements: list[ast.stmt]) -> tuple[dict[ast.AST, list[_ListEdit]], bool]:
        scope = self.scopes[self.function]
        scope.offsets.append({})
        falls_through = self._suite(statements)
        return scope.end_arm(), falls_through

    def visit_Match(self, node: ast.Match) -> bool:
        self.visit(node.subject)

        def always_matches(case: ast.match_case) -> bool:
            pattern = case.pattern
            if isinstance(pattern, ast.MatchSingleton) and isinstance(node.subject, ast.Constant):
                return pattern.value is node.subject.value
            return isinstance(pattern, ast.MatchAs) and pattern.pattern is None

        def optional_guard(guard: ast.expr, *, widen: bool = False) -> ast.If:
            branch = ast.If(test=ast.Constant(None), body=[ast.Expr(value=guard)], orelse=[])
            branch._widen_list_edits = widen
            return ast.copy_location(branch, guard)

        arms = []
        guards = []
        overflow = []
        leading = []
        for case in node.cases:
            # A failed guard can affect later cases. Keep a single shared
            # suffix and bound consecutive splits like other short histories.
            if case.guard and len(guards) < _MAX_BATCH_LENGTHS:
                guards.append((arms, case))
                arms = []
                continue
            if case.guard:
                # Past the split budget, merge each guard once before the
                # remaining bodies. A failed guard can precede any later arm.
                if not overflow:
                    leading, arms = arms, []
                overflow.append(optional_guard(case.guard, widen=True))
            arms.append(case.body)
        last = node.cases[-1]
        if last.guard or not always_matches(last):
            arms.append([])

        def alternatives(paths: list[list[ast.stmt]]) -> list[ast.stmt]:
            # Pairwise joins keep even a large flat dispatch shallow. Preserve
            # each arm's span so a read within it sees only its own writes.
            if len(paths) == 1:
                return paths[0]
            mid = len(paths) // 2
            yes, no = alternatives(paths[:mid]), alternatives(paths[mid:])
            branch = ast.copy_location(ast.If(test=ast.Constant(None), body=yes, orelse=no), yes[0])
            end = (no or yes)[-1]
            branch.end_lineno, branch.end_col_offset = end.end_lineno, end.end_col_offset
            return [branch]

        remaining = alternatives(arms)
        if overflow:
            remaining = alternatives([*leading, [*overflow, *remaining]])
        for prefix, case in reversed(guards):
            branch = ast.copy_location(ast.If(test=case.guard, body=case.body, orelse=remaining), case.guard)
            branch.end_lineno, branch.end_col_offset = node.end_lineno, node.end_col_offset
            path = [branch]
            if not always_matches(case):
                # The pattern may skip the guard. Join its edits with the
                # incoming state before splitting the mutually exclusive bodies.
                branch.test = ast.Constant(None)
                path.insert(0, optional_guard(case.guard))
            remaining = alternatives([*prefix, path])
        return self._suite(remaining)

    def visit_If(self, node: ast.If) -> bool:
        self.visit(node.test)
        before = self.env.copy()
        pending = self.pending_generators.copy()
        yes_edits, yes_alive = self._branch_edits(node.body)
        yes, self.env = self.env, before
        yes_pending, self.pending_generators = self.pending_generators, pending
        no_edits, no_alive = self._branch_edits(node.orelse)
        # A pending finally can still read a returning arm's writes.
        single_exit = yes_alive != no_alive and self.function not in self.pending_finally
        batches = yes_edits.keys() | no_edits.keys()
        exclusive = {}
        if batches and yes != self.env:
            # Resolve each binding at most once per arm, even for many edits.
            def kept(env):
                return {root for values in env.values() for value in values
                        for root in self.origins(value) if root in batches}

            left, right = kept(yes), kept(self.env)
            # A batch still aliased on both arms has no preferred path.
            exclusive = {batch: batch in left for batch in left ^ right}
        for batch in batches:
            outside = exclusive.get(batch)
            # Local reads past the branch see only the continuing arm. Reads
            # inside it (including break/continue cutoffs) select their own
            # arm. Callers may observe writes to a parameter or captured list.
            if single_exit and not isinstance(batch, ast.arg) and self.owners.get(batch) is self.function:
                outside = yes_alive
            repetitions = None if getattr(node, "_widen_list_edits", False) else 1
            self._record_list_edit(batch, _ListBranch(node, yes_edits.get(batch, []),
                                                      no_edits.get(batch, []), outside, repetitions=repetitions))
        if not no_alive:
            self.env = yes
            self.pending_generators = yes_pending
        elif yes_alive:
            if yes_pending != self.pending_generators:
                self.pending_generators = {
                    call: yes_pending.get(call, False) and self.pending_generators.get(call, False)
                    for call in yes_pending.keys() | self.pending_generators.keys()
                }
            for name, values in yes.items():
                self.env[name] = list(dict.fromkeys([*values, *self.env.get(name, [])]))
        return yes_alive or no_alive

    def _expr_paths(self, node: ast.expr, first: ast.expr, other: ast.expr | None = None) -> None:
        """An omitted alternative leaves the incoming list unchanged."""
        before = self.env.copy()
        yes, _ = self._branch_edits([ast.Expr(value=first)])
        taken, self.env = self.env, before
        no = {}
        if other is not None:
            no, _ = self._branch_edits([ast.Expr(value=other)])
        if taken != self.env:
            self.env = self._join_paths([taken, self.env])
        for batch in yes.keys() | no.keys():
            self._record_list_edit(batch, _ListBranch(node, yes.get(batch, []), no.get(batch, []), None))

    def _visit_expr(self, node: ast.expr, optional: bool = False) -> bool | None:
        """Record effects and prune only when the truth value is known."""
        if optional:
            self._expr_paths(node, node)
        else:
            self.visit(node)
        while isinstance(node, ast.BoolOp) and node in self.sources:
            node = self.sources[node][0]
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LIST_METHODS and node.func.attr != "pop"):
            # Do not infer the return value of a same-named custom method.
            receivers = list(self.origins(node.func.value))
            if receivers and all(isinstance(item, ast.List) for item in receivers):
                return False
        if isinstance(node, ast.Constant):
            return bool(node.value)
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            if not node.elts or any(not isinstance(elt, ast.Starred) for elt in node.elts):
                return bool(node.elts)
        if isinstance(node, ast.Dict) and (not node.keys or any(key is not None for key in node.keys)):
            return bool(node.keys)
        return None

    def visit_Assert(self, node: ast.Assert) -> None:
        # Only a failed assertion evaluates its message. Keep reads and sends
        # inside the expression without applying its edits to the normal path.
        if self._visit_expr(node.test) is not True and node.msg is not None:
            before = self.env.copy()
            failed, _ = self._branch_edits([ast.Expr(value=node.msg)])
            # Keep only the bindings changed by the failed message. An
            # assertion in the else suite belongs to an enclosing try.
            if failed or self.env != before:
                for boundary, messages in reversed(self.scopes[self.function].assertion_stops):
                    if node.lineno < boundary:
                        messages[node.msg] = {k: v for k, v in self.env.items() if v != before.get(k)}
                        break
            self.env = before
            for batch, changes in failed.items():
                self._record_list_edit(batch, _ListBranch(node.msg, changes, [], False))

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        optional = False
        stop_on = isinstance(node.op, ast.Or)  # "or" stops on true, "and" on false.
        for value in node.values:
            truth = self._visit_expr(value, optional)
            if truth is stop_on or value is node.values[-1]:
                if not optional:
                    self.sources[node] = [value]
                break
            optional = optional or truth is None

    def visit_IfExp(self, node: ast.IfExp) -> None:
        truth = self._visit_expr(node.test)
        if truth is None:
            self._expr_paths(node, node.body, node.orelse)
        else:
            selected = node.body if truth else node.orelse
            self.sources[node] = [selected]
            self.visit(selected)

    def visit_GeneratorExp(self, node: ast.GeneratorExp | ast.ListComp | ast.SetComp | ast.DictComp) -> None:
        # Iterables and filters are evaluated left to right. A generator
        # evaluates only its first iterable on creation.
        optional = False
        shadowed = {}
        repeats = []
        scope = self.scopes[self.function]
        try:
            for generator in node.generators:
                sequence, target = generator.iter, generator.target
                truth = self._visit_expr(sequence, optional)
                loop = ast.copy_location(ast.For(target=target, iter=sequence, body=[], orelse=[]), node)
                # A captured batch or one revisited by an outer loop can
                # change before delivery. Use the completed history in collect.
                revisited = bool(self.loops) and not isinstance(sequence, (ast.Tuple, ast.List))
                deferred = self._capture(loop, sequence) or revisited
                batches = {} if deferred else self._literal_batches(sequence, sequence)
                count = next(iter(batches)) if len(batches) == 1 else None
                if truth is False or count == 0:
                    return
                # Record an empty iterable as one skipped loop around all its edits.
                optional = optional or isinstance(node, ast.GeneratorExp)
                # Bind only after reading the iterable. A single known member
                # may itself be the outer list whose name is being shadowed.
                for item in ast.walk(target):
                    if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                        shadowed.setdefault(item.id, self.env.get(item.id))
                        self.env[item.id] = [item]
                if count == 1 and len(batches[1][0]) == 1:
                    self._bind(target, next(iter(batches[1][0]))[0])
                elif count != 1:
                    # Share ordinary for's bounded edit replay and per-row selection.
                    self.iterables[loop] = sequence
                    if isinstance(target, ast.Name):
                        self.env[target.id] = [loop]
                    else:
                        self._bind_unpacked_aliases(target, batches)
                    may_skip = optional or (truth is None and count is None)
                    self.loops.append(_Loop(may_skip=may_skip))
                    scope.offsets.append({})
                    repeats.append((loop, count, may_skip, len(self.calls) if deferred else None))
                for guard in generator.ifs:
                    truth = self._visit_expr(guard, optional)
                    if truth is False:
                        return
                    optional = optional or truth is None
            for value in ((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)):
                self._visit_expr(value, optional)
        finally:
            for loop, count, may_skip, start in reversed(repeats):
                self.loops.pop()
                # An unknown outer loop can have later iterations beyond the replayed prefix.
                iterable = None
                if start is not None and all(outer and not outer.may_skip for outer in self.loops):
                    iterable = loop.iter
                    for call in self.calls[start:]:
                        self.enclosing[call].append(loop)
                for batch, changes in scope.end_arm().items():
                    self._record_list_edit(batch, _ListBranch(loop, changes, [], None if may_skip else True,
                                                              repetitions=count, iterable=iterable))
            for name, original in shadowed.items():
                if original is None:
                    self.env.pop(name, None)
                else:
                    self.env[name] = original

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            if node.id in self.env:
                self.sources[node] = self.env[node.id]
            elif self.function:
                self.unbound.append(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.visit(node.value)
        if isinstance(node.ctx, ast.Load) and (symbol := _binding(node)) in self.env:
            self.sources[node] = self.env[symbol]

    def visit_With(self, node: ast.With | ast.AsyncWith) -> bool:
        for item in node.items:
            self.visit(item)
        # A return expression may raise before control leaves the function.
        # contextlib.suppress can then resume execution after the with block.
        return self._suite(node.body) or any(
            isinstance(item.context_expr, ast.Call) and _name(item.context_expr.func) == "suppress"
            for item in node.items
        )

    visit_AsyncWith = visit_With

    def visit_withitem(self, node: ast.withitem) -> None:
        self.visit(node.context_expr)
        if node.optional_vars:
            self._bind(node.optional_vars, node.context_expr)

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            parts = tuple(item.name.split("."))
            local = item.asname or parts[0]
            symbol = ast.Name(id=local, lineno=node.lineno)
            self.imports[symbol] = parts if item.asname else parts[:1]
            self.env[local] = [symbol]

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        parent = Path(self.path).parts[:-node.level] if node.level else ()
        module = tuple(node.module.split(".")) if node.module else ()
        for item in node.names:
            symbol = ast.Name(id=item.name, lineno=node.lineno)
            self.imports[symbol] = (*parent, *module, item.name)
            self.env[item.asname or item.name] = [symbol]

    def _imported(self, node: ast.AST) -> Iterator[tuple[Path, _Flow, ast.expr]]:
        """Follow one import edge to a module constant or builder return.

        Keep this lazy and bounded: inspect only values that actually reach a
        send. Nested imports and dynamic module attributes stay opaque.
        """
        if not self.root:
            return
        called = isinstance(node, ast.Call)
        for target in self.origins(node.func if called else node):
            tail = []
            while isinstance(target, ast.Attribute):
                tail.append(target.attr)
                target = target.value
            for head in self.origins(target):
                if head not in self.imports:
                    continue
                *module, member = (*self.imports[head], *reversed(tail))
                if not module:
                    continue
                relative = Path(*module).with_suffix(".py")
                if relative not in self.modules:
                    path = self.root / relative
                    if not path.is_file():
                        continue
                    flow = _Flow(relative)
                    flow.visit(ast.parse(path.read_bytes(), filename=str(relative)))
                    flow.link_calls()
                    self.modules[relative] = flow
                flow = self.modules[relative]
                if called:
                    for fn in flow.functions.get(member, ()):
                        for expr in flow.returns[fn]:
                            yield relative, flow, expr
                else:
                    for expr in flow.env.get(member, ()):
                        yield relative, flow, expr

    def _bind(self, target: ast.expr, value: ast.expr) -> None:
        if symbol := _binding(target):
            self.env[symbol] = [value]
        elif isinstance(target, ast.Subscript):
            self.visit(target.value)
            self.visit(target.slice)
            patch = ast.copy_location(ast.Dict(keys=[target.slice], values=[value]), target)
            receivers = list(self.origins(target.value))
            for origin in receivers:
                self._record_list_edit(origin, patch)
                if not isinstance(origin, ast.List):
                    self._record_update(origin, [patch], value, single=len(receivers) == 1)
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
            for part, source in zip(target.elts, value.elts):
                self._bind(part, source)
        elif (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, ast.Name)
              and all(isinstance(part, ast.Name) for part in target.elts)):
            sources = list(self.origins(value))
            if len(sources) != 1 or not isinstance(holder := sources[0], (ast.Tuple, ast.List)):
                return
            # Unpack at this read, before later slot replacements. A captured
            # name may have changed by the time its helper actually runs.
            if self.function and holder.lineno < self.function.lineno:
                return
            batches = self._list_snapshot(holder, value, None)
            if batches.keys() == {len(target.elts)}:
                for index, (part, slot) in enumerate(zip(target.elts, batches[len(target.elts)])):
                    origins = [
                        obj for item, args in slot for obj in self.origins(item, bindings=dict(args))
                    ]
                    # Route mapping writes through the same call-site tracking
                    # as alias = holder[index]. Lists keep their object identity.
                    if len(origins) == 1 and isinstance(origins[0], ast.Dict):
                        selection = ast.copy_location(ast.Subscript(
                            value=value, slice=ast.Constant(index), ctx=ast.Load(),
                        ), value)
                        self.owners[selection] = self.function
                        origins = [selection]
                    self.env[part.id] = origins

    def visit_Delete(self, node: ast.Delete) -> None:
        self.generic_visit(node)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.env.pop(target.id, None)
            elif isinstance(target, ast.Subscript):
                for origin in self.origins(target.value):
                    self._record_list_edit(origin, target)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self._bind(target, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value:
            self.visit(node.value)
            self._bind(node.target, node.value)

    visit_NamedExpr = visit_AnnAssign

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.op, (ast.Add, ast.Mult)):
            self.owners[node] = self.function
            # In-place arithmetic reads its receiver before evaluating the RHS.
            symbol = _binding(node.target)
            if isinstance(node.target, ast.Subscript):
                self.visit(node.target)
                self._capture(node.target, node.target.value)
                targets = (node.target,)
            else:
                targets = self.env.get(symbol, ())
            origins = list(dict.fromkeys(obj for target in targets for obj in self._list_receivers(target)))
            self.visit(node.value)
            for origin in origins:
                if not isinstance(origin, ast.Tuple):
                    self._record_list_edit(origin, node if len(origins) == 1 else _ListBranch(node.target, [node], [], None))
            if symbol and isinstance(node.op, ast.Add) and any(isinstance(obj, ast.Tuple) for obj in origins):
                # Tuple += rebinds the name. Spread the original objects so
                # aliases keep their previous contents, including for t += t.
                def unpack(expr):
                    if (isinstance(expr, ast.Tuple) and expr not in self.owners
                            and len(expr.elts) <= _MAX_BATCH_SLOTS // 2):
                        return expr.elts
                    return [ast.copy_location(ast.Starred(value=expr, ctx=ast.Load()), node)]

                def concatenate(left):
                    if self.loops:
                        # Replay this arm's concatenations together on a new
                        # tuple. The previous object still belongs to its aliases.
                        scope = self.scopes[self.function]
                        prior = scope.edits[left] if left in scope.offsets[-1] else ()
                        initial = left.elts if prior else unpack(left)
                        batch = ast.copy_location(ast.Tuple(elts=initial, ctx=ast.Load()), left)
                        self.owners[batch] = self.function
                        for edit in (*prior, node):
                            scope.add(batch, edit)
                        return batch
                    return ast.copy_location(ast.Tuple(elts=unpack(left) + unpack(node.value), ctx=ast.Load()), node)

                self.env[symbol] = [concatenate(obj) if isinstance(obj, ast.Tuple) else obj for obj in origins]
        elif isinstance(node.op, ast.BitOr) and isinstance(node.target, ast.Name):
            self.visit(node.value)
            for original in self.env.get(node.target.id, []):
                for origin in self.origins(original):
                    self.updates[origin].append(node.value)

    def visit_Compare(self, node: ast.Compare) -> None:
        self.comparisons.append((getattr(self.function, "name", ""), node))
        # Only a chain can short-circuit. Visit each middle operand once.
        left = node.left
        self.visit(left)
        optional = False
        for i, right in enumerate(node.comparators):
            self._visit_expr(right, optional)
            if i + 1 == len(node.comparators):
                break
            compare = _VALUE_COMPARISONS.get(type(node.ops[i]))
            if compare and isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
                try:
                    if not compare(left.value, right.value):
                        break
                except TypeError:
                    break  # Incompatible literals raise before the next operand.
            else:
                optional = True
            left = right

    def _list_reader(self, target: ast.AST) -> bool:
        name = _name(target)
        return (name in _SINKS or name in {"dumps", "_dumps", "copy", "deepcopy", "serialize"}
                or isinstance(target, ast.Name) and name in _LIST_READERS and name not in self.functions)

    def _visit_defaults(self, args: ast.arguments) -> None:
        # Defaults keep their defining scope's objects, even across rebinding.
        for expr in (*args.defaults, *args.kw_defaults):
            if expr is not None:
                self.visit(expr)

    def _arguments(self, call: ast.Call, fn: _Function, unmatched: set[ast.expr] | None = None) -> _Bindings:
        args = [*fn.args.posonlyargs, *fn.args.args]
        defaults = dict(zip(reversed(args), reversed(fn.args.defaults)))
        defaults.update(zip(fn.args.kwonlyargs, fn.args.kw_defaults))
        if args and args[0].arg in {"self", "cls"}:
            args.pop(0)
        positional = dict(zip(args, call.args))
        keywords = {kw.arg: kw.value for kw in call.keywords}
        bound = {}
        for param in (*args, *fn.args.kwonlyargs):
            value = positional.get(param)
            if value is None and param not in fn.args.posonlyargs:
                value = keywords.get(param.arg)
            if value is not None and unmatched is not None:
                unmatched.discard(value)
            default = value is None
            if default:
                value = defaults.get(param)
            if value is None:
                continue
            if default or (isinstance(fn, ast.AsyncFunctionDef)
                           and (value.lineno, value.col_offset) < (call.lineno, call.col_offset)):
                # Argument identity was fixed earlier. Read its contents at execution.
                ref = ast.copy_location(ast.Name(id=param.arg, ctx=ast.Load()), call)
                self.sources[ref] = [value]
                value = ref
            bound[param] = value
        return bound

    def visit_Await(self, node: ast.Await) -> None:
        self.visit(node.value)
        for call in self.origins(node.value):
            if call in self.coroutines:
                self.coroutines[call] = None  # The execution site supplies the bindings instead.
                site = ast.copy_location(ast.Call(func=call.func, args=call.args, keywords=call.keywords), node)
                self.sources.setdefault(node, []).append(site)
                self._invoke(site, awaited=True)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expr in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(expr)
        self.class_names.add(node.name)
        # Attribute assignments are private to the class. Mutations of a
        # list referenced from the parent still affect that same object.
        local, parent = self.env, self.class_parent
        self.class_parent = local if parent is None else parent
        self.env = self.class_parent.copy()
        self._suite(node.body)
        self.env, self.class_parent = local, parent

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        self._invoke(node)
        if (isinstance(node.func, ast.Name) and node.func.id in {"list", "tuple", "next"}
                and node.func.id not in self.env and node.func.id not in self.functions
                and node.func.id not in self.class_names and not node.keywords
                and (len(node.args) == 1 or node.func.id == "next" and len(node.args) == 2)):
            sources = list(self.origins(node.args[0]))
            if len(sources) == 1 and sources[0] in self.pending_generators:
                call = sources[0]
                if self.owners[call] is self.function:
                    fresh = self.pending_generators.pop(call)
                    site = ast.copy_location(ast.Call(func=call.func, args=call.args, keywords=call.keywords), node)
                    if not fresh:
                        scope = self.scopes[self.function]
                        scope.offsets.append({})
                    if self.loops and self._unconditional():
                        self.shared_consumers[site] = call
                    self._invoke(site, consumed=True)
                    if not fresh:
                        for batch, edits in scope.end_arm().items():
                            arm = self._pending_arm(scope, batch, call)
                            if arm is None:
                                self._record_list_edit(batch, _ListBranch(node, edits, [], None))
                            else:
                                arm.extend(edits)

    @staticmethod
    def _pending_arm(scope: _BatchScope, batch: ast.AST, call: ast.Call) -> list[_ListEdit] | None:
        # Only pair adjacent edits in the same arm. The cloned call keeps
        # the generator's func object and the second consumer's location.
        history = scope.edits[batch]
        if not history or (scope.offsets and batch not in scope.offsets[-1]):
            return None
        branch = history[-1]
        if (isinstance(branch, _ListBranch) and isinstance(branch.statement, ast.If)
                and branch.outside is None and branch.repetitions == 1):
            for used, pending in ((branch.yes, branch.no), (branch.no, branch.yes)):
                if any(isinstance(e, _Invocation) and e.statement.func is call.func for e in used):
                    return pending
        return None

    def _bind_returned_list(self, call: ast.Call, fn: _Function) -> None:
        """A direct getter keeps the list it read at this call, even after rebinding."""
        if (not isinstance(fn, ast.FunctionDef) or fn.decorator_list or fn.args.vararg or fn.args.kwarg
                or len(fn.body) != 1 or not isinstance(fn.body[0], ast.Return)
                or not isinstance(name := fn.body[0].value, ast.Name)):
            return
        targets = list(self.origins(name))
        if len(targets) != 1:
            return
        target = targets[0]
        if isinstance(target, ast.arg) and self.owners.get(target) is fn:
            value = self.arguments[call].get(target)
            if not isinstance(value, ast.expr):
                return
            targets = list(self.origins(value))
        elif self.owners.get(target) is self.function:
            current = self.env.get(name.id, ())
            if len(current) != 1:
                return
            targets = list(self.origins(current[0]))
        # A factory's own list must stay distinct for every invocation.
        if (len(targets) == 1 and isinstance(targets[0], (ast.List, ast.arg))
                and self.owners.get(targets[0]) is not fn):
            self.returned_lists[call] = targets[0]

    def _list_receivers(self, value: ast.expr, site: ast.Call | None = None) -> Iterator[ast.AST]:
        for origin in self.origins(value):
            if not isinstance(origin, ast.Subscript):
                yield origin
                continue
            if isinstance(origin.slice, ast.Slice):
                continue  # A slice selects a copy, not one of the original lists.
            index = self._index(origin.slice, None)
            holders = list(self.origins(origin.value))
            if site and (not isinstance(origin.value, ast.Name)
                         or self.env.get(origin.value.id) is not self.sources.get(origin.value)
                         or index is None or not isinstance(origin.slice, (ast.Constant, ast.UnaryOp))
                         or len(holders) != 1 or self.owners.get(holders[0]) is not self.function):
                continue
            for holder in holders:
                batches = self._list_snapshot(holder, site or origin, None, within=origin if site else None)
                if (not site and origin in self.captured) or None in batches:
                    # A captured slot can change before the helper runs. Keep
                    # the same unmodified alternative as for an opaque holder.
                    yield origin
                for item, args in _members(batches, None if None in batches else index):
                    yield from self.origins(item, bindings=dict(args))

    def _invoke(self, node: ast.Call, *, awaited: bool = False, consumed: bool = False) -> None:
        targets = list(self.origins(node.func))
        fn = targets[0] if len(targets) == 1 and isinstance(targets[0], ast.Lambda) else None
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            functions = self.functions.get(_name(targets[0]), ())
            fn = functions[0] if len(functions) == 1 else None
        if isinstance(fn, ast.AsyncFunctionDef) and not awaited:
            self.coroutines[node] = fn
            return
        self.calls.append(node)
        self.owners[node] = self.function
        if fn in self.generators and not consumed:
            # Only replay a straight-line prefix with a single terminal yield.
            # A partial iterator or an early exit cannot establish later edits.
            if (isinstance(fn, ast.FunctionDef) and not fn.decorator_list
                    and isinstance(fn.body[-1], ast.Expr)
                    and isinstance(fn.body[-1].value, (ast.Yield, ast.YieldFrom))
                    and all(isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) for s in fn.body[:-1])):
                self.pending_generators[node] = True
            return
        # A wrapper (for example a cache hit) may skip the body. Capture
        # parameter and free-list edits together as one optional invocation.
        guarded = bool(getattr(fn, "decorator_list", ()))
        if guarded:
            scope = self.scopes[self.function]
            scope.offsets.append({})
        if not self._unconditional():
            self.conditional_calls.add(node)
        unmatched = {*node.args, *(kw.value for kw in node.keywords)}
        if fn in self.effects:
            self.arguments[node] = self._arguments(node, fn, unmatched)
            self._bind_returned_list(node, fn)
            if unmatched and (fn.args.vararg or fn.args.kwarg) and not getattr(fn, "decorator_list", ()):
                # A local helper that neither reads its variadics nor calls
                # other code cannot mutate a batch through those arguments.
                packed = {arg.arg for arg in (fn.args.vararg, fn.args.kwarg) if arg}
                if not any(isinstance(part, ast.Call) or isinstance(part, ast.Name) and part.id in packed
                           for part in ast.walk(fn)):
                    unmatched.clear()
            for ref in self.free_extensions.get((fn, self.function), ()):
                if (current := self.env.get(ref.id)) and current is not self.sources[ref]:
                    self.extension_inputs[node, ref] = current
            for batch, edits in self.effects[fn].items():
                name = self.capture_names.get((fn, batch))
                if name and self.owners.get(batch) is self.function:
                    current = self.env.get(name, ())
                    if len(current) == 1 and isinstance(current[0], ast.List):
                        batch = current[0]
                # Recheck a direct captured slot at the call. Bound methods keep
                # their earlier receiver, and uncertain choices keep both paths.
                if not self.loops and len(edits) == 1 and isinstance(edit := edits[0], _ListBranch):
                    call = edit.statement
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and self.captured.get(call.func.value) is fn and edit.yes == [call]):
                        selected = set(self._list_receivers(call.func.value, node))
                        if (len(selected) == 1 and isinstance(receiver := selected.pop(), ast.List)
                                and (receiver is batch or len(self.effects[fn]) == 1)):
                            batch, edits = receiver, [call]
                self._record_list_edit(batch, _Invocation(node, edits))
        # A bound method keeps its receiver even if its original name is rebound.
        method = targets[0] if len(targets) == 1 else node.func
        if isinstance(method, ast.Attribute) and method.attr in _LIST_METHODS:
            self.list_methods[node] = method.attr
            receivers = set(self._list_receivers(method.value))
            for origin in receivers:
                # One call mutates only one of the possible receivers.
                self._record_list_edit(origin, node if len(receivers) == 1 else _ListBranch(node, [node], [], None))
        elif not targets or not all(self._list_reader(target) for target in targets):
            # *args and **kwargs may mutate a batch even without a fixed parameter.
            for value in (*self.arguments.get(node, {}).values(), *unmatched):
                if isinstance(value, (ast.Name, ast.Attribute, ast.Subscript, ast.IfExp)):
                    # Resolve the slot at argument evaluation, but keep the
                    # original expression for matching the callee's parameter.
                    receivers = set(self._list_receivers(value))
                    invocation = _Invocation(node, arguments=frozenset([value]))
                    for origin in receivers:
                        self._record_list_edit(origin, invocation if len(receivers) == 1
                                               else _ListBranch(node, [invocation], [], None))
        if guarded:
            for batch, changes in scope.end_arm().items():
                self._record_list_edit(batch, _ListBranch(node, changes, [], None))
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"update", "setdefault"}:
            patches = list(node.args)
            if node.func.attr == "setdefault":
                if len(node.args) != 2:
                    return
                patches = [ast.Dict(keys=[node.args[0]], values=[node.args[1]], lineno=node.lineno)]
            elif node.keywords:
                patches.append(_keyword_dict(node))
            receivers = list(self.origins(node.func.value))
            for origin in receivers:
                self._record_update(origin, patches, node, single=len(receivers) == 1)

    def _link_arguments(self, call: ast.Call, fn: _Function) -> None:
        for param, supplied in (self.arguments.get(call) or self._arguments(call, fn)).items():
            # A generator can be consumed later. Keep its argument sources
            # without treating construction as a call that mutates the batch.
            if fn not in self.generators:
                self.arguments[call][param] = supplied
            self.sources.setdefault(param, []).append(supplied)

    def link_calls(self) -> None:
        """Link unambiguous local helpers, including parameter forwarding."""
        for call in self.calls:
            for target in self.origins(call.func):
                if isinstance(target, ast.Attribute) and _name(target.value) not in {"self", "cls"}:
                    continue
                functions = [target] if isinstance(target, ast.Lambda) else self.functions.get(_name(target), [])
                if len(functions) != 1:
                    continue
                fn = functions[0]
                self._link_arguments(call, fn)
                if fn in self.generators and call not in self.arguments:
                    continue
                self.callers[fn].append(call)
                if self.returns[fn]:
                    self.sources[call] = self.returns[fn]
        # A scheduler may run a coroutine without a visible await. Its arguments
        # are known, but creation alone cannot prove its mutations occurred.
        for call, fn in self.coroutines.items():
            if fn is not None:
                self._link_arguments(call, fn)
        self._link_updates()

    def _unconditional(self) -> bool:
        return (len(self.scopes[self.function].offsets) == len(self.loops)
                and all(loop and not loop.may_skip and not loop.stops for loop in self.loops))

    def _record_update(self, target: ast.AST, patches: list[ast.expr], statement: ast.AST, *, single: bool) -> None:
        if isinstance(target, (ast.For, ast.Subscript)):
            # Calls and guaranteed first-iteration exits are known only after
            # the visitor has finished. Keep writes separate until then.
            is_default = isinstance(statement, ast.Call) and isinstance(statement.func, ast.Attribute) and statement.func.attr == "setdefault"
            default_key = _string(statement.args[0]) if is_default and statement.args else None
            certain = (single and self._unconditional() and isinstance(target, ast.Subscript)
                       and self._index(target.slice, None) is not None)
            # A direct write in the loop body dominates a later send of that
            # iteration's row, even if the loop itself can run zero times.
            iteration = target if single and isinstance(target, ast.For) and any(
                getattr(stmt, "value", None) is statement for stmt in target.body
            ) else None
            # An alias can select the row outside the helper that later writes it.
            writer = self.function if target in self.captured or self.owners.get(target) is not self.function else None
            self.pending_updates[target, writer].extend(
                _RowUpdate(statement, patch, certain, default_key=default_key, iteration=iteration) for patch in patches
            )
        else:
            self.updates[target].extend(patches)

    def _update_sites(self, writer: _Function | None, updates: list[_RowUpdate]) -> Iterator[_RowUpdate]:
        """Expose captured writes at each enclosing helper's invocation."""
        if writer is None:
            yield from updates
            return
        pending = [(site, None, True) for site in self.callers[writer]]
        seen = set()
        while pending:
            site, inner, certain = pending.pop()
            # Bound recursive and diamond-shaped forwarding by call site.
            if (site, certain) in seen:
                continue
            seen.add((site, certain))
            for update in updates:
                yield replace(update, statement=inner or update.statement, certain=certain and update.certain, call=site)
            if owner := self.owners.get(site):
                certain = certain and site not in self.conditional_calls
                pending.extend((outer, site, certain) for outer in self.callers[owner])

    def _link_updates(self) -> None:
        for (selection, writer), updates in self.pending_updates.items():
            for update in self._update_sites(writer, updates):
                # Only a selection inside this helper reads the list at the call.
                site = update.call if self.captured.get(selection) is writer else None
                for member, _, active, _ in self._selected_items(selection, patch=True, invocation=site):
                    for origin in self.origins(member, bindings=active):
                        self.row_updates[origin, tuple((active or {}).items())].append(update)
        # Different aliases of one row can interleave their writes.
        for updates in self.row_updates.values():
            updates.sort(key=lambda u: ((u.call or u.statement).end_lineno, (u.call or u.statement).end_col_offset,
                                        u.statement.end_lineno, u.statement.end_col_offset))

    def origins(self, node: ast.AST, *, at: int | None = None,
                bindings: _Bindings | None = None) -> Iterator[ast.AST]:
        for item, _ in self._origin_sites(node, at=at, bindings=bindings):
            yield item

    def _origin_sites(self, node: ast.AST, *, at: int | None = None,
                      bindings=None, batch=False) -> Iterator[tuple[ast.AST, ast.expr | None]]:
        """Keep each caller's argument as the cutoff when crossing a local parameter."""
        pending = [(node, None)]
        seen = set()
        while pending:
            item, site = pending.pop()
            # Resolve a borrowed list before applying factory-specific cutoffs.
            if isinstance(item, ast.Call) and item in self.returned_lists:
                item = self.returned_lists[item]
            if (item, site) in seen:
                continue
            seen.add((item, site))
            if at is not None:
                limit = site.lineno if site else at
                pending.extend((v, site) for v in self.updates.get(item, ()) if v.lineno <= limit)
            if isinstance(item, ast.arg) and item in self.sources:
                supplied = [bindings[item]] if bindings and item in bindings else self.sources[item]
                # A forwarding helper can itself be called from several sites.
                # Only track distinct cutoffs where mutations affect the result.
                pending.extend((v, v if batch or at is not None else None) for v in supplied)
            elif item in self.sources and not ((batch or at is not None) and isinstance(item, ast.Call)):
                pending.extend((v, site) for v in self.sources[item])
            elif isinstance(item, ast.IfExp):
                pending.extend(((item.body, site), (item.orelse, site)))
            elif isinstance(item, ast.Await):
                pending.append((item.value, site))
            elif isinstance(item, ast.NamedExpr):
                pending.append((item.value, site))
            elif isinstance(item, ast.BinOp) and isinstance(item.op, ast.BitOr):
                pending.extend(((item.left, site), (item.right, site)))
            else:
                yield item, site

    def _names(self, node: ast.AST) -> set[str]:
        return {_name(target) for target in self.origins(node)}

    def _tags(self, expr: ast.AST, bindings=None) -> Iterator[str | None]:
        for source in self._selected_origins(expr, bindings):
            if isinstance(source, ast.Attribute):
                member = source.value if source.attr == "value" else source
                if isinstance(member, ast.Attribute) and "WsEventType" in self._names(member.value):
                    yield wire_name(member.attr)
                    continue
                if source.attr == "CONTROL_TYPE" and _name(source.value) in {"_terminals", "terminal_control"}:
                    yield "terminal_control"
                    continue
            imported = list(self._imported(source))
            if imported:
                for _, flow, value in imported:
                    yield from flow._tags(value)
            else:
                yield _string(source)

    def _protocol(self, method: str, receiver: str) -> str:
        if self.path.endswith("/vmc_router.py"):
            return "VmcEventType"
        if self.path.endswith(("/transport_ws.py", "/visit/outbox.py")):
            return "VisitTransportEventType"
        if method == "send" and receiver == "transport" and (
            "/visit_router/" in self.path or "/visit/" in self.path
        ):
            return "VisitTransportEventType"
        if self.path.endswith("/browser_viewing.py") and receiver in {"self", "channel"}:
            return "BrowserViewingEventKind"
        if self.path.endswith(("plugin/runs/websocket.py", "plugin/server/websocket/admin.py")):
            return "PluginRpcEventType"
        if self.path.endswith("plugin/server/routes/logs.py"):
            return "PluginLogEventType"
        return "WsEventType"

    def _sinks(self, call: ast.Call) -> Iterator[tuple[str, ast.expr]]:
        for target in self.origins(call.func):
            method = _name(target)
            receiver = _name(target.value) if isinstance(target, ast.Attribute) else ""
            protocol = self._protocol(method, receiver)
            index = _SINKS.get(method)
            if method == "send" and protocol in {"VisitTransportEventType", "BrowserViewingEventKind"}:
                index = 0
            elif method == "send" and receiver in {"ws", "socket", "websocket"}:
                # Raw client sends to upstream speech/model APIs and cloud chat
                # sync share this method name but use their own protocols.
                if any(isinstance(origin, ast.Call) and _name(origin.func) in {"connect", "ws_connect"}
                       for origin in self.origins(target.value)):
                    continue
                if not any(part in self.path for part in (
                    "/asr_client/", "/tts_client/", "/omni_realtime_client/",
                    "/voice_preview.py", "/chat_sync/", "/connection/",
                )):
                    index = 0
            elif method in {"put_nowait", "put"} and protocol == "PluginRpcEventType":
                index = 0
            elif method == "_enqueue" and self.path.endswith("/terminal_control.py"):
                index = 1
            if receiver in {"push_sock", "pub_sock"}:  # ZeroMQ
                continue
            if keyword := _KEYWORD_FRAMES.get(method):
                for kw in call.keywords:
                    if kw.arg == keyword:
                        yield protocol, kw.value
            if index is None:
                continue
            payload = _arg(call, index, "data", "payload", "message", "text", "frame")
            if payload is not None:
                yield protocol, payload

    def _selected_origins(self, target: ast.AST, bindings=None) -> Iterator[ast.AST]:
        pending = list(self.origins(target, bindings=bindings))
        while pending:
            origin = pending.pop()
            if origin in self.loop_values:
                pending.extend(self.loop_values[origin])
                continue
            if isinstance(origin, (ast.For, ast.Subscript)):
                members = list(self._selected_items(origin, bindings))
                if members:
                    for member, _, active, _ in members:
                        yield from self.origins(member, bindings=active)
                    continue
            yield origin

    def _selected_items(self, selection: ast.For | ast.Subscript, bindings=None, *,
                        patch=False, invocation=None) -> Iterator[_Selection]:
        if isinstance(selection, ast.For):
            index = 0 if selection in self.first_only else None
            if bindings and selection in bindings:
                bindings = bindings.copy()
                index = bindings.pop(selection)
            sequence = self.iterables[selection]
        else:
            # A write through a dynamic index can supply keys to any candidate.
            # A read still needs a provable slot.
            index = self._index(selection.slice, bindings)
            if index is None and not patch:
                return
            sequence = selection.value
        yield from self._batch_items(sequence, selection, index=index, bindings=bindings, invocation=invocation)

    def _index(self, expr: ast.expr, bindings) -> int | None:
        choices = list(self.origins(expr, bindings=bindings))
        if len(choices) != 1:
            return None
        item = choices[0]
        if isinstance(item, ast.UnaryOp) and isinstance(item.op, (ast.USub, ast.UAdd)):
            operand = item.operand
            if isinstance(operand, ast.Constant) and type(operand.value) is int:
                return -operand.value if isinstance(item.op, ast.USub) else operand.value
        if isinstance(item, ast.Constant) and type(item.value) is int:
            return item.value
        return None

    def _literal_batches(self, sequence: ast.expr, at: ast.AST, within: ast.AST | None = None) -> _Batches:
        batches: _Batches = {}
        for source in self.origins(sequence):
            if not isinstance(source, (ast.List, ast.Tuple)):
                return {}
            _merge_batches(batches, self._list_snapshot(source, at, None, within=within))
        return batches

    def _batch_sources(
        self, sequence: ast.expr, at: ast.AST, bindings: _Bindings | None,
    ) -> Iterator[_Selection]:
        """Keep each invocation's arguments until its rows reach a socket."""
        owner = self.captured.get(at)
        sites = self.callers.get(owner, ()) or (None,)
        pending = [(sequence, site, bindings, site) for site in sites]
        seen = set()
        while pending:
            expr, site, active, delivery = pending.pop()
            for batch, argument in self._origin_sites(expr, bindings=active, batch=True):
                if isinstance(batch, ast.Call) and batch in self.sources:
                    bound = {**(active or {}), **self.arguments[batch]}
                    key = (batch, tuple(bound.items()), argument or delivery)
                    if key not in seen:
                        seen.add(key)
                        pending.extend((returned, returned, {**bound, batch: returned}, argument or delivery)
                                       for returned in self.sources[batch])
                else:
                    # An opaque alternative prevents proving emptiness.
                    yield batch, argument or site, active, argument or delivery

    def _batch_items(self, sequence: ast.expr, at: ast.AST, *, index: int | None = None,
                     bindings=None, invocation: ast.Call | None = None) -> Iterator[_Selection]:
        for batch, site, active, delivery in self._batch_sources(sequence, invocation or at, bindings):
            within = at if at in self.captured else delivery or at
            batches = self._list_snapshot(batch, invocation or site or at, active, within=within)
            for item, args in _members(batches, index):
                yield item, site, dict(args) if args else None, delivery

    def _expanded(self, value, at, bindings, ancestors, cache, caller=None) -> _Batches:
        """Both a starred element and an extension read their source here."""
        result: _Batches = {}
        for expr in self.extension_inputs.get((caller, value), (value,)):
            for source, site, active, _ in self._batch_sources(expr, at, bindings):
                captured = caller and self.owners.get(source) is not self.owners.get(at)
                cutoff = site or (caller if captured else at)
                snapshot = self._list_snapshot(source, cutoff, active, ancestors, cache, within=at)
                _merge_batches(result, snapshot)
        return result or {None: ()}

    def _list_snapshot(self, batch: ast.AST, at: ast.AST, bindings,
                       ancestors: frozenset[ast.AST] = frozenset(),
                       cache: _SnapshotCache | None = None, *, within: ast.AST | None = None) -> _Batches:
        if not isinstance(batch, (ast.List, ast.Tuple)) or batch in ancestors:
            # Repeated self-extensions can grow exponentially. The existing
            # elements still reach a loop, but don't infer their new offsets.
            return {None: ()}
        # Cache within one selection only. Repeated extend calls can form a
        # diamond; neither earlier cutoffs nor other calls share this cache.
        if cache is None:
            cache = {}
        key = (batch, at, within, tuple((bindings or {}).items()))
        if key in cache:
            return cache[key]
        initial: _Batches = {}
        if any(isinstance(item, ast.Starred) for item in batch.elts):
            initial[0] = ()
            for item in batch.elts:
                extra = (self._expanded(item.value, item, bindings, ancestors | {batch}, cache)
                         if isinstance(item, ast.Starred) else {1: (_slot(bindings, item),)})
                initial = _concat(initial, extra)
        else:
            _add_batch(initial, tuple(_slot(bindings, item) for item in batch.elts))
        # Only tuples created by a loop concatenation can have a replay history.
        if isinstance(batch, ast.Tuple) and batch not in self.owners:
            cache[key] = initial
            return initial

        # Replaying a nested helper for every caller can form a diamond. The
        # budget bounds expansion without guessing a slot after an opaque call.
        remaining = min(_MAX_BATCH_SLOTS, max(32, len(self.calls) * 2))

        def apply(edits: list[_ListEdit], batches: _Batches, until: ast.AST | None, active, caller=None) -> _Batches:
            nonlocal remaining
            for edit in edits:
                # An assertion handler can see the failed message's edits.
                # The normal continuation never evaluates that expression.
                if (isinstance(until, ast.expr) and isinstance(edit, _ListBranch)
                        and edit.statement is until and edit.outside is False):
                    return apply(edit.yes, batches, None, active, caller)
                if until and (pos := _edit_position(edit)) >= (until.lineno, until.col_offset):
                    # Returning rows[i] selects its object before finally.
                    # Returning rows itself exposes later edits to the list.
                    if isinstance(until, ast.Subscript) or not any(
                        t.finalbody[0].lineno <= pos[0] <= t.end_lineno for t in self.exit_finalizers.get(until, ())
                    ):
                        continue
                if isinstance(edit, _Invocation):
                    # A mandatory consumer runs the prefix only on the first
                    # pass. A generator created in the loop is fresh.
                    if (created := self.shared_consumers.get(edit.statement)) and any(
                        isinstance(loop, ast.For) and index
                        and (created.lineno, created.col_offset) < (loop.lineno, loop.col_offset)
                        <= (edit.statement.lineno, edit.statement.col_offset) < (loop.end_lineno, loop.end_col_offset)
                        for loop, index in (active or {}).items()
                    ):
                        continue
                    if remaining <= 0:
                        # Widen this call without losing later explicit edits.
                        batches = {None: (frozenset(_members(batches)),)}
                        continue
                    params = self.arguments.get(edit.statement, {})
                    aliases = [p for p, value in params.items() if value in edit.arguments]
                    if len(aliases) != len(edit.arguments):
                        batches = {None: (frozenset(_members(batches)),)}
                    histories = [self.scopes[self.owners.get(p)].edits.get(p, []) for p in aliases]
                    if edit.edits:
                        histories.append(edit.edits)
                    changes = _ordered_edits(*histories)
                    if changes:
                        remaining -= 1
                        batches = apply(changes, batches, None, {**(active or {}), **params}, edit.statement)
                elif isinstance(edit, _ListBranch):
                    branch = edit.statement
                    start = branch.lineno, branch.col_offset
                    end = branch.end_lineno, branch.end_col_offset
                    inside = next((n for n in (until, batch) if n and start <= (n.lineno, n.col_offset) < end), None)
                    entering = batches
                    side = edit.outside
                    stops = edit.stops
                    if isinstance(branch, (ast.Try, ast.TryStar)) and not branch.handlers:
                        if until and branch.finalbody[0].lineno <= until.lineno <= branch.end_lineno:
                            inside = None  # Include interrupted prefixes only in the finalizer.
                        else:
                            stops = ()
                    elif isinstance(branch, ast.expr):
                        # A read later on this line is outside the expression.
                        if until and (until.lineno, until.col_offset) < (branch.end_lineno, branch.end_col_offset):
                            side = not (isinstance(branch, ast.IfExp)
                                        and (until.lineno, until.col_offset) >= (branch.orelse.lineno, branch.orelse.col_offset))
                    elif inside:
                        in_else = branch.orelse and inside.lineno >= branch.orelse[0].lineno
                        if isinstance(branch, (ast.Try, ast.TryStar)):
                            # The else suite belongs to normal completion. Reads in
                            # handlers and finally can observe an interrupted prefix.
                            if (inside.lineno < branch.handlers[0].lineno
                                    or (in_else and inside.lineno <= branch.orelse[-1].end_lineno)):
                                side = True
                            else:
                                inside = None
                        elif not (in_else and isinstance(branch, ast.For)):
                            side = not in_else
                    arm = edit.no if side is False else edit.yes
                    count = edit.repetitions
                    if edit.iterable is not None:
                        # A comprehension reads its iterable here. Mutating that
                        # same list can change its length after the first edit.
                        sites = self.callers[self.captured[branch]] if branch in self.captured else (branch,)
                        site = caller or (sites[0] if len(sites) == 1 else None)
                        sources = list(self.origins(edit.iterable, bindings=active))
                        if site and len(sources) == 1:
                            source = sources[0]
                            sizes = entering if source is batch else self._list_snapshot(
                                source, site, active, ancestors | {batch}, cache, within=branch)
                            if sizes.keys() == {0}:
                                continue
                            if sizes and 0 not in sizes and None not in sizes:
                                side = True
                                if source is not batch and len(sizes) == 1:
                                    count = next(iter(sizes))
                    fresh = start <= (batch.lineno, batch.col_offset) < end
                    if not fresh and count and 1 < count <= min(remaining, _MAX_BATCH_LENGTHS):
                        remaining -= count - 1
                        sources = (set(self.origins(self.iterables[branch], bindings=active))
                                   if isinstance(branch, ast.For) and isinstance(batch, ast.List) else set())
                        reading = inside and not in_else
                        finished: _Batches = {}
                        for index in range(count):
                            # A list iterator checks the current length at each step.
                            # Keep exhausted alternatives out of later mutations.
                            if index and batch in sources:
                                if not reading:
                                    _merge_batches(finished, {n: rows for n, rows in batches.items()
                                                              if n is None or n <= index})
                                if len(sources) == 1:
                                    batches = {n: rows for n, rows in batches.items() if n is None or n > index}
                                    if not batches:
                                        break
                            row = {**(active or {}), branch: index}
                            # Each read sees the prefix up to its own position.
                            if reading:
                                _merge_batches(finished, apply(arm, batches, until, row, caller))
                                if index + 1 == count:
                                    break
                            batches = apply(arm, batches, None, row, caller)
                        else:
                            _merge_batches(finished, batches)
                        batches = finished
                    else:
                        batches = apply(arm, entering, until, active, caller)
                        if not inside and count != 1 and batches != entering and batches.keys() != {0}:
                            batches = {None: (frozenset(_members(batches)),)}
                    if side is None:
                        # Widen only the repeated arm. Skipping the loop leaves
                        # the original offsets intact.
                        batches = dict(batches)
                        _merge_batches(batches, apply(edit.no, entering, until, active, caller))
                    if stops and not inside:
                        # Replay the prefix and any mandatory finalizers.
                        batches = dict(batches)
                        for stop in stops:
                            remaining -= 1
                            if remaining < 0:
                                _merge_batches(batches, entering)
                                break
                            _merge_batches(batches, apply(edit.yes, entering, stop, active, caller))
                else:
                    batches = self._apply_edit(edit, batches, active, ancestors | {batch}, cache, caller)
            return batches

        owner = self.owners.get(batch)
        result = apply(self.scopes[owner].edits.get(batch, []), initial, at, bindings)
        # Replay only the prefix preceding a selection inside this invocation.
        local = self.captured.get(within) or self.owners.get(within)
        if local and local is not owner:
            context = {**(bindings or {}), **self.arguments.get(at, {})}
            result = apply(self.scopes[local].edits.get(batch, []), result, within, context, at)
        # Replacing a slot on a returned list is local to that call's result.
        if within is not None:
            for call in reversed(tuple(bindings or {})):
                if isinstance(call, ast.Call):
                    edits = self.scopes[self.owners.get(call)].edits.get(call, [])
                    result = apply(edits, result, within, bindings)
        cache[key] = result
        return result

    def _apply_edit(self, edit: _Mutation, batches: _Batches,
                    bindings, ancestors: frozenset[ast.AST],
                    cache: _SnapshotCache, caller: ast.Call | None) -> _Batches:
        result: _Batches = {}
        if isinstance(edit, (ast.Call, ast.AugAssign)):
            if isinstance(edit, ast.AugAssign):
                if isinstance(edit.op, ast.Mult):
                    count = self._index(edit.value, bindings)
                    if count is not None and count <= 0:
                        return {0: ()}
                    for width, slots in batches.items():
                        if width == 0:
                            result[0] = ()
                        elif width and count and width * count <= _MAX_BATCH_SLOTS:
                            _add_batch(result, slots * count)
                        else:
                            _add_batch(result, slots, fixed=False)
                    return result
                operation, args = "extend", [edit.value]
            else:
                operation = self.list_methods[edit]
                args = edit.args
            if operation == "clear":
                return {0: ()}
            if operation == "reverse":
                return {width: slots[::-1] for width, slots in batches.items()}
            if operation in {"sort", "remove"}:
                if batches.keys() == {0} or (operation == "sort" and batches.keys() <= {0, 1}):
                    return batches
                return {None: (frozenset(_members(batches)),)}
            if operation == "insert" and len(args) == 2:
                slot = self._index(args[0], bindings)
                addition = (_slot(bindings, args[1]),)
                for width, slots in batches.items():
                    if width == 0:
                        _add_batch(result, addition)
                    elif width is None or slot is None:
                        _add_batch(result, slots + addition, fixed=False)
                    else:
                        index = max(0, width + slot) if slot < 0 else min(slot, width)
                        _add_batch(result, slots[:index] + addition + slots[index:])
                return result
            if operation in {"append", "extend"}:
                if operation == "append":
                    extra = {len(args): tuple(_slot(bindings, item) for item in args)}
                else:
                    extra = self._expanded(args[0], edit, bindings, ancestors, cache, caller) if args else {None: ()}
                return _concat(batches, extra)
            slot = self._index(args[0], bindings) if args else -1  # pop
        else:
            slot = self._index(edit.slice if isinstance(edit, ast.Subscript) else edit.keys[0], bindings)
        replacement = (_slot(bindings, *edit.values),) if isinstance(edit, ast.Dict) else ()
        for width, slots in batches.items():
            if width is None or slot is None:
                _add_batch(result, slots + replacement, fixed=False)
                continue
            if not -width <= slot < width:
                _add_batch(result, (), fixed=False)
                continue
            index = slot % width
            _add_batch(result, slots[:index] + replacement + slots[index + 1:])
        return result

    def _delivery_limits(self, delivery: ast.AST) -> dict[_Function | None, list[tuple[int, int]]]:
        """Place one send at its call sites, visiting each forwarding edge at most once."""
        limits = defaultdict(list)
        pending = [delivery]
        seen = set()
        while pending:
            site = pending.pop()
            if site in seen:
                continue
            seen.add(site)
            owner = self.owners.get(site)
            limits[owner].append((site.lineno, site.col_offset))
            if owner is not None:
                pending.extend(self.callers[owner])
        return limits

    def _frames(self, protocol: str, value: ast.expr, at: int, *,
                delivery: ast.AST, bindings=None, calls=frozenset(), whole=True) -> Iterator[Event]:
        """Follow only whole-envelope expressions. Nested data is never a frame."""
        send = delivery
        todo = [(value, whole, at, bindings, delivery, None)]
        seen = set()
        tag = "kind" if protocol == "BrowserViewingEventKind" else "type"
        while todo:
            expr, complete, cutoff, bindings, delivery, iteration = todo.pop()
            origins = list(self.origins(expr, at=cutoff, bindings=bindings))
            tag_start = 0
            if self.row_updates:
                limits = None
                args = tuple((bindings or {}).items())
                for origin in tuple(origins):
                    known = {_string(key) for key in origin.keys} if isinstance(origin, ast.Dict) else set()
                    for update in self.row_updates.get((origin, args), ()):
                        # A sibling helper can write before a call to the sender.
                        # Across several sends a write between calls is optional.
                        local = update.call is delivery
                        stmt = update.statement if local else update.call or update.statement
                        position = (stmt.end_lineno, stmt.end_col_offset)
                        if update.call and self.owners.get(update.call) is not self.owners.get(delivery):
                            if limits is None:
                                limits = self._delivery_limits(delivery)
                            sites = limits.get(self.owners.get(update.call))
                            if not sites or position >= max(sites):
                                continue
                            before_all = position < min(sites)
                        else:
                            limit = send if local else delivery
                            if position >= (limit.lineno, limit.col_offset):
                                continue
                            before_all = True
                        if update.default_key is not None and update.default_key in known:
                            continue
                        patch = update.patch
                        origins.append(patch)
                        same_row = iteration is not None and update.iteration is iteration
                        certain = (before_all and (update.certain or same_row)
                                   and (local or update.call not in self.conditional_calls))
                        if certain and isinstance(patch, ast.Dict):
                            keys = {_string(k) for k in patch.keys}
                            known.update(keys)
                            if update.default_key is None and tag in keys:
                                tag_start = len(origins) - 1
            # Literal patches may add required keys before the send. Only flag
            # keys missing from every possible mapping; arbitrary spreads and
            # computed keys leave the envelope open.
            fields = None
            if complete and all(isinstance(origin, ast.Dict) for origin in origins):
                keys = {_string(key) for origin in origins for key in origin.keys}
                if None not in keys:
                    fields = frozenset(keys)
            complete = complete and len(origins) == 1
            # Definite overwrites supersede earlier tags only. Subsequent
            # conditional writes still contribute possible discriminators.
            for node in origins[tag_start:]:
                key = (node, cutoff, tuple((bindings or {}).items()), delivery)
                if key in seen:
                    continue
                seen.add(key)
                # Each selected item is a separate envelope. Combining their keys
                # would let a valid sibling conceal another event's missing fields.
                if node in self.loop_values:
                    todo.extend((member, complete, cutoff, bindings, delivery, None) for member in self.loop_values[node])
                    continue
                if isinstance(node, (ast.For, ast.Subscript)):
                    current = node if (isinstance(node, ast.For) and node.body
                                       and node.body[0].lineno <= send.lineno <= node.body[-1].end_lineno) else None
                    for member, site, active, sent in self._selected_items(node, bindings):
                        todo.append((member, complete, site.lineno if site else cutoff, active, sent or delivery, current))
                    continue
                if isinstance(node, ast.Dict):
                    for key, item in zip(node.keys, node.values):
                        if key is None:
                            todo.append((item, False, cutoff, bindings, delivery, None))
                        elif any(_string(origin) == tag for origin in self.origins(key)):
                            for name in self._tags(item, bindings):
                                if name == "websocket.send":
                                    todo.extend((v, True, cutoff, bindings, delivery, None) for k, v in zip(node.keys, node.values)
                                                if _string(k) == "text")
                                else:
                                    yield Event(protocol, name, item.lineno, fields)
                    continue
                for path, flow, expr in self._imported(node):
                    for event in flow._frames(protocol, expr, expr.lineno, delivery=expr, whole=complete):
                        yield replace(event, source=path)
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    try:
                        raw = json.loads(node.value)
                    except ValueError:
                        continue
                    if isinstance(raw, dict) and tag in raw:
                        yield Event(protocol, raw[tag] if isinstance(raw[tag], str) else None,
                                    node.lineno, frozenset(raw) if complete else None)
                if not isinstance(node, ast.Call):
                    continue
                if node in self.sources and node not in calls:
                    # Only this invocation's arguments belong to a returned
                    # frame. The same helper may build ordinary records too.
                    active = {**(bindings or {}), **self.arguments[node]}
                    for returned in self.sources[node]:
                        yield from self._frames(protocol, returned, returned.lineno,
                                                bindings=active, calls=calls | {node}, whole=complete, delivery=delivery)
                names = self._names(node.func)
                if names.intersection({"dict", "dumps", "_dumps", "copy", "deepcopy", "serialize"}):
                    wrapped = _arg(node, 0) if "dict" in names else _arg(node, 0, "obj", "value")
                    if wrapped is not None:
                        todo.append((wrapped, complete and not ("dict" in names and node.keywords), cutoff, bindings, delivery, None))
                    if "dict" in names and node.keywords:
                        todo.append((_keyword_dict(node), complete and wrapped is None, cutoff, bindings, delivery, None))
                    if "copy" in names and isinstance(node.func, ast.Attribute):
                        todo.append((node.func.value, complete, cutoff, bindings, delivery, None))
                for target in self.origins(node.func):
                    if not isinstance(target, ast.Attribute) or target.attr != "frame":
                        continue
                    for member in self.origins(target.value):
                        if isinstance(member, ast.Attribute) and "WsEventType" in self._names(member.value):
                            keywords = {kw.arg for kw in node.keywords}
                            yield Event(protocol, wire_name(member.attr), node.lineno,
                                        None if None in keywords else frozenset(keywords))

    def _actions(self) -> Iterator[Event]:
        """Match comparisons against the inbound discriminator, not business data."""
        if self.path.endswith("/websocket_router.py"):
            protocol, key = "WsAction", "action"
        elif self.path.endswith("/vmc_router.py"):
            protocol, key = "VmcAction", "type"
        elif self.path.endswith("/transport_ws.py"):
            protocol, key = "VisitTransportAction", "type"
        elif self.path.endswith("/browser_viewing.py"):
            protocol, key = "BrowserViewingActionKind", "kind"
        elif self.path.endswith(("plugin/runs/websocket.py", "plugin/server/websocket/admin.py")):
            protocol, key = "PluginRpcAction", "type"
        else:
            return
        dispatch = {
            test for fn in self.functions.get("websocket_endpoint", ())
            for test in _main_dispatch_tests(fn)
        }
        for function, node in self.comparisons:
            if protocol == "VisitTransportAction" and function != "_handle_frame":
                continue
            if len(node.ops) != 1 or not isinstance(node.ops[0], (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                continue
            reference_only = protocol == "WsAction" and (
                node not in dispatch or not isinstance(node.ops[0], (ast.Eq, ast.In))
            )
            for test, value in [(node.left, node.comparators[0]), (node.comparators[0], node.left)]:
                if protocol == "BrowserViewingActionKind" and _name(test) == "body" and isinstance(value, ast.Dict):
                    for field, item in zip(value.keys, value.values):
                        if _string(field) == key:
                            yield Event(protocol, _string(item), item.lineno)
                for origin in self.origins(test):
                    if isinstance(origin, ast.Call) and isinstance(origin.func, ast.Attribute) and origin.func.attr == "get":
                        receiver, field = origin.func.value, _arg(origin, 0)
                    elif isinstance(origin, ast.Subscript):
                        receiver, field = origin.value, origin.slice
                    else:
                        continue
                    if _string(field) != key or (protocol == "VisitTransportAction" and _name(receiver) != "msg"):
                        continue
                    for item in self.origins(value):
                        options = item.elts if isinstance(item, (ast.Tuple, ast.List, ast.Set)) else [item]
                        for option in options:
                            for tag in self._tags(option):
                                yield Event(protocol, tag, option.lineno, reference_only=reference_only)

    def collect(self) -> set[Event]:
        self.link_calls()
        events = set(self._actions())
        empty = set()
        for loop in {loop for parents in self.enclosing.values() for loop in parents}:
            sites = self.callers[self.captured[loop]] if loop in self.captured else (loop,)
            if sites and all(self._literal_batches(self.iterables[loop], site, loop).keys() == {0} for site in sites):
                empty.add(loop)
        for call in self.calls:
            if any(loop in empty for loop in self.enclosing.get(call, ())):
                continue
            for protocol, value in self._sinks(call):
                events.update(self._frames(protocol, value, call.lineno, delivery=call))
        for fn, expressions in self.returns.items():
            if not isinstance(fn, ast.Lambda) and fn.name in _FACTORIES:
                for expr in expressions:
                    # A visit replay returns a batch for a consumer in another module.
                    frames = self._batch_items(expr, expr) if fn.name == "bind_replay_frames" else ((expr, None, None, None),)
                    for frame, site, active, sent in frames:
                        events.update(self._frames(self._protocol("", ""), frame, (site or expr).lineno,
                                                   delivery=sent or expr, bindings=active))
        return events


def _keyword_dict(node: ast.Call) -> ast.Dict:
    return ast.Dict(
        keys=[ast.Constant(kw.arg) if kw.arg else None for kw in node.keywords],
        values=[kw.value for kw in node.keywords],
        lineno=node.lineno,
    )


def scan_source(path: Path, source: str | bytes, *, root: Path | None = None) -> set[Event]:
    """Return wire names, known payload keys and non-dispatch references."""
    flow = _Flow(path, root)
    flow.visit(ast.parse(source, filename=str(path)))
    return flow.collect()
