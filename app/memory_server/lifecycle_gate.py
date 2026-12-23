# -*- coding: utf-8 -*-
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

"""Unified per-character lifecycle gate for the memory server.

Coordinates foreground request admission, declarative route write policies,
ContextVar lease isolation for detached background tasks, race-free request
draining using Python 3.11 ``asyncio.timeout_at``, deadline-bounded lock
acquisition, and cross-generation SQLite engine disposal.

Production instances bind dynamically to ``runtime`` and ``review`` globals via
``SlotBinding`` so every test monkeypatch that rebinds module containers stays
coherent without stale aliases.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from enum import Enum
import re
import sys
import threading
from typing import Any, TypeVar

from fastapi import HTTPException, routing as fastapi_routing
from starlette.routing import Mount, compile_path

from ._shared import logger, validate_character_name_param
from .task_registry import (
    CharacterTaskRegistry,
    SlotBinding,
    spawn_detached_task_with_context,
    track_detached_background_task,
)


def _get_time_indexed_memory_type() -> type | None:
    """Resolve TimeIndexedMemory lazily without forcing module imports at gate import time."""
    mod = sys.modules.get("memory.timeindex")
    if mod is None:
        return None
    cls = getattr(mod, "TimeIndexedMemory", None)
    return cls if isinstance(cls, type) else None


class CharacterLifecyclePhase(str, Enum):
    """Lifecycle phase of one character identity in the memory server."""

    LIVE = "live"
    PUBLICATION_HELD = "publication_held"
    RELEASING = "releasing"
    RETIRED = "retired"


class CharacterWriteMode(str, Enum):
    """How a FastAPI route declares its per-character write-admission contract."""

    PATH = "path"
    BODY = "body"
    EXEMPT = "exempt"


CHARACTER_WRITE_POLICY_ATTR = "_character_write_policy"

_POLICY_GENERATION = 0

_RouteHandlerT = TypeVar("_RouteHandlerT", bound=Callable[..., Any])


@dataclass(frozen=True)
class CharacterWritePolicy:
    """Declarative write-admission policy attached directly to a route handler.

    - ``mode=PATH``: middleware matches the route's compiled path template and
      extracts ``param`` (default ``"lanlan_name"``) before invoking the handler.
    - ``mode=BODY``: the character name lives in the request body (``param``,
      default ``"character_name"``); the handler admits writes via
      ``lifecycle_gate.admit_foreground_write(name)`` after validating it.
    - ``mode=EXEMPT``: the route is explicitly classified as not requiring
      middleware character-write fencing, with a mandatory ``reason``.
    """

    mode: CharacterWriteMode
    param: str | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.mode, CharacterWriteMode):
            object.__setattr__(self, "mode", CharacterWriteMode(self.mode))
        if self.mode is CharacterWriteMode.PATH:
            param = "lanlan_name" if self.param is None else str(self.param).strip()
            if not param:
                raise ValueError("PATH write policy requires a non-empty param name")
            object.__setattr__(self, "param", param)
            object.__setattr__(self, "reason", str(self.reason or "").strip())
        elif self.mode is CharacterWriteMode.BODY:
            param = "character_name" if self.param is None else str(self.param).strip()
            if not param:
                raise ValueError("BODY write policy requires a non-empty param name")
            object.__setattr__(self, "param", param)
            object.__setattr__(self, "reason", str(self.reason or "").strip())
        else:
            if self.param is not None and str(self.param).strip():
                raise ValueError("EXEMPT write policy must not specify a param name")
            object.__setattr__(self, "param", None)
            reason = str(self.reason or "").strip()
            if not reason:
                raise ValueError("EXEMPT write policy requires a non-empty reason")
            object.__setattr__(self, "reason", reason)


def character_write_policy(
    mode: CharacterWriteMode | str,
    *,
    param: str | None = None,
    reason: str = "",
) -> Callable[[_RouteHandlerT], _RouteHandlerT]:
    """Attach a declarative ``CharacterWritePolicy`` onto a FastAPI route handler.

    Returns the original handler function unchanged (no wrapper) so FastAPI
    parameter inspection and handler identity checks remain intact.
    """
    policy = CharacterWritePolicy(mode=mode, param=param, reason=reason)

    def _decorate(func: _RouteHandlerT) -> _RouteHandlerT:
        global _POLICY_GENERATION
        setattr(func, CHARACTER_WRITE_POLICY_ATTR, policy)
        _POLICY_GENERATION += 1
        return func

    return _decorate


def get_route_write_policy(route_or_endpoint: Any) -> CharacterWritePolicy | None:
    """Return the ``CharacterWritePolicy`` attached to a route or endpoint."""
    endpoint = getattr(route_or_endpoint, "endpoint", route_or_endpoint)
    policy = getattr(endpoint, CHARACTER_WRITE_POLICY_ATTR, None)
    if isinstance(policy, CharacterWritePolicy):
        return policy
    return None


@dataclass(frozen=True)
class CompiledPathWriteRule:
    """Compiled path-matching rule derived from one ``PATH``-policy route."""

    path_template: str
    methods: frozenset[str]
    path_regex: re.Pattern[str]
    param: str
    policy: CharacterWritePolicy


@dataclass(frozen=True)
class _CompiledRouteMatch:
    """Route-precedence entry preserving FastAPI's exact registration order."""

    path_regex: re.Pattern[str]
    path_rule: CompiledPathWriteRule | None


