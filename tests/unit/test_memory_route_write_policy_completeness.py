# -*- coding: utf-8 -*-
"""Completeness, structural, and AST guard tests for declarative route write policies."""

from __future__ import annotations

import ast
import asyncio
import inspect
from pathlib import Path
import textwrap
from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel
import pytest

from app import memory_server
from app.memory_server import (
    browser_routes,
    external_import_routes,
    refine_loops,
    review,
    routes,
    runtime,
)
from app.memory_server.lifecycle_gate import (
    CHARACTER_WRITE_POLICY_ATTR,
    CharacterLifecycleGate,
    CharacterWriteMode,
    CharacterWritePolicy,
    character_write_policy,
    get_route_write_policy,
)
from app.memory_server.task_registry import CharacterTaskKind, CharacterTaskRegistry, SlotBinding

_FASTAPI_DOC_PATHS = frozenset({
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
})

_MUTATING_HTTP_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})

_EXPECTED_SCOPED_WRITE_OPS = frozenset({
    "scoped_facts",
    "scoped_history",
    "scoped_forget",
    "scoped_mentions",
    "visit_facts",
    "owner_dm_extract",
    "theater/forget",
    "theater/retract",
    "habitual_phrases/recompute",
    "legacy_dedup/restore",
    "legacy_ingame_cleanup/restore",
    "experiences/upsert",
})

_EXPECTED_BODY_WRITE_PATHS = frozenset({
    "/internal/memory/browser/persona/edit",
    "/internal/memory/browser/persona/flags",
    "/internal/memory/browser/persona/archive",
    "/internal/memory/browser/persona/restore_version",
    "/internal/memory/browser/correction/resolve",
    "/internal/memory/browser/reflection/review",
    "/internal/memory/browser/fact/edit",
    "/internal/memory/browser/fact/archive",
    "/internal/memory/browser/duplicate/merge",
    "/internal/memory/browser/directive/add",
    "/internal/memory/browser/directive/remove",
    "/internal/memory/import_external_markdown",
})

# Direct character-storage write helpers that must never appear inside an
# un-annotated or read-only EXEMPT GET handler.
_FORBIDDEN_GET_CHARACTER_WRITE_CALLS = frozenset({
    "atomic_write_json",
    "atomic_write_json_async",
    "atomic_write_text",
    "atomic_write_text_async",
    "asave_persona",
    "save_persona",
    "asave_facts",
    "apersist_scoped_facts",
    "_apersist_new_facts",
    "aupsert_experience",
    "aedit_fact",
    "aarchive_fact",
    "amerge_duplicate",
    "arecord_mentions",
    "arecord_surfaced",
    "aensure_persona",
    "aget_private_persona_snapshot",
    "acreate_snapshot",
    "arestore_snapshot",
    "adelete_snapshot",
    "update_history",
    "astore_conversation",
    "aappend_pending",
    "aadd_directive",
    "aremove_directive",
    "amark_surfaced",
    "amark_clarification_surfaced",
    "record_character_prompt_locale",
    "record_character_prompt_locale_state",
    "record_theater_story_forget",
    "forget_theater_story",
    "aupdate_suppressions",
})

# Explicitly documented EXEMPT GET handlers that perform a best-effort side
# refresh strictly wrapped in ``guard_render_writes(runtime._optional_character_write)``.
_GUARDED_OPTIONAL_WRITE_EXEMPT_GETS: dict[str, frozenset[str]] = {
    "/get_settings/{lanlan_name}": frozenset({"aupdate_suppressions"}),
}


def _callee_names(func) -> set[str]:
    """Return every direct function or method name invoked inside ``func``."""
    source = textwrap.dedent(inspect.getsource(func))
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            if isinstance(target, ast.Attribute):
                names.add(target.attr)
            elif isinstance(target, ast.Name):
                names.add(target.id)
    return names


def _app_route_policies():
    """Return all non-OpenAPI HTTP route policy entries on ``runtime.app``."""
    return [
        entry
        for entry in runtime.lifecycle_gate.iter_route_write_policies()
        if entry[0] not in _FASTAPI_DOC_PATHS
    ]