@dataclass(frozen=True)
class _RouteContainerWatch:
    """Lightweight structural fingerprint for one FastAPI/Starlette route container."""

    owner: Any
    routes: Any
    route_count: int
    router: Any
    routes_version: int | None


def _iter_route_match_items(
    routes: Any,
    prefix: str = "",
) -> Iterator[tuple[str, Any, Any]]:
    """Yield ordered leaf routes and ``Mount`` dispatch boundaries.

    Yields either ``("route", full_path_template, leaf_route)`` or
    ``("mount_barrier", mount_path_regex, None)``. Emitting a method-independent
    barrier right after each ``Mount``'s children preserves Starlette's dispatch
    boundary: requests matching a ``Mount`` prefix enter the mounted sub-app and
    never fall through to lower-precedence top-level routes on 404/405.
    """
    if not routes:
        return
    iter_contexts = getattr(fastapi_routing, "iter_route_contexts", None)
    entries = iter_contexts(routes) if iter_contexts is not None else routes
    for route in entries:
        route_path = getattr(route, "path", None) or ""
        if not route_path:
            context = getattr(route, "_route_context", None)
            route_path = (
                getattr(getattr(context, "starlette_route", None), "path", None) or ""
            )
        if isinstance(route_path, str) and route_path:
            full_path = f"{prefix.rstrip('/')}{route_path}" if prefix else route_path
        else:
            full_path = prefix
        underlying = getattr(route, "original_route", route)
        endpoint = getattr(route, "endpoint", None)
        if isinstance(underlying, Mount) and endpoint is None:
            nested_routes = getattr(underlying, "routes", None)
            if nested_routes:
                yield from _iter_route_match_items(nested_routes, prefix=full_path)
            barrier_template = f"{full_path.rstrip('/')}/{{path:path}}"
            yield "mount_barrier", compile_path(barrier_template)[0], None
            continue
        nested_routes = getattr(underlying, "routes", None)
        if nested_routes is not None and endpoint is None:
            yield from _iter_route_match_items(nested_routes, prefix=full_path)
            continue
        if isinstance(full_path, str) and full_path:
            yield "route", full_path, route


def _iter_http_routes(
    routes: Any,
    prefix: str = "",
) -> Iterator[tuple[str, Any]]:
    """Yield ``(full_path_template, leaf_route)`` across flat, tree-router, and Mount layouts."""
    for kind, path_or_regex, route in _iter_route_match_items(routes, prefix=prefix):
        if kind == "route":
            yield path_or_regex, route


def _collect_route_container_watches(
    app: Any,
) -> tuple[_RouteContainerWatch, ...] | None:
    """Collect O(containers) route-table watches so cache hits avoid walking all routes."""
    watches: list[_RouteContainerWatch] = []
    seen_route_ids: set[int] = set()

    def _visit(owner: Any, routes: Any, router: Any) -> bool:
        if routes is None:
            return True
        routes_id = id(routes)
        if routes_id in seen_route_ids:
            return True
        if getattr(owner, "routes", None) is not routes:
            return False
        try:
            route_count = len(routes)
        except TypeError:
            return False
        seen_route_ids.add(routes_id)
        watches.append(
            _RouteContainerWatch(
                owner=owner,
                routes=routes,
                route_count=route_count,
                router=router,
                routes_version=(
                    getattr(router, "_routes_version", None)
                    if router is not None
                    else None
                ),
            )
        )
        for item in routes:
            orig_router = getattr(item, "original_router", None)
            if orig_router is not None:
                if not _visit(
                    orig_router,
                    getattr(orig_router, "routes", None),
                    orig_router,
                ):
                    return False
                continue
            if getattr(item, "endpoint", None) is not None:
                continue
            underlying = getattr(item, "original_route", item)
            if isinstance(underlying, Mount):
                mount_routes = getattr(underlying, "routes", None)
                if mount_routes is not None:
                    if getattr(underlying, "routes", None) is mount_routes:
                        base_app = getattr(underlying, "_base_app", None)
                        mount_router = (
                            getattr(base_app, "router", None)
                            or base_app
                            or getattr(underlying, "router", None)
                        )
                        if not _visit(underlying, mount_routes, mount_router):
                            return False
                    elif mount_routes:
                        return False
                continue
            nested_app = getattr(underlying, "app", None)
            if nested_app is not None and hasattr(nested_app, "routes"):
                nested_routes = getattr(nested_app, "routes", None)
                nested_router = getattr(nested_app, "router", None) or nested_app
                if not _visit(nested_app, nested_routes, nested_router):
                    return False
            elif hasattr(underlying, "routes"):
                if not _visit(
                    underlying,
                    getattr(underlying, "routes", None),
                    getattr(underlying, "router", None) or underlying,
                ):
                    return False
        return True

    root_routes = getattr(app, "routes", None)
    if root_routes is None:
        return None
    if not _visit(app, root_routes, getattr(app, "router", None)):
        return None
    return tuple(watches)