@pytest.mark.unit
def test_every_non_get_and_character_param_route_declares_write_policy():
    """Every mutating or character-parameterized route must declare a write policy."""
    missing: list[tuple[str, tuple[str, ...]]] = []
    unannotated: list[tuple[str, frozenset[str]]] = []

    for path, methods, _endpoint, policy in _app_route_policies():
        has_char_param = "{lanlan_name}" in path or "{character_name}" in path
        is_mutating = bool(methods & _MUTATING_HTTP_METHODS)
        if policy is None:
            unannotated.append((path, methods))
            if has_char_param or is_mutating:
                missing.append((path, tuple(sorted(methods))))

    assert missing == [], f"Routes missing @character_write_policy: {missing}"
    # Un-annotated routes may only be global read-only GET endpoints.
    for path, methods in unannotated:
        assert methods <= {"GET", "HEAD"}, f"Non-GET route {path} ({methods}) lacks policy"
        assert "{lanlan_name}" not in path and "{character_name}" not in path
    unannotated_paths = {path for path, _ in unannotated}
    assert "/health" in unannotated_paths
    assert "/summary_health" in unannotated_paths


@pytest.mark.unit
def test_path_write_policies_compile_and_match_normalized_character_names():
    """Every PATH route compiles cleanly and normalizes character names via gate."""
    probe_name = "策略探针角色"
    path_rules = runtime.lifecycle_gate.compiled_path_write_rules()
    assert len(path_rules) >= 25

    matched_paths: set[tuple[str, str]] = set()
    for rule in path_rules:
        assert f"{{{rule.param}}}" in rule.path_template
        assert rule.param in rule.path_regex.groupindex
        probe_path = rule.path_template.replace(f"{{{rule.param}}}", probe_name)
        padded_path = rule.path_template.replace(f"{{{rule.param}}}", f" {probe_name} ")
        invalid_path = rule.path_template.replace(f"{{{rule.param}}}", "..bad..")

        for method in rule.methods:
            assert runtime.lifecycle_gate.match_path_write(probe_path, method) == probe_name
            assert runtime._character_write_name_from_path(probe_path, method) == probe_name
            assert runtime.lifecycle_gate.match_path_write(padded_path, method) == probe_name
            assert runtime.lifecycle_gate.match_path_write(invalid_path, method) is None
            matched_paths.add((rule.path_template, method))

        wrong_method = "DELETE" if "DELETE" not in rule.methods else "PATCH"
        assert runtime.lifecycle_gate.match_path_write(probe_path, wrong_method) is None

    assert ("/internal/memory/{lanlan_name}/persona", "GET") in matched_paths
    assert ("/replay_character_outbox/{lanlan_name}", "POST") in matched_paths
    assert ("/prompt-locale/{lanlan_name}", "PUT") in matched_paths


@pytest.mark.unit
def test_body_write_policies_validate_request_model_and_call_admit_foreground_write():
    """Every BODY route must admit writes via lifecycle_gate and declare its body field."""
    body_routes = [
        (path, methods, endpoint, policy)
        for path, methods, endpoint, policy in _app_route_policies()
        if policy is not None and policy.mode is CharacterWriteMode.BODY
    ]
    assert {path for path, _, _, _ in body_routes} == _EXPECTED_BODY_WRITE_PATHS

    for path, methods, endpoint, policy in body_routes:
        assert policy.param == "character_name"
        calls = _callee_names(endpoint)
        assert "admit_foreground_write" in calls, (
            f"BODY route {path} ({endpoint.__name__}) must call admit_foreground_write"
        )
        assert "_begin_character_request" not in calls
        assert "_end_character_request" not in calls

        # Verify at least one BaseModel parameter carries the declared body param.
        sig = inspect.signature(endpoint)
        model_fields: set[str] = set()
        for param in sig.parameters.values():
            ann = param.annotation
            if isinstance(ann, type) and issubclass(ann, BaseModel):
                model_fields.update(ann.model_fields.keys())
        assert policy.param in model_fields, (
            f"BODY route {path} missing {policy.param!r} on request model fields {model_fields}"
        )

        # Middleware path matcher must leave BODY routes to handler-level admission.
        for method in methods:
            assert runtime.lifecycle_gate.match_path_write(path, method) is None


@pytest.mark.unit
def test_exempt_write_policies_have_reasons_and_are_not_path_fenced():
    """Every EXEMPT route carries a non-empty reason and is never matched by path fence."""
    exempt_routes = [
        (path, methods, endpoint, policy)
        for path, methods, endpoint, policy in _app_route_policies()
        if policy is not None and policy.mode is CharacterWriteMode.EXEMPT
    ]
    assert len(exempt_routes) >= 40

    for path, methods, _endpoint, policy in exempt_routes:
        assert policy.param is None
        assert policy.reason.strip() != ""
        probe_path = (
            path.replace("{lanlan_name}", "豁免探针")
            .replace("{character_name}", "豁免探针")
            .replace("{query}", "probe")
            .replace("{uid}", "0" * 32)
        )
        for method in methods:
            assert runtime.lifecycle_gate.match_path_write(probe_path, method) is None


@pytest.mark.unit
def test_unannotated_and_readonly_get_routes_have_no_direct_character_writes():
    """AST guard: un-annotated and EXEMPT GET routes cannot invoke direct character writers."""
    unannotated_paths: list[str] = []
    exempt_get_paths: list[str] = []

    for path, methods, endpoint, policy in _app_route_policies():
        if "GET" not in methods:
            continue
        if policy is not None and policy.mode in {
            CharacterWriteMode.PATH,
            CharacterWriteMode.BODY,
        }:
            continue
        if not getattr(endpoint, "__module__", "").startswith("app.memory_server."):
            continue

        calls = _callee_names(endpoint)
        if policy is None:
            unannotated_paths.append(path)
            forbidden = calls & _FORBIDDEN_GET_CHARACTER_WRITE_CALLS
            assert not forbidden, (
                f"Un-annotated GET route {path} ({endpoint.__name__}) invokes "
                f"character write helper(s): {sorted(forbidden)}"
            )
            assert "guard_render_writes" not in calls
        else:
            exempt_get_paths.append(path)
            allowed = _GUARDED_OPTIONAL_WRITE_EXEMPT_GETS.get(path, frozenset())
            forbidden = (calls & _FORBIDDEN_GET_CHARACTER_WRITE_CALLS) - allowed
            assert not forbidden, (
                f"EXEMPT GET route {path} ({endpoint.__name__}) invokes "
                f"unexpected write helper(s): {sorted(forbidden)}"
            )
            if allowed:
                assert "guard_render_writes" in calls, (
                    f"Guarded optional-write GET {path} must wrap writes in guard_render_writes"
                )

    assert len(unannotated_paths) >= 10, f"unannotated={unannotated_paths}"
    assert "/internal/knowledge/availability" in unannotated_paths
    assert len(exempt_get_paths) >= 15


@pytest.mark.unit
def test_runtime_scoped_write_ops_is_dynamically_derived_and_legacy_table_removed():
    """_CHARACTER_SCOPED_WRITE_OPS is derived dynamically; _CHARACTER_WRITE_ROUTES is gone."""
    assert not hasattr(runtime, "_CHARACTER_WRITE_ROUTES")
    assert "_CHARACTER_SCOPED_WRITE_OPS" not in runtime.__dict__
    assert "_CHARACTER_SCOPED_WRITE_OPS" in dir(runtime)

    ops = runtime._CHARACTER_SCOPED_WRITE_OPS
    assert isinstance(ops, frozenset)
    assert ops == _EXPECTED_SCOPED_WRITE_OPS
    assert ops == runtime.lifecycle_gate.derived_scoped_write_ops()


@pytest.mark.unit
def test_browser_and_import_routes_do_not_bypass_lifecycle_gate():
    """Legacy _admit_browser_character_write helper and raw begin/end calls are removed."""
    assert not hasattr(browser_routes, "_admit_browser_character_write")
    assert not hasattr(routes, "_admit_browser_character_write")

    pkg_dir = Path(memory_server.__file__).parent
    for filename in ("browser_routes.py", "external_import_routes.py"):
        tree = ast.parse((pkg_dir / filename).read_text(encoding="utf-8"))
        called_attrs = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert "_begin_character_request" not in called_attrs, filename
        assert "_end_character_request" not in called_attrs, filename