class CharacterLifecycleGate:
    """Single lifecycle gate for foreground admission, drain, and release.

    All production container reads and writes go through ``SlotBinding.get()``
    so module-level ``monkeypatch.setattr`` / ``patch.object`` replacements in
    tests are observed immediately. Standalone instances created without
    bindings use self-owned containers for isolated unit testing.
    """

    def __init__(
        self,
        *,
        app: Any = None,
        app_binding: SlotBinding | None = None,
        validate_name_binding: SlotBinding | None = None,
        task_registry: CharacterTaskRegistry | None = None,
        task_registry_binding: SlotBinding | None = None,
        active_requests_binding: SlotBinding | None = None,
        request_events_binding: SlotBinding | None = None,
        deferred_time_managers_binding: SlotBinding | None = None,
        deferred_time_managers_lock_binding: SlotBinding | None = None,
        admitted_context_binding: SlotBinding | None = None,
        drain_timeout_binding: SlotBinding | None = None,
        background_tasks_binding: SlotBinding | None = None,
        time_manager_binding: SlotBinding | None = None,
        publication_admitted_binding: SlotBinding | None = None,
        publication_held_binding: SlotBinding | None = None,
        periodic_write_admitted_binding: SlotBinding | None = None,
        default_drain_timeout_seconds: float = 2.0,
    ) -> None:
        self._app = app
        self._app_binding = app_binding
        self._validate_name_binding = validate_name_binding
        self._task_registry = task_registry
        self._task_registry_binding = task_registry_binding
        self._active_requests_binding = active_requests_binding
        self._request_events_binding = request_events_binding
        self._deferred_time_managers_binding = deferred_time_managers_binding
        self._deferred_time_managers_lock_binding = deferred_time_managers_lock_binding
        self._admitted_context_binding = admitted_context_binding
        self._drain_timeout_binding = drain_timeout_binding
        self._background_tasks_binding = background_tasks_binding
        self._time_manager_binding = time_manager_binding
        self._publication_admitted_binding = publication_admitted_binding
        self._publication_held_binding = publication_held_binding
        self._periodic_write_admitted_binding = periodic_write_admitted_binding
        self._default_drain_timeout_seconds = default_drain_timeout_seconds

        # Active release depth per character (pure lifecycle-gate metadata).
        self._releasing_counts: dict[str, int] = {}
        # Only bounded background commits participate here. Unlike foreground
        # requests they must retire even on a release without a publication hold.
        self._periodic_writes: dict[str, set[asyncio.Future[None]]] = {}

        # Lazily compiled path-write rules derived from app.routes metadata.
        # Cache hits validate only O(routers/mounts) container watches with zero
        # route-tree traversal or per-request allocation.
        self._compiled_policy_generation: int = -1
        self._compiled_container_watches: tuple[_RouteContainerWatch, ...] | None = None
        self._compiled_path_rules: tuple[CompiledPathWriteRule, ...] = ()
        self._compiled_match_rules_by_method: dict[
            str, tuple[_CompiledRouteMatch, ...]
        ] = {}

        # Self-owned containers used only when constructed without bindings.
        self._owned_task_registry: CharacterTaskRegistry | None = (
            None
            if (task_registry is not None or task_registry_binding is not None)
            else CharacterTaskRegistry(lifecycle_gate=self)
        )
        self._owned_active_requests: dict[str, int] = {}
        self._owned_request_events: dict[str, asyncio.Event] = {}
        self._owned_deferred_time_managers: list[Any] = []
        self._owned_deferred_time_managers_lock = threading.Lock()
        self._owned_admitted_context: ContextVar[frozenset[str]] = ContextVar(
            "standalone_lifecycle_gate_admitted_context",
            default=frozenset(),
        )
        self._owned_background_tasks: set[asyncio.Task] = set()
        self._owned_time_manager: Any = None

    @classmethod
    def bind_memory_server(
        cls,
        *,
        runtime_module: Any,
        review_module: Any = "app.memory_server.review",
    ) -> "CharacterLifecycleGate":
        """Build the production gate late-bound to ``runtime`` and ``review``."""
        return cls(
            app_binding=SlotBinding(runtime_module, "app"),
            validate_name_binding=SlotBinding(
                runtime_module, "validate_character_name_param",
            ),
            task_registry_binding=SlotBinding(
                review_module, "task_registry", import_if_missing=True,
            ),
            active_requests_binding=SlotBinding(
                runtime_module, "_active_character_requests",
            ),
            request_events_binding=SlotBinding(
                runtime_module, "_active_character_request_events",
            ),
            deferred_time_managers_binding=SlotBinding(
                runtime_module, "_deferred_time_managers",
            ),
            deferred_time_managers_lock_binding=SlotBinding(
                runtime_module, "_deferred_time_managers_lock",
            ),
            admitted_context_binding=SlotBinding(
                runtime_module, "_admitted_character_context",
            ),
            drain_timeout_binding=SlotBinding(
                runtime_module, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS",
            ),
            background_tasks_binding=SlotBinding(
                runtime_module, "_BACKGROUND_TASKS",
            ),
            time_manager_binding=SlotBinding(
                runtime_module, "time_manager",
            ),
            publication_admitted_binding=SlotBinding(
                runtime_module, "_is_character_publication_admitted",
            ),
            publication_held_binding=SlotBinding(
                review_module, "is_character_publication_held", import_if_missing=True,
            ),
            periodic_write_admitted_binding=SlotBinding(
                review_module,
                "is_character_periodic_write_admitted",
                import_if_missing=True,
            ),
        )

    # ── Dynamic container accessors (never cached) ───────────────────────

    def _current_app(self) -> Any:
        if self._app_binding is not None:
            return self._app_binding.get(None)
        return self._app

    def _validate_character_name(self, raw_name: str) -> str:
        validator = (
            self._validate_name_binding.get()
            if self._validate_name_binding is not None
            else validate_character_name_param
        )
        return validator(raw_name)

    # ── Declarative route write-policy compilation & matching ────────────

    def invalidate_compiled_routes(self) -> None:
        """Drop cached compiled route rules so the next lookup recompiles."""
        self._compiled_policy_generation = -1
        self._compiled_container_watches = None
        self._compiled_path_rules = ()
        self._compiled_match_rules_by_method = {}

    def _is_route_cache_fresh(self, app: Any) -> bool:
        """Return True iff the bound app's router containers are unchanged."""
        watches = self._compiled_container_watches
        if not watches or watches[0].owner is not app:
            return False
        if self._compiled_policy_generation != _POLICY_GENERATION:
            return False
        for watch in watches:
            if getattr(watch.owner, "routes", None) is not watch.routes:
                return False
            if len(watch.routes) != watch.route_count:
                return False
            if (
                watch.router is not None
                and getattr(watch.router, "_routes_version", None)
                != watch.routes_version
            ):
                return False
        return True

    def _ensure_compiled_route_rules(
        self,
    ) -> tuple[
        tuple[CompiledPathWriteRule, ...],
        dict[str, tuple[_CompiledRouteMatch, ...]],
    ]:
        """Compile and cache PATH rules plus exact-order route match tables."""
        app = self._current_app()
        if app is None:
            return (), {}
        if self._is_route_cache_fresh(app):
            return (
                self._compiled_path_rules,
                self._compiled_match_rules_by_method,
            )

        policy_generation = _POLICY_GENERATION
        watches = _collect_route_container_watches(app)
        ordered_items = tuple(_iter_route_match_items(getattr(app, "routes", None)))

        path_rules: list[CompiledPathWriteRule] = []
        compiled_sequence: list[
            tuple[frozenset[str] | None, _CompiledRouteMatch]
        ] = []
        all_methods: set[str] = set()

        for kind, path_or_regex, route in ordered_items:
            if kind == "mount_barrier":
                compiled_sequence.append(
                    (
                        None,
                        _CompiledRouteMatch(
                            path_regex=path_or_regex,
                            path_rule=None,
                        ),
                    )
                )
                continue

            full_path = path_or_regex
            methods = frozenset(
                str(m).upper()
                for m in (getattr(route, "methods", None) or ())
                if m and str(m).upper() != "OPTIONS"
            )
            if not methods:
                continue
            path_regex = (
                getattr(route, "path_regex", None)
                if full_path == getattr(route, "path", None)
                else None
            )
            if path_regex is None:
                path_regex = compile_path(full_path)[0]
            if path_regex is None:
                continue

            endpoint = getattr(route, "endpoint", None)
            policy = get_route_write_policy(endpoint)
            compiled_path_rule: CompiledPathWriteRule | None = None
            if policy is not None and policy.mode is CharacterWriteMode.PATH:
                param = policy.param
                if not param or param not in getattr(path_regex, "groupindex", {}):
                    raise ValueError(
                        f"Route {full_path!r} declares PATH write policy for "
                        f"missing path parameter {param!r}"
                    )
                compiled_path_rule = CompiledPathWriteRule(
                    path_template=full_path,
                    methods=methods,
                    path_regex=path_regex,
                    param=param,
                    policy=policy,
                )
                path_rules.append(compiled_path_rule)

            all_methods.update(methods)
            compiled_sequence.append(
                (
                    methods,
                    _CompiledRouteMatch(
                        path_regex=path_regex,
                        path_rule=compiled_path_rule,
                    ),
                )
            )

        by_method: dict[str, list[_CompiledRouteMatch]] = {
            method_name: [] for method_name in all_methods
        }
        for methods_or_none, entry in compiled_sequence:
            target_methods = all_methods if methods_or_none is None else methods_or_none
            for method_name in target_methods:
                by_method[method_name].append(entry)

        compiled_paths = tuple(path_rules)
        compiled_by_method = {
            method_name: tuple(entries)
            for method_name, entries in by_method.items()
        }
        self._compiled_policy_generation = policy_generation
        self._compiled_container_watches = watches
        self._compiled_path_rules = compiled_paths
        self._compiled_match_rules_by_method = compiled_by_method
        return compiled_paths, compiled_by_method

    def compiled_path_write_rules(self) -> tuple[CompiledPathWriteRule, ...]:
        """Return lazily compiled ``PATH`` write rules for the bound FastAPI app."""
        compiled_paths, _ = self._ensure_compiled_route_rules()
        return compiled_paths

    def match_path_write(self, path: str, method: str) -> str | None:
        """Resolve normalized character name if ``(path, method)`` has a PATH write policy.

        Matches routes in exact FastAPI registration order so an earlier
        ``EXEMPT``/``BODY``/un-annotated literal route never falls through to a
        lower-precedence parameterized ``PATH`` route.
        """
        normalized_method = (method or "").upper()
        if not path or not normalized_method:
            return None
        _, by_method = self._ensure_compiled_route_rules()
        for entry in by_method.get(normalized_method, ()):
            match = entry.path_regex.match(path)
            if match is None:
                continue
            path_rule = entry.path_rule
            if path_rule is None:
                return None
            raw_name = match.groupdict().get(path_rule.param)
            if not raw_name:
                return None
            # Endpoints normalize via validate_character_name_param before character I/O;
            # admission must key on the exact same normalized name.
            try:
                return self._validate_character_name(raw_name)
            except HTTPException:
                return None
        return None

    def derived_scoped_write_ops(
        self,
        *,
        prefix: str = "/internal/memory/",
    ) -> frozenset[str]:
        """Derive ``POST <prefix>{<param>}/<op>`` operation names from route policies."""
        normalized_prefix = prefix if prefix.endswith("/") else f"{prefix}/"
        ops: set[str] = set()
        for rule in self.compiled_path_write_rules():
            if "POST" not in rule.methods:
                continue
            if not rule.path_template.startswith(normalized_prefix):
                continue
            remainder = rule.path_template[len(normalized_prefix):]
            first, sep, operation = remainder.partition("/")
            if not sep or not operation:
                continue
            if first == f"{{{rule.param}}}" or (
                first.startswith(f"{{{rule.param}:") and first.endswith("}")
            ):
                ops.add(operation)
        return frozenset(ops)

    def iter_route_write_policies(
        self,
    ) -> tuple[tuple[str, frozenset[str], Any, CharacterWritePolicy | None], ...]:
        """Snapshot ``(path, methods, endpoint, policy)`` across all HTTP routes."""
        app = self._current_app()
        if app is None:
            return ()
        snapshot: list[tuple[str, frozenset[str], Any, CharacterWritePolicy | None]] = []
        for full_path, route in _iter_http_routes(getattr(app, "routes", None)):
            methods = frozenset(
                str(m).upper()
                for m in (getattr(route, "methods", None) or ())
                if m
            )
            endpoint = getattr(route, "endpoint", None)
            snapshot.append(
                (full_path, methods, endpoint, get_route_write_policy(endpoint))
            )
        return tuple(snapshot)

    def _get_task_registry(self) -> CharacterTaskRegistry:
        if self._task_registry_binding is not None:
            return self._task_registry_binding.get()
        if self._task_registry is not None:
            return self._task_registry
        assert self._owned_task_registry is not None
        return self._owned_task_registry

    def _active_requests(self) -> dict[str, int]:
        if self._active_requests_binding is not None:
            return self._active_requests_binding.get()
        return self._owned_active_requests

    def _request_events(self) -> dict[str, asyncio.Event]:
        if self._request_events_binding is not None:
            return self._request_events_binding.get()
        return self._owned_request_events

    def _deferred_time_managers(self) -> list[Any]:
        if self._deferred_time_managers_binding is not None:
            return self._deferred_time_managers_binding.get()
        return self._owned_deferred_time_managers

    def _deferred_time_managers_lock(self) -> threading.Lock:
        if self._deferred_time_managers_lock_binding is not None:
            return self._deferred_time_managers_lock_binding.get()
        return self._owned_deferred_time_managers_lock

    def _admitted_context(self) -> ContextVar[frozenset[str]]:
        if self._admitted_context_binding is not None:
            return self._admitted_context_binding.get()
        return self._owned_admitted_context

    def _drain_timeout_seconds(self) -> float:
        if self._drain_timeout_binding is not None:
            return float(self._drain_timeout_binding.get())
        return self._default_drain_timeout_seconds

    def _background_tasks(self) -> set[asyncio.Task]:
        if self._background_tasks_binding is not None:
            return self._background_tasks_binding.get()
        return self._owned_background_tasks

    def _current_time_manager(self) -> Any:
        if self._time_manager_binding is not None:
            return self._time_manager_binding.get(None)
        return self._owned_time_manager

    # ── Lifecycle phase & admission predicates ───────────────────────────

    def is_publication_held(self, character_name: str) -> bool:
        """Return whether ``character_name`` is currently under a publication hold."""
        if self._publication_held_binding is not None:
            checker = self._publication_held_binding.get()
            return bool(checker(character_name))
        return self._get_task_registry().is_publication_held(character_name)

    def is_retired(self, character_name: str) -> bool:
        """Return whether ``character_name`` is currently retired from derived tasks."""
        return self._get_task_registry().is_retired(character_name)

    def is_publication_admitted(self, character_name: str) -> bool:
        """Return whether new writes may open storage for ``character_name``."""
        return not self.is_publication_held(character_name)

    def _check_publication_admitted(self, character_name: str) -> bool:
        if self._publication_admitted_binding is not None:
            checker = self._publication_admitted_binding.get()
            return bool(checker(character_name))
        return self.is_publication_admitted(character_name)

    def is_periodic_write_admitted(self, character_name: str) -> bool:
        """Return whether optional/periodic writes are admitted for ``character_name``."""
        if self._periodic_write_admitted_binding is not None:
            checker = self._periodic_write_admitted_binding.get()
            return bool(checker(character_name))
        return self._get_task_registry().is_periodic_write_admitted(character_name)

    @contextmanager
    def periodic_write(self, name: str) -> Iterator[bool]:
        """Register a commit before its first await. Keep it until physical I/O ends.

        Admission, registration and release run on the same event loop. Callers
        must shield worker-backed transactions through cancellation and must
        never hold this lease across model calls or the whole periodic scan.
        """
        key = self._validate_character_name(name)
        if self._releasing_counts.get(key) or not self.is_periodic_write_admitted(name):
            yield False
            return
        done = asyncio.get_running_loop().create_future()
        active = self._periodic_writes.setdefault(key, set())
        active.add(done)
        try:
            yield True
        finally:
            active.remove(done)
            if not active:
                self._periodic_writes.pop(key)
            done.set_result(None)

    async def wait_for_periodic_writes(self, name: str, deadline: float) -> bool:
        """Called after retirement. A timeout must not cancel a writer or its signal."""
        pending = self._periodic_writes.get(name)
        if not pending:
            return True
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        _, unfinished = await asyncio.wait(tuple(pending), timeout=remaining)
        return not unfinished

    def is_in_admitted_context(self, character_name: str) -> bool:
        """Return whether the current task holds an active admission lease."""
        return character_name in self._admitted_context().get()

    def is_engine_admitted(self, character_name: str) -> bool:
        """Allow a request admitted before a publication hold to finish."""
        return (
            self.is_in_admitted_context(character_name)
            or self._check_publication_admitted(character_name)
        )

    def phase_of(self, character_name: str) -> CharacterLifecyclePhase:
        """Return the current lifecycle phase derived from live gate state."""
        if self._releasing_counts.get(character_name, 0) > 0:
            return CharacterLifecyclePhase.RELEASING
        if self.is_publication_held(character_name):
            return CharacterLifecyclePhase.PUBLICATION_HELD
        if self.is_retired(character_name):
            return CharacterLifecyclePhase.RETIRED
        return CharacterLifecyclePhase.LIVE

    @contextmanager
    def releasing_character(self, character_name: str) -> Iterator[None]:
        """Mark ``character_name`` as actively draining/releasing within this block."""
        self._releasing_counts[character_name] = (
            self._releasing_counts.get(character_name, 0) + 1
        )
        try:
            yield
        finally:
            remaining = self._releasing_counts.get(character_name, 0) - 1
            if remaining > 0:
                self._releasing_counts[character_name] = remaining
            else:
                self._releasing_counts.pop(character_name, None)

    # ── Foreground request admission & race-free drain ───────────────────

    def begin_foreground_request(
        self,
        character_name: str,
    ) -> Token[frozenset[str]] | None:
        """Atomically admit one foreground request before its first await."""
        if not self._check_publication_admitted(character_name):
            return None
        active = self._active_requests()
        active[character_name] = active.get(character_name, 0) + 1
        ctx_var = self._admitted_context()
        return ctx_var.set(ctx_var.get() | {character_name})

    def end_foreground_request(
        self,
        character_name: str,
        context_token: Token[frozenset[str]],
    ) -> None:
        """Release one admitted foreground request and wake drain waiters on zero."""
        self._admitted_context().reset(context_token)
        self.finish_foreground_request(character_name)

    def finish_foreground_request(self, character_name: str) -> None:
        """Decrement active foreground writes; atomically pop and set event on 1->0."""
        active = self._active_requests()
        remaining = active.get(character_name, 0) - 1
        if remaining > 0:
            active[character_name] = remaining
            return
        active.pop(character_name, None)
        event = self._request_events().pop(character_name, None)
        if event is not None:
            event.set()

    @contextmanager
    def admit_foreground_write(self, character_name: str) -> Iterator[bool]:
        """Context manager admitting one foreground write request."""
        context_token = self.begin_foreground_request(character_name)
        if context_token is None:
            yield False
            return
        try:
            yield True
        finally:
            self.end_foreground_request(character_name, context_token)

    @contextmanager
    def optional_character_write(self, name: str) -> Iterator[bool]:
        """Count a read's optional JSON work without admitting new engine access."""
        if not self.is_periodic_write_admitted(name):
            yield False
            return
        active = self._active_requests()
        active[name] = active.get(name, 0) + 1
        try:
            yield True
        finally:
            self.finish_foreground_request(name)

    async def acquire_within_deadline(
        self,
        lock: asyncio.Lock,
        deadline: float,
    ) -> bool:
        """Acquire one asyncio lock without exceeding ``deadline``."""
        loop = asyncio.get_running_loop()
        if deadline <= loop.time():
            return False
        try:
            async with asyncio.timeout_at(deadline):
                await lock.acquire()
        except TimeoutError:
            return False
        if loop.time() >= deadline:
            lock.release()
            return False
        return True

    async def wait_for_foreground_requests(
        self,
        character_name: str,
        deadline: float | None = None,
    ) -> bool:
        """Drain admitted foreground writes without calling ``event.clear()``.

        Events are created lazily on the current running loop only while active
        requests remain positive, and are popped and signaled atomically in
        ``finish_foreground_request`` when the count transitions ``1 -> 0``.
        """
        if self._active_requests().get(character_name, 0) <= 0:
            return True
        loop = asyncio.get_running_loop()
        if deadline is None:
            deadline = loop.time() + self._drain_timeout_seconds()
        if deadline <= loop.time():
            return False
        try:
            async with asyncio.timeout_at(deadline):
                while self._active_requests().get(character_name, 0) > 0:
                    events = self._request_events()
                    event = events.get(character_name)
                    event_loop = getattr(event, "_loop", None)
                    if (
                        event is None
                        or event.is_set()
                        or (event_loop is not None and event_loop is not loop)
                    ):
                        event = asyncio.Event()
                        events[character_name] = event
                    if self._active_requests().get(character_name, 0) <= 0:
                        break
                    await event.wait()
        except TimeoutError:
            return False
        return True

    # ── Detached background tasks (never inherit admission lease) ────────

    def spawn_detached_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
        """Create a background task with empty admission context and strong ref."""
        return spawn_detached_task_with_context(
            coro,
            admitted_context=self._admitted_context(),
            background_tasks=self._background_tasks(),
            track_task=self.track_background_task,
        )

    def track_background_task(self, task: asyncio.Task) -> asyncio.Task:
        """Keep detached work alive and log unhandled exceptions on completion."""
        return track_detached_background_task(
            task,
            self._background_tasks(),
            current_tasks_getter=self._background_tasks,
        )

    # ── Deferred TimeIndexedMemory bookkeeping & engine disposal ─────────
    # Pure-memory lock order DAG (never held across await or SQLite I/O):
    #   TimeIndexedMemory._get_engine_lock
    #     -> _deferred_time_managers_lock
    #     -> TimeIndexedMemory._state_guard

    def retrack_deferred_time_manager(self, manager: Any) -> None:
        """Re-register an evicted non-current TimeIndexedMemory when an open begins or completes."""
        with self._deferred_time_managers_lock():
            if manager is self._current_time_manager():
                return
            deferred = self._deferred_time_managers()
            if any(existing is manager for existing in deferred):
                return
            deferred.append(manager)

    def _ensure_time_manager_retrack_hook(self, manager: Any) -> None:
        """Attach the late-open retracking callback onto a real TimeIndexedMemory if unset."""
        time_mgr_type = _get_time_indexed_memory_type()
        if (
            time_mgr_type is not None
            and isinstance(manager, time_mgr_type)
            and getattr(manager, "_on_engine_opened", None) is None
        ):
            manager.set_on_engine_opened(self.retrack_deferred_time_manager)

    @staticmethod
    def _is_deferred_time_manager_empty(manager: Any) -> bool:
        """Return True only when a deferred manager explicitly reports zero active engines.

        Strict ``is False`` avoids evicting unconfigured ``MagicMock`` stand-ins
        or custom stubs that do not implement ``has_active_engines()``.
        """
        checker = getattr(manager, "has_active_engines", None)
        if not callable(checker):
            return False
        return checker() is False

    def _prune_empty_deferred_time_managers_unlocked(self) -> int:
        """Evict empty deferred TimeIndexedMemory generations in place.

        Caller must hold ``self._deferred_time_managers_lock()``. Reads the
        deferred list dynamically via ``SlotBinding`` and mutates it in place so
        facade aliases and test list references stay synchronized.
        """
        deferred = self._deferred_time_managers()
        if not deferred:
            return 0
        current = self._current_time_manager()
        kept: list[Any] = []
        for manager in deferred:
            self._ensure_time_manager_retrack_hook(manager)
            if manager is current or not self._is_deferred_time_manager_empty(manager):
                kept.append(manager)
        evicted = len(deferred) - len(kept)
        if evicted:
            deferred[:] = kept
            logger.debug(
                "[MemoryServer] 已回收 %d 个空的旧代次 TimeIndexedMemory 实例（剩余 %d 个）",
                evicted,
                len(kept),
            )
        return evicted

    def prune_empty_deferred_time_managers(self) -> int:
        """Thread-safe entry point to evict empty deferred TimeIndexedMemory generations."""
        with self._deferred_time_managers_lock():
            return self._prune_empty_deferred_time_managers_unlocked()

    def defer_time_manager_cleanup(self, manager: Any) -> None:
        """Retain an old TimeIndexedMemory generation until pruned or process shutdown."""
        if manager is None:
            return
        added = False
        with self._deferred_time_managers_lock():
            self._ensure_time_manager_retrack_hook(manager)
            deferred = self._deferred_time_managers()
            if not any(existing is manager for existing in deferred):
                deferred.append(manager)
                added = True
        if added:
            logger.info("[MemoryServer] 旧的 TimeIndexedMemory 已加入延迟清理队列")

    def dispose_character_engines_across_generations(
        self,
        character_name: str,
    ) -> tuple[int, int]:
        """Dispose one character's SQLite engines across current and deferred managers.

        Captures the generation snapshot under ``_deferred_time_managers_lock``
        before any synchronous disposal I/O, and evicts empty deferred
        generations in place afterward (re-tracking automatically if an
        in-flight holder later opens an engine on an evicted generation).
        """
        managers: list[Any] = []
        seen: set[int] = set()
        with self._deferred_time_managers_lock():
            current = self._current_time_manager()
            deferred_snapshot = tuple(self._deferred_time_managers())
            for manager in deferred_snapshot:
                self._ensure_time_manager_retrack_hook(manager)
        for manager in (current, *deferred_snapshot):
            if manager is None or id(manager) in seen:
                continue
            seen.add(id(manager))
            managers.append(manager)

        released_count = 0
        errors: list[tuple[int, Exception]] = []
        try:
            for index, manager in enumerate(managers):
                try:
                    if manager.dispose_engine(character_name, retain_on_failure=True):
                        released_count += 1
                except Exception as exc:
                    errors.append((index, exc))
        finally:
            self.prune_empty_deferred_time_managers()

        if errors:
            summary = ", ".join(
                f"manager[{index}]={type(exc).__name__}: {exc}"
                for index, exc in errors
            )
            raise RuntimeError(
                f"failed to dispose character engines: {summary}"
            ) from errors[0][1]

        return len(managers), released_count

    def drain_time_managers_for_shutdown(self) -> list[Any]:
        """Prune empty deferred generations, drain the queue, and include current time_manager."""
        managers_to_cleanup: list[Any] = []
        with self._deferred_time_managers_lock():
            self._prune_empty_deferred_time_managers_unlocked()
            deferred = self._deferred_time_managers()
            managers_to_cleanup.extend(deferred)
            deferred[:] = []
            current = self._current_time_manager()
            if current is not None and all(
                existing is not current for existing in managers_to_cleanup
            ):
                managers_to_cleanup.append(current)
        return managers_to_cleanup