@pytest.mark.unit
def test_character_write_policy_validation_and_identity_preservation():
    """Policy dataclass validates mode contracts and decorator preserves function identity."""
    with pytest.raises(ValueError, match="non-empty reason"):
        CharacterWritePolicy(CharacterWriteMode.EXEMPT)
    with pytest.raises(ValueError, match="must not specify a param"):
        CharacterWritePolicy(CharacterWriteMode.EXEMPT, param="lanlan_name", reason="read-only")
    with pytest.raises(ValueError, match="non-empty param"):
        CharacterWritePolicy(CharacterWriteMode.PATH, param="   ")
    with pytest.raises(ValueError, match="non-empty param"):
        CharacterWritePolicy(CharacterWriteMode.BODY, param="")

    def _sample_handler():
        return "ok"

    decorated = character_write_policy(CharacterWriteMode.PATH)(_sample_handler)
    assert decorated is _sample_handler
    assert get_route_write_policy(_sample_handler) == CharacterWritePolicy(
        mode=CharacterWriteMode.PATH,
        param="lanlan_name",
    )


@pytest.mark.unit
def test_standalone_gate_derives_rules_respects_precedence_mounts_and_invalidates_cache():
    """Standalone gate honors FastAPI route precedence, Mounts, dynamic ops, and invalidation."""
    probe_app = FastAPI()
    gate = CharacterLifecycleGate(app=probe_app)

    @probe_app.post("/items/global")
    @character_write_policy(CharacterWriteMode.EXEMPT, reason="global action")
    async def _global_item():
        return {"ok": True}

    @probe_app.post("/items/{lanlan_name}")
    @character_write_policy(CharacterWriteMode.PATH)
    async def _char_item(lanlan_name: str):
        return {"name": lanlan_name}

    @probe_app.post("/internal/memory/{lanlan_name}/dynamic_op")
    @character_write_policy(CharacterWriteMode.PATH)
    async def _dynamic_op(lanlan_name: str):
        return {"name": lanlan_name}

    # Consecutive calls hit the compiled-rule cache without rebuilding.
    rules_first = gate.compiled_path_write_rules()
    rules_second = gate.compiled_path_write_rules()
    assert rules_first is rules_second

    # Earlier EXEMPT literal route wins over later parameterized PATH route.
    assert gate.match_path_write("/items/global", "POST") is None
    assert gate.match_path_write("/items/alice", "POST") == "alice"
    assert gate.match_path_write("/items/ alice ", "POST") == "alice"
    assert gate.match_path_write("/items/alice", "GET") is None
    assert gate.derived_scoped_write_ops() == frozenset({"dynamic_op"})
    assert gate.derived_scoped_write_ops(prefix="/internal/memory") == frozenset({"dynamic_op"})

    # Adding a new route invalidates the compiled rule cache automatically.
    @probe_app.post("/internal/memory/{lanlan_name}/nested/op2")
    @character_write_policy(CharacterWriteMode.PATH)
    async def _dynamic_op2(lanlan_name: str):
        return {"name": lanlan_name}

    rules_after_add = gate.compiled_path_write_rules()
    assert rules_after_add is not rules_first
    assert gate.match_path_write("/internal/memory/bob/nested/op2", "POST") == "bob"
    assert gate.derived_scoped_write_ops() == frozenset({"dynamic_op", "nested/op2"})

    # Tree-router APIRouter via include_router is traversed and matched.
    included_router = APIRouter(prefix="/included")

    @included_router.post("/write/{lanlan_name}")
    @character_write_policy(CharacterWriteMode.PATH)
    async def _included_write(lanlan_name: str):
        return {"name": lanlan_name}

    probe_app.include_router(included_router)
    assert gate.match_path_write("/included/write/dave", "POST") == "dave"
    assert gate.compiled_path_write_rules() is gate.compiled_path_write_rules()

    # Mounted sub-apps with custom path param names are compiled recursively.
    sub_app = FastAPI()

    @sub_app.post("/act/{character_name}")
    @character_write_policy(CharacterWriteMode.PATH, param="character_name")
    async def _mounted_action(character_name: str):
        return {"name": character_name}

    probe_app.mount("/mounted", sub_app)
    assert gate.match_path_write("/mounted/act/carol", "POST") == "carol"

    # Mutating a handler's policy attribute invalidates cache via signature check.
    setattr(
        _char_item,
        CHARACTER_WRITE_POLICY_ATTR,
        CharacterWritePolicy(CharacterWriteMode.EXEMPT, reason="disabled in test"),
    )
    assert gate.match_path_write("/items/alice", "POST") is None

    # A PATH policy referencing a non-existent path param fails loudly on compile.
    bad_app = FastAPI()
    bad_gate = CharacterLifecycleGate(app=bad_app)

    @bad_app.post("/broken/{other_param}")
    @character_write_policy(CharacterWriteMode.PATH, param="lanlan_name")
    async def _broken(other_param: str):
        return {"other": other_param}

    with pytest.raises(ValueError, match="missing path parameter"):
        bad_gate.compiled_path_write_rules()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_import_external_markdown_admits_via_lifecycle_gate_and_rejects_when_held(
    monkeypatch,
):
    """import_external_markdown uses lifecycle_gate.admit_foreground_write and returns 409 on hold."""
    name = "外部导入门控角色"
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    monkeypatch.setattr(external_import_routes, "_IMPORT_PROGRESS", {})

    req = external_import_routes.ExternalMemoryImportRequest(
        character_name=name,
        source_format="molili",
        imported_files=["USER.md"],
        candidates=[{"target": "persona", "entity": "master", "text": "hello"}],
    )

    # 1. Held character -> 409 cancelled JSONResponse without invoking importer.
    review._publication_held_derived_task_names.add(name)
    called = False

    async def _fake_importer(*_args, **_kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(
        external_import_routes,
        "_import_external_markdown",
        _fake_importer,
    )
    blocked = await external_import_routes.import_external_markdown(req)
    assert blocked.status_code == 409
    assert not called
    assert runtime._active_character_requests.get(name, 0) == 0

    # 2. Admitted character -> runs inside active foreground lease and cleans up ledger.
    review._publication_held_derived_task_names.discard(name)
    observed: dict[str, object] = {}

    async def _recording_importer(request_arg, progress_arg=None):
        observed["name"] = request_arg.character_name
        observed["active"] = runtime._active_character_requests.get(
            request_arg.character_name, 0
        )
        observed["admitted_ctx"] = runtime.lifecycle_gate.is_in_admitted_context(
            request_arg.character_name
        )
        if progress_arg is not None:
            progress_arg["stage"] = "done"
            external_import_routes._IMPORT_PROGRESS[request_arg.character_name] = progress_arg
        return {"imported": 1}

    monkeypatch.setattr(
        external_import_routes,
        "_import_external_markdown",
        _recording_importer,
    )
    result = await external_import_routes.import_external_markdown(req)
    assert result == {"imported": 1}
    assert observed == {
        "name": name,
        "active": 1,
        "admitted_ctx": True,
    }
    assert runtime._active_character_requests.get(name, 0) == 0
    assert external_import_routes._IMPORT_PROGRESS[name]["finished"] is True


@pytest.mark.unit
def test_refine_helper_requires_kind_and_drops_legacy_registry_branch():
    """#4924 tail (a): _run_tracked_refine_character requires kind and has no registry fallback."""
    sig = inspect.signature(refine_loops._run_tracked_refine_character)
    assert "kind" in sig.parameters
    assert sig.parameters["kind"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["kind"].default is inspect.Parameter.empty
    assert "registry" not in sig.parameters
    assert not hasattr(CharacterTaskRegistry, "resolve_single_slot_kind")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unbound_task_registry_shares_detached_spawn_isolation_and_rebind_cleanup():
    """#4924 tail (b): unbound CharacterTaskRegistry shares detached lease isolation & cleanup."""
    holder = SimpleNamespace(tasks=set())
    registry = CharacterTaskRegistry(
        background_tasks_binding=SlotBinding(holder, "tasks"),
    )
    name = "独立注册表角色"
    observed: dict[str, object] = {}
    proceed = asyncio.Event()

    async def _worker():
        observed["ctx"] = registry._owned_admitted_context.get()
        await proceed.wait()

    token = registry._owned_admitted_context.set(frozenset({name}))
    try:
        task = registry.spawn_for_character(
            CharacterTaskKind.PERSONA_REFINE,
            name,
            _worker(),
        )
        original_tasks = holder.tasks
        assert task in original_tasks
        # Simulate test monkeypatching the bound background tasks set mid-flight.
        replacement_tasks: set[asyncio.Task] = {task}
        holder.tasks = replacement_tasks
        proceed.set()
        await task
    finally:
        registry._owned_admitted_context.reset(token)

    assert observed["ctx"] == frozenset()
    assert task not in original_tasks
    assert task not in replacement_tasks
    assert registry.get_task(CharacterTaskKind.PERSONA_REFINE, name) is None
