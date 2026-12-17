"""SDK/real host boundaries; every project/package lives under tmp_path."""
from __future__ import annotations

from tests.utils.theater_prompt import prompt_payload

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Barrier, Event

import pytest

from services.theater_workshop.host import open_workshop, InProcessPackageGateway, NekoWorkshopModel, _with_workshop_watermark
from services.theater_workshop.sdk import WorkshopError, NumericV2RevisionConflictError, ModelReply
from services.theater_workshop.sdk.generation.numeric_v2 import NumericV2GenerationError
from services.theater.numeric_v2_registry import NumericV2PackageRegistry, NumericV2PackageExistsError
from services.theater.numeric_v2_store import numeric_v2_story_session_guard
from utils.cloudsave_runtime import MaintenanceModeError

from tests.process_isolation import child_process_env

from .numeric_v2_fixture import numeric_v2_story
from .test_numeric_v2_generation import _generation_setup, _quality_payload, _quality_reply
from .test_numeric_v2_names import NAMES, named_outline
from .test_staged_generation import staged_reply


class TestConfig:
    __test__ = False

    def __init__(self, root):
        self.app_docs_dir = Path(root) / "data"
        self.local_state_dir = Path(root) / "control"
        self.mode = "normal"
        self.names = dict(NAMES)

    def load_root_state(self):
        return {"mode": self.mode}

    def ensure_local_state_directory(self):
        self.local_state_dir.mkdir(parents=True, exist_ok=True)
        return True

    def load_characters(self):
        return {"当前猫娘": self.names["catgirl_name"],
                "猫娘": {self.names["catgirl_name"]: {"_reserved": {
                    "character_id": "character_" + "1" * 32}}},
                "主人": {"昵称": self.names["player_name"]}}


def fixed_model(messages, **options):
    return ModelReply(staged_reply(messages, options["operation"], named_outline()), "fixture-model",
                      {"prompt_tokens": 17, "completion_tokens": 23, "total_tokens": 40})


@pytest.fixture
def opened(tmp_path):
    config = TestConfig(tmp_path)
    host = open_workshop(config, model_call=fixed_model)
    yield host, config
    host.sdk.close()


def setup_project(sdk):
    project = sdk.create_project()
    return sdk.update_project(project["project_id"], base_revision=project["revision"],
        changes={"title": "旧信", "setup": _generation_setup()})


@pytest.mark.parametrize("path_kind", ["index", "node_id", "old_node_id"])
def test_native_generation_failure_preserves_story_and_repairs_only_rejected_scenes(opened, monkeypatch, path_kind):
    from services.theater_workshop.sdk import PackageError

    host, _ = opened
    sdk = host.sdk
    project = setup_project(sdk)
    project = sdk.update_project(project["project_id"], base_revision=project["revision"],
                                 changes={"story": numeric_v2_story()})
    original_compile = sdk._compiler.compile
    rejected = []
    calls = []
    scene_issues = [{
        "code": "invalid_native_field", "path": f"nodes[{index}].story_beat.opening_scene",
        "message": f"第{index + 1}幕开场尚未通过正式编译。",
    } for index in (1, 2)]

    def native_compile(story):
        if not rejected:
            rejected.append(True)
            if path_kind != "index":
                invalid_story = deepcopy(story)
                for index in (1, 2):
                    invalid_story["nodes"][index]["route_gates"][0]["transition_contract"]["fixed_entry_only"] = True
                try:
                    return original_compile(invalid_story)
                except PackageError as error:
                    scene_issues[:] = error.details["issues"]
                    assert [issue["path"].split(".")[1] for issue in scene_issues] == ["mainline_02", "mainline_03"]
                    raise
            raise PackageError("numeric_v2_compile_failed", {"issues": scene_issues})
        return original_compile(story)

    def model(messages, **options):
        context = prompt_payload(messages[1]["content"])
        index = context.get("chapter_index")
        calls.append((options["operation"], index))
        if options["operation"] == "numeric_v2_chapter_generation" and context["native_validation_issues"]:
            assert context["native_validation_issues"] == [scene_issues[index - 2]]
            assert context["issues"] == []
        return fixed_model(messages, **options)

    monkeypatch.setattr(sdk._compiler, "compile", native_compile)
    monkeypatch.setattr(sdk._generator, "_model_call", model)
    with pytest.raises(PackageError, match="numeric_v2_compile_failed"):
        sdk.generate(project["project_id"], base_revision=project["revision"])
    failed = sdk.get_project(project["project_id"])
    assert failed["story"] == project["story"]
    assert failed["revision"] == project["revision"]
    assert failed["generation_state"] == "failed"
    assert failed["generation_checkpoint"]["remaining_issue_count"] == 2
    checkpoint = sdk._store.generation_checkpoint(project["project_id"])
    assert checkpoint["repairs"] == [1, 2]
    if path_kind == "old_node_id":
        checkpoint.update(stage="frame", repairs=[])
        sdk._store.record_generation_checkpoint(
            project["project_id"], base_revision=project["revision"], checkpoint=checkpoint)
    calls.clear()
    recovered = sdk.generate(project["project_id"], base_revision=project["revision"])["project"]
    assert calls == [
        ("numeric_v2_chapter_generation", 2), ("numeric_v2_opening_state_extraction", None),
        ("numeric_v2_chapter_generation", 3), ("numeric_v2_opening_state_extraction", None),
    ]
    InProcessPackageGateway().compile(recovered["story"])
    assert recovered["generation_checkpoint"] is None


def test_legacy_outline_is_compiled_before_replacing_the_existing_story(opened):
    from services.theater_workshop.sdk import PackageError

    host, _ = opened
    sdk = host.sdk
    project = setup_project(sdk)
    project = sdk.update_project(project["project_id"], base_revision=project["revision"],
                                 changes={"story": numeric_v2_story()})
    outline = named_outline()
    outline["story_protagonist"]["motivation"] = "她希望先核对旧信的来源。" * 55
    sdk._store.record_generation_checkpoint(project["project_id"], base_revision=project["revision"],
        checkpoint={"candidate": outline, "cast_names": NAMES})
    with pytest.raises(PackageError, match="numeric_v2_compile_failed"):
        sdk.generate(project["project_id"], base_revision=project["revision"])
    failed = sdk.get_project(project["project_id"])
    assert failed["story"] == project["story"]
    assert failed["revision"] == project["revision"] and failed["generation_state"] == "failed"


@pytest.mark.parametrize("legacy_checkpoint", [False, True])
def test_native_frame_failure_resumes_frame_without_rewriting_completed_scenes(opened, monkeypatch, legacy_checkpoint):
    from services.theater_workshop.sdk import PackageError

    host, _ = opened
    sdk = host.sdk
    project = setup_project(sdk)
    outline = named_outline()
    outline["story_protagonist"]["motivation"] = "她希望先核对旧信的来源。" * 55
    calls = []

    def model(messages, **options):
        context = prompt_payload(messages[1]["content"])
        calls.append(options["operation"])
        if len(calls) == 1 and context.get("native_validation_issues"):
            assert context["native_validation_issues"][0]["path"] == "catgirl_binding.role_overlay"
            assert context["current_candidate"]["story_protagonist"]["motivation"] == "她希望先核对旧信的来源。" * 55
        return ModelReply(staged_reply(messages, options["operation"], outline), "fixture-model", {})

    monkeypatch.setattr(sdk._generator, "_model_call", model)
    with pytest.raises(PackageError, match="numeric_v2_compile_failed"):
        sdk.generate(project["project_id"], base_revision=project["revision"])
    checkpoint = sdk._store.generation_checkpoint(project["project_id"])
    if legacy_checkpoint:
        checkpoint["stage"] = "complete"
        sdk._store.record_generation_checkpoint(project["project_id"], base_revision=project["revision"], checkpoint=checkpoint)
    completed = deepcopy(checkpoint["candidate"])
    calls.clear()
    outline["story_protagonist"]["motivation"] = "核对旧信的来源。"
    completed["story_protagonist"]["motivation"] = outline["story_protagonist"]["motivation"]
    expected = sdk._generator._generation_result(title=project["title"], normalized_idea=project["setup"]["brief"],
        normalized_setup=project["setup"], candidate=completed, cast_names=checkpoint["cast_names"])
    # A repair reply may drift even while satisfying the structural frame contract.
    outline["world"]["background"] = "你在海港与旧识见面。"
    outline["story_protagonist"]["secret_or_wound"] = "她忘了自己的来历。"
    outline["player_role"]["identity"] = NAMES["player_name"] + "，海港的商人。"
    outline["tone"] = ["轻松"]
    outline["key_props"] = []
    recovered = sdk.generate(project["project_id"], base_revision=project["revision"])["project"]

    assert calls == ["numeric_v2_story_frame"]
    assert recovered["story"]["nodes"] == expected["story"]["nodes"]
    expected["story"]["meta"]["story_id"] = recovered["story"]["meta"]["story_id"]
    assert recovered["story"] == expected["story"]
    assert recovered["authoring"]["key_props"] == expected["key_props"]
    assert recovered["setup"]["tone"] == expected["setup_updates"]["tone"]
    InProcessPackageGateway().compile(recovered["story"])
    assert recovered["generation_checkpoint"] is None


def test_generation_error_survives_a_concurrent_revision_change(opened, monkeypatch):
    host, _config = opened
    project = setup_project(host.sdk)
    failure = NumericV2GenerationError('model_auth_failed', checkpoint={'stage': 'outline'})

    def fail(**kwargs):
        host.sdk._store.update(project['project_id'], base_revision=project['revision'],
                                       changes={'title': '修改中的标题'})
        raise failure

    monkeypatch.setattr(host.sdk._generator, 'generate_staged', fail)
    with pytest.raises(NumericV2GenerationError) as raised:
        host.sdk.generate(project['project_id'], base_revision=project['revision'])
    assert raised.value is failure
    assert failure.checkpoint == {'stage': 'outline'}
    persisted = host.sdk._store.get(project['project_id'])
    assert persisted['generation_error']['original_error']['code'] == 'model_auth_failed'
    assert persisted['generation_checkpoint'] is None


def test_partial_setup_update_round_trips_the_full_author_snapshot(opened, tmp_path):
    host, _ = opened
    project = host.sdk.create_project()
    project = host.sdk.update_project(project['project_id'], base_revision=project['revision'],
        changes={'title': '雨后的旧信', 'setup': {'brief': '核对收信记录。', 'length_preset': 'short', 'metrics': []}})
    snapshot = json.loads((host.sdk.root / f"{project['project_id']}.json").read_bytes())
    destination = open_workshop(TestConfig(tmp_path / 'destination'), model_call=fixed_model)
    try:
        imported = destination.sdk.import_project(snapshot)
        assert imported['setup'] == project['setup']
    finally:
        destination.sdk.close()


@pytest.mark.asyncio
async def test_generated_projects_with_identical_content_have_separate_stable_story_ids(opened):
    host, _ = opened
    projects = [setup_project(host.sdk), setup_project(host.sdk)]
    generated = [host.sdk.generate(row['project_id'], base_revision=row['revision'])['project'] for row in projects]
    identities = [row['story']['meta']['story_id'] for row in generated]
    assert identities[0] != identities[1]
    for row in generated:
        host.sdk.compile(row['project_id'], base_revision=row['revision'])
        verified = host.sdk.validate(row['project_id'], base_revision=row['revision'])
        await host.install(row['project_id'], base_revision=verified['revision'])
    first = generated[0]
    regenerated = host.sdk.generate(first['project_id'], base_revision=first['revision'])['project']
    assert regenerated['story']['meta']['story_id'] == identities[0]


def test_enhancement_rebuilds_outgoing_goal_references(opened, monkeypatch):
    from services.theater_workshop.sdk.numeric_v2 import goals_to_package
    from .test_numeric_v2_branch import _ordered_goal

    host, _ = opened
    project = ready_to_publish(host.sdk)
    story = deepcopy(project['story'])
    node = next(node for node in story['nodes'] if node.get('route_gates'))
    node['story_beat']['goals'] = goals_to_package(node['id'], [_ordered_goal('线索已经交付。')])
    goal = deepcopy(node['story_beat']['goals'][-1])
    node['route_gates'][0]['transition_contract']['source_ids'] = [f"goal.{goal['id']}"]
    project = host.sdk.update_project(project['project_id'], base_revision=project['revision'], changes={'story': story})
    goal['id'] = 'enhanced_goal'
    monkeypatch.setattr(host.sdk._generator, 'enhance_node', lambda **kwargs: {'goals': [goal]})
    result = host.sdk.enhance_node(project['project_id'], node['id'], base_revision=project['revision'])
    updated = next(row for row in result['project']['story']['nodes'] if row['id'] == node['id'])
    assert updated['route_gates'][0]['transition_contract']['source_ids'] == ['goal.enhanced_goal']


@pytest.mark.parametrize('refs', [[0], [0, 1], [2], [0, 2]])
def test_enhancement_preserves_valid_nonfinal_goal_references(opened, monkeypatch, refs):
    from services.theater_workshop.sdk.numeric_v2 import goals_to_package
    from .test_numeric_v2_branch import _ordered_goal

    host, _ = opened
    project = ready_to_publish(host.sdk)
    story = deepcopy(project['story'])
    node = next(node for node in story['nodes'] if node.get('route_gates'))
    goals = goals_to_package(node['id'], [_ordered_goal(f'线索{i}已经交付。') for i in range(3)])
    node['story_beat']['goals'] = goals
    sources = [f"goal.{goals[i]['id']}" for i in refs] + [f"opening.{node['id']}"]
    node['route_gates'][0]['transition_contract']['source_ids'] = sources
    project = host.sdk.update_project(project['project_id'], base_revision=project['revision'], changes={'story': story})
    enhanced = goals_to_package(node['id'], [_ordered_goal(f'线索{i}已经交付。') for i in range(4)])
    monkeypatch.setattr(host.sdk._generator, 'enhance_node', lambda **kwargs: {'goals': enhanced})
    result = host.sdk.enhance_node(project['project_id'], node['id'], base_revision=project['revision'])
    updated = next(row for row in result['project']['story']['nodes'] if row['id'] == node['id'])
    actual = updated['route_gates'][0]['transition_contract']['source_ids']
    assert all(f"goal.{goals[i]['id']}" in actual for i in refs if i != 2)
    assert f"opening.{node['id']}" in actual
    assert (f"goal.{enhanced[-1]['id']}" in actual) == (2 in refs)
    assert f"goal.{goals[-1]['id']}" not in actual


# 节点完善：目标重排只重绑旧的最后目标来源，并保留公开 SDK 的持久化与编译行为。

def _enhancement_reordered_goal_case(order):
    from services.theater_workshop.sdk.numeric_v2 import goals_to_package
    from .test_numeric_v2_branch import _ordered_goal
    from .test_numeric_v2_generation import _ending_enhancement_case

    _generator, story, candidate = _ending_enhancement_case()
    node = story["nodes"][0]
    candidate["ordered_goals"] = [
        _ordered_goal("女主说明核对记录的依据。"),
        _ordered_goal("女主回应已经得到的核对结果。"),
        _ordered_goal("女主说明接下来仍需双方商量的安排。"),
    ]
    projected = goals_to_package(node["id"], candidate["ordered_goals"])
    # The public editor retains stable goal IDs when authors reorder their existing goals.
    node["story_beat"]["goals"] = [deepcopy(projected[index]) for index in order]
    return story, node, candidate, projected


@pytest.mark.parametrize("order", [(2, 0, 1)], ids=['order0'])
@pytest.mark.parametrize("source_kind", ["final", "nonfinal", "mixed", "opening_only"])
def test_native_enhancement_rebinds_only_the_previous_final_goal(opened, monkeypatch, order, source_kind):
    sdk = opened[0].sdk
    story, node, candidate, projected = _enhancement_reordered_goal_case(order)
    old_final = f"goal.{node['story_beat']['goals'][-1]['id']}"
    new_final = f"goal.{projected[-1]['id']}"
    other = next(f"goal.{goal['id']}" for goal in projected
                 if f"goal.{goal['id']}" not in {old_final, new_final})
    opening, player_input = f"opening.{node['id']}", "runtime.player_input"
    if source_kind == "final":
        sources, expected = [old_final, opening, player_input], [opening, player_input, new_final]
    elif source_kind == "nonfinal":
        sources = expected = [other, opening, player_input]
    elif source_kind == "mixed":
        sources = [new_final, other, old_final, opening, player_input]
        expected = [new_final, other, opening, player_input]
    else:
        sources = expected = [opening, player_input]
    node["route_gates"][0]["transition_contract"]["source_ids"] = sources
    original = deepcopy(story)
    project = sdk.import_story(story)
    calls = []

    def reply(messages, **options):
        calls.append((prompt_payload(messages[1]["content"]), options))
        return json.dumps(candidate, ensure_ascii=False)

    # Keep the real generator, response parser, validation and indexed goal projection in this SDK call.
    monkeypatch.setattr(sdk._generator, "call_llm", reply)
    revised = sdk.enhance_node(project["project_id"], node["id"], base_revision=project["revision"])["project"]
    current = next(row for row in revised["story"]["nodes"] if row["id"] == node["id"])
    old_ids = [goal["id"] for goal in node["story_beat"]["goals"]]
    new_ids = [goal["id"] for goal in current["story_beat"]["goals"]]
    assert set(old_ids) == set(new_ids) and old_ids != new_ids
    assert current["story_beat"]["goals"] == projected
    expected_routes = deepcopy(node["route_gates"])
    expected_routes[0]["transition_contract"]["source_ids"] = expected
    assert current["route_gates"] == expected_routes
    assert story == original and project["story"] == original
    assert sdk.get_project(project["project_id"]) == revised
    compiled = sdk.compile(project["project_id"], base_revision=revised["revision"])
    assert json.loads(compiled["json_bytes"]) == revised["story"]
    assert len(calls) == 1
    request, options = calls[0]
    assert request["existing_story_beat"]["goals"] == node["story_beat"]["goals"]
    assert options["operation"] == "numeric_v2_node_enhancement"
    assert options["max_tokens"] == 4000 and options["max_retries"] == 1


@pytest.mark.parametrize("with_goals", [False, True])
def test_unchanged_or_omitted_goals_keep_existing_source_order(opened, monkeypatch, with_goals):
    sdk = opened[0].sdk
    story, node, _candidate, _projected = _enhancement_reordered_goal_case((2, 0, 1))
    node["route_gates"][0]["transition_contract"]["source_ids"] = [
        f"goal.{node['story_beat']['goals'][-1]['id']}", f"opening.{node['id']}", "runtime.player_input",
    ]
    project = sdk.import_story(story)
    update = {"opening_scene": "柜台旁的灯光照着仍待核对的记录。"}
    if with_goals:
        update["goals"] = deepcopy(node["story_beat"]["goals"])
    monkeypatch.setattr(sdk._generator, "enhance_node", lambda **kwargs: deepcopy(update))
    revised = sdk.enhance_node(project["project_id"], node["id"], base_revision=project["revision"])["project"]
    current = next(row for row in revised["story"]["nodes"] if row["id"] == node["id"])
    assert current["story_beat"]["opening_scene"] == update["opening_scene"]
    assert current["story_beat"]["goals"] == node["story_beat"]["goals"]
    assert current["route_gates"] == node["route_gates"]


def test_unknown_total_usage_uses_reported_components_without_fabricating_counts():
    from services.theater_workshop.sdk.model import ModelAgent, capture_usage
    agent = ModelAgent('test', lambda *a, **kw: ModelReply('{}', 'test',
                       {'prompt_tokens': 5, 'completion_tokens': 7, 'total_tokens': None}))
    with capture_usage() as usage:
        agent.call_llm([])
    assert usage[0]['total_tokens'] == 12 and usage[0]['usage_reported'] is True
    agent._model_call = lambda *a, **kw: ModelReply('{}', 'test', {'total_tokens': None})
    with capture_usage() as unknown:
        agent.call_llm([])
    assert unknown[0]['usage_reported'] is False


def ready_to_publish(sdk):
    project = sdk.import_story(numeric_v2_story())
    return sdk.validate(project["project_id"], base_revision=project["revision"])


def test_import_has_no_host_config_server_io_or_model_side_effects(tmp_path):
    root = Path(__file__).resolve().parents[3]
    script = """
import builtins, sys
old_import = builtins.__import__
def guarded(name, globals=None, locals=None, fromlist=(), level=0):
    if level == 0 and (
        name.split('.')[0] in {'flask','flask_cors','config','base_agent','utils','theater_generator'}
        # The shared watermark module imports only the standard library.
        or (name.startswith('services.') and name not in {'services.theater_workshop', 'services.theater.prompt_data'}
            and not name.startswith('services.theater_workshop.'))
    ):
        raise AssertionError(name)
    return old_import(name, globals, locals, fromlist, level)
builtins.__import__ = guarded
import services.theater_workshop.sdk
assert services.theater_workshop.sdk.TheaterWorkshop._instances == {}
from services.theater_workshop.sdk.numeric_v2 import valid_silent_choice
from services.theater_workshop.sdk.numeric_v2_branch import validate_branch_original_budget
choice = {'destination': 'observatory', 'arrangement': 'read the records'}
assert valid_silent_choice(choice, token_counter=lambda text: 30)
assert not valid_silent_choice(choice, token_counter=lambda text: 31)
assert not valid_silent_choice(choice)
validate_branch_original_budget(['author passage'], 'fixed_narrations', token_counter=lambda text: 30)
print('pure-sdk-import')
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert "pure-sdk-import" in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_same_root_reuses_instance_and_explicit_model_change_requires_reopen(opened):
    host, config = opened
    assert open_workshop(config, model_call=fixed_model) is host
    assert open_workshop(config) is host
    with pytest.raises(WorkshopError, match="workshop_model_mismatch"):
        open_workshop(config, model_config={"model": "different"})


def test_host_injects_compiler_counter_into_both_generation_paths(opened):
    from utils.tokenize import count_tokens

    sdk = opened[0].sdk
    assert sdk._generator._token_counter is count_tokens
    assert sdk._branch._token_counter is count_tokens
    with pytest.raises(WorkshopError, match="workshop_token_counter_mismatch"):
        type(sdk).open(project_root=sdk.root, control_root=sdk.root.parent,
            gateway=sdk._gateway, model_call=fixed_model,
            write_transaction=sdk._host_transaction, authoring_names=sdk._names,
            owner=sdk._owner, token_counter=lambda text: 0)


def test_concurrent_edits_only_one_accepts_old_revision(opened):
    sdk = opened[0].sdk
    project = sdk.create_project()
    barrier = Barrier(2)
    def edit(title):
        barrier.wait(timeout=5)
        try:
            return sdk.update_project(project["project_id"], base_revision=1, changes={"title": title})
        except NumericV2RevisionConflictError:
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(edit, ["first", "second"]))
    assert sum(result is not None for result in results) == 1
    assert sdk.get_project(project["project_id"])["revision"] == 2


def test_generation_names_usage_and_explicit_resume_are_preserved(opened):
    host, config = opened
    project = setup_project(host.sdk)
    result = host.sdk.generate(project["project_id"], base_revision=project["revision"])
    assert result["project"]["story"]["intro"]["player_name"] == NAMES["player_name"]
    assert result["project"]["story"]["intro"]["catgirl_name"] == NAMES["catgirl_name"]
    assert result["project"]["story"]["initial_state"]["player_address_known"] is False
    assert result["usage"][0]["total_tokens"] == 40
    assert result["usage"][0]["operation"] == "numeric_v2_story_frame"
    assert result["project"]["authoring"]["quality_assessment"] is None


def test_busy_late_generation_cannot_overwrite_an_edit(tmp_path):
    entered, release = Event(), Event()
    def model(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return fixed_model(*args, **kwargs)
    host = open_workshop(TestConfig(tmp_path), model_call=model)
    project = setup_project(host.sdk)
    try:
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(host.sdk.generate, project["project_id"], base_revision=project["revision"])
            assert entered.wait(5)
            try:
                with pytest.raises(WorkshopError, match="project_busy"):
                    host.sdk.generate(project["project_id"], base_revision=project["revision"])
                edited = host.sdk.update_project(project["project_id"], base_revision=project["revision"],
                                                   changes={"title": "保留用户新稿"})
            finally:
                release.set()
            with pytest.raises(NumericV2RevisionConflictError):
                job.result(timeout=5)
        current = host.sdk.get_project(project["project_id"])
        assert current == edited
        assert current["status"] != "generating"
    finally:
        host.sdk.close()


@pytest.mark.parametrize("change", ["maintenance", "root"])
def test_model_wait_does_not_hold_fence_and_late_commit_checks_root(tmp_path, change):
    entered, release = Event(), Event()
    config = TestConfig(tmp_path)
    def model(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return fixed_model(*args, **kwargs)
    host = open_workshop(config, model_call=model)
    project = setup_project(host.sdk)
    try:
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(host.sdk.generate, project["project_id"], base_revision=project["revision"])
            assert entered.wait(5)
            before = (host.sdk.root / f'{project["project_id"]}.json').read_bytes()
            try:
                if change == "maintenance":
                    config.mode = "maintenance_readonly"
                    expected = MaintenanceModeError
                else:
                    config.app_docs_dir = tmp_path / "new-root"
                    expected = WorkshopError
            finally:
                release.set()
            with pytest.raises(expected):
                job.result(timeout=5)
        assert (host.sdk.root / f'{project["project_id"]}.json').read_bytes() == before
        assert not (tmp_path / "new-root").exists()
    finally:
        host.sdk.close()


def test_maintenance_blocks_all_author_mutations_before_model(opened):
    host, config = opened
    project = ready_to_publish(host.sdk)
    before = {p.name: p.read_bytes() for p in host.sdk.root.glob("*.json")}
    config.mode = "maintenance_readonly"
    operations = [lambda: host.sdk.create_project(),
        lambda: host.sdk.update_project(project["project_id"], base_revision=project["revision"], changes={"title":"x"}),
        lambda: host.sdk.delete_project(project["project_id"], base_revision=project["revision"]),
        lambda: host.sdk.compile(project["project_id"], base_revision=project["revision"]),
        lambda: host.sdk.assess_quality(project["project_id"], base_revision=project["revision"]),
        lambda: host.sdk.import_story(numeric_v2_story())]
    for operation in operations:
        with pytest.raises(MaintenanceModeError):
            operation()
    assert {p.name: p.read_bytes() for p in host.sdk.root.glob("*.json")} == before
    assert len(host.sdk.list_projects()) == 1


def test_reopen_interrupts_running_without_losing_checkpoint(opened):
    host, config = opened
    project = setup_project(host.sdk)
    checkpoint = {"candidate": named_outline(), "cast_names": NAMES, "issues": [{"path":"ending.title"}]}
    host.sdk._store.fail_generation(project["project_id"], base_revision=project["revision"],
        error={"code":"fixture"}, checkpoint=checkpoint)
    host.sdk._store.begin_generation(project["project_id"], base_revision=project["revision"])
    host.sdk.close()
    reopened = open_workshop(config, model_call=fixed_model)
    try:
        current = reopened.sdk.get_project(project["project_id"])
        assert current["generation_state"] == "interrupted"
        assert reopened.sdk._store.generation_checkpoint(project["project_id"]) == checkpoint
        assert current["story"] is None
    finally:
        reopened.sdk.close()


def test_second_process_rejected_before_data_or_model_and_can_reopen(opened, tmp_path_factory):
    host, config = opened
    project = setup_project(host.sdk)
    before = (host.sdk.root / f'{project["project_id"]}.json').read_bytes()
    script = """
import sys
from tests.unit.theater_workshop.test_sdk_lifecycle import TestConfig, fixed_model
from services.theater_workshop.host import open_workshop
from services.theater_workshop.sdk import WorkshopError
try:
    h = open_workshop(TestConfig(sys.argv[1]), model_call=fixed_model)
except WorkshopError as e:
    print(e.code)
else:
    print('opened')
    h.sdk.close()
"""
    child_env = child_process_env(tmp_path_factory.mktemp("child-runtime-root"))
    def probe():
        return subprocess.run([sys.executable, "-c", script, str(config.app_docs_dir.parent)],
                              capture_output=True, text=True, timeout=20, env=child_env)
    blocked = probe()
    assert blocked.returncode == 0, blocked.stderr
    assert "workshop_root_in_use" in blocked.stdout
    assert (host.sdk.root / f'{project["project_id"]}.json').read_bytes() == before
    host.sdk.close()
    reopened = probe()
    assert reopened.returncode == 0, reopened.stderr
    assert "opened" in reopened.stdout


@pytest.mark.parametrize("damage", ["compile_missing", "compile_failed", "hash_missing", "hash_different",
                                    "validation_missing", "validation_failed", "validation_old", "revision_old"])
def test_publish_rejects_missing_stale_or_mismatched_proof(opened, damage):
    sdk = opened[0].sdk
    project = ready_to_publish(sdk)
    path = sdk.root / f'{project["project_id"]}.json'
    row = json.loads(path.read_bytes())
    if damage == "compile_missing": row["compile_result"] = None
    elif damage == "compile_failed": row["compile_result"]["success"] = False
    elif damage == "hash_missing":
        row["compile_result"]["package_hash"] = None
        row["neko_validation"]["package_hash"] = None
    elif damage == "hash_different": row["neko_validation"]["package_hash"] = "sha256:wrong"
    elif damage == "validation_missing": row["neko_validation"] = None
    elif damage == "validation_failed": row["neko_validation"]["success"] = False
    elif damage == "validation_old": row["neko_validation"]["revision"] -= 1
    else: row["compile_result"]["revision"] -= 1
    path.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(WorkshopError):
        sdk.export(project["project_id"], base_revision=project["revision"])


def test_layout_carries_verified_proof_but_content_invalidates_it(opened):
    sdk = opened[0].sdk
    project = ready_to_publish(sdk)
    first = sdk.export(project["project_id"], base_revision=project["revision"])
    layout = sdk.update_project(project["project_id"], base_revision=project["revision"],
        changes={"editor": {"node_positions": {"opening": {"x": 1, "y": 2}}}})
    second = sdk.export(project["project_id"], base_revision=layout["revision"])
    assert second.json_bytes == first.json_bytes
    assert layout["neko_validation"]["revision"] == layout["revision"]
    changed = sdk.update_project(project["project_id"], base_revision=layout["revision"], changes={"title":"新版"})
    assert changed["compile_result"] is None
    assert changed["neko_validation"] is None


@pytest.mark.asyncio
async def test_install_uses_same_lifecycle_lock_and_produces_playable_package(opened):
    host, config = opened
    project = ready_to_publish(host.sdk)
    story_id = project["story"]["meta"]["story_id"]
    root = config.app_docs_dir / "theater"
    async with numeric_v2_story_session_guard(root, story_id):
        install = asyncio.create_task(host.install(project["project_id"], base_revision=project["revision"]))
        await asyncio.sleep(0.03)
        assert not install.done()
        assert not (root / "numeric_v2/packages").exists()
    result = await install
    registry = NumericV2PackageRegistry(root / "numeric_v2/packages")
    assert registry.list_packages()[0]["package_hash"] == result["install_result"]["package_hash"]
    assert registry.load_engine(story_id).compiled.story_id == story_id
    with pytest.raises(NumericV2PackageExistsError):
        await host.install(project["project_id"], base_revision=project["revision"])


@pytest.mark.asyncio
async def test_installed_receipt_failure_recovers_only_matching_package(opened, monkeypatch):
    host, config = opened
    project = ready_to_publish(host.sdk)
    original = host.sdk._store.record_install
    def fail(*args, **kwargs): raise OSError("injected receipt failure")
    monkeypatch.setattr(host.sdk._store, "record_install", fail)
    with pytest.raises(WorkshopError, match="package_installed_receipt_failed") as caught:
        await host.install(project["project_id"], base_revision=project["revision"])
    assert caught.value.details["installed"] is True
    monkeypatch.setattr(host.sdk._store, "record_install", original)
    recovered = await host.install(project["project_id"], base_revision=project["revision"], recover_receipt=True)
    assert recovered["install_result"]["package_hash"] == project["neko_validation"]["package_hash"]
    path = config.app_docs_dir / "theater/numeric_v2/packages" / f'{project["story"]["meta"]["story_id"]}.json'
    other = deepcopy(project["story"]); other["meta"]["title"] = "其他包"
    path.write_bytes(InProcessPackageGateway().compile(other).json_bytes)
    with pytest.raises(WorkshopError, match="installed_package_hash_mismatch"):
        await host.install(project["project_id"], base_revision=project["revision"], recover_receipt=True)


@pytest.mark.asyncio
async def test_maintenance_install_writes_no_formal_package(opened):
    host, config = opened
    project = ready_to_publish(host.sdk)
    config.mode = "maintenance_readonly"
    with pytest.raises(MaintenanceModeError):
        await host.install(project["project_id"], base_revision=project["revision"])
    assert not (config.app_docs_dir / "theater/numeric_v2/packages").exists()


@pytest.mark.parametrize("api_key", ["test-key", "", None])
def test_model_configuration_is_explicit_and_request_budget_has_no_hidden_retry(monkeypatch, api_key):
    from types import SimpleNamespace
    from utils import llm_client
    calls = []
    class Client:
        def invoke(self, messages, **options):
            calls.append(options)
            return SimpleNamespace(content='{}', response_metadata={"token_usage": {
                "input_tokens": 7, "output_tokens": 5, "cache_read_input_tokens": 3}})
        def close(self): pass
    def create(**kwargs):
        calls.append(kwargs)
        return Client()
    monkeypatch.setattr(llm_client, "create_chat_llm", create)
    options = dict(max_tokens=16000, max_retries=1, response_format={"type":"json_object"},
                   thinking={"type":"disabled"}, operation="numeric_v2_mainline_generation")
    with pytest.raises(WorkshopError, match="workshop_model_required"):
        NekoWorkshopModel({})([], **options)
    with pytest.raises(WorkshopError, match="workshop_model_endpoint_required"):
        NekoWorkshopModel({"model":"selected-model", "api_key":"test-key"})([], **options)
    reply = NekoWorkshopModel({"model":"selected-model", "api_key":api_key,
                              "max_input_tokens":16000,
                              "base_url":"https://example.invalid/v1"})([], **options)
    assert reply.model == "selected-model"
    assert reply.usage["prompt_tokens"] == 10
    assert reply.usage["total_tokens"] == 15
    assert calls[0]["max_retries"] == 0
    assert calls[0]["max_completion_tokens"] == 16000
    # A non-streaming 16k-token completion needs a read timeout scaled to its budget.
    assert calls[0]["timeout"].read == 400
    assert calls[0]["timeout"].connect == 10
    assert calls[0]["api_key"] == (api_key or "")
    assert "extra_body" not in calls[0]
    assert calls[1] == {"response_format":{"type":"json_object"}}
    calls.clear()
    NekoWorkshopModel({"model":"selected-model", "api_key":api_key, "max_input_tokens":16000,
                       "base_url":"https://example.invalid/v1"})([], **{**options, "max_tokens": 1000})
    assert calls[0]["timeout"].read == 120


@pytest.mark.parametrize("budget", [None, True, 0, -1, 1.5, "16000"])
def test_model_requires_explicit_positive_input_budget_before_opening_client(monkeypatch, budget):
    from utils import llm_client

    def unexpected_client(**kwargs):
        pytest.fail("invalid input budget must not open a provider client")
    monkeypatch.setattr(llm_client, "create_chat_llm", unexpected_client)
    model = NekoWorkshopModel({"model": "selected-model", "api_key": "test-key",
        "base_url": "https://example.invalid/v1", "max_input_tokens": budget})
    with pytest.raises(WorkshopError, match="workshop_model_input_budget_required"):
        model([], max_tokens=100, max_retries=1, response_format={"type": "json_object"},
              thinking=None, operation="numeric_v2_mainline_generation")


@pytest.mark.parametrize("model_name,compatible,operation,focused", [
    ("qwen3.8-flash", True, "numeric_v2_fact_review", False),
    ("qwen3.8-flash", True, "numeric_v2_fact_evidence_review", True),
    ("qwen3.8-flash", True, "numeric_v2_exit_fact_review", True),
    ("qwen3.8-flash", True, "numeric_v2_exit_fact_binding", False),
    ("qwen3.8-flash", True, "numeric_v2_story_frame", True),
    ("qwen3.8-flash", True, "numeric_v2_chapter_generation", True),
    ("qwen3.8-flash", True, "numeric_v2_ending_generation", True),
    ("qwen3.8-flash", True, "numeric_v2_opening_state_extraction", False),
    ("qwen3.8-flash", False, "numeric_v2_story_frame", False),
    ("qwen3.8-max", True, "numeric_v2_story_frame", False),
    ("qwen3.8-flash", True, "numeric_v2_fact_evidence_review_format_repair", False),
    ("qwen3.8-flash", True, "numeric_v2_mainline_generation", False),
    ("qwen3.8-flash", False, "numeric_v2_fact_review", False),
    ("qwen3.8-max", True, "numeric_v2_fact_review", False),
])
@pytest.mark.parametrize("output_tokens", [3000, 5000, 6000])
def test_workshop_flash_quality_mode_is_scoped_without_extra_retries(monkeypatch, model_name, compatible, operation, focused, output_tokens):
    from types import SimpleNamespace
    from utils import llm_client
    from utils.tokenize import count_tokens

    messages = [{"role": "user", "content": "完整作者稿"}]
    calls = []
    class Client:
        def invoke(self, actual, **options):
            assert actual == messages
            calls.append(options["response_format"])
            return SimpleNamespace(content="{}", response_metadata={})
        def close(self): pass
    def create(**options):
        assert options["max_retries"] == 0 and options["max_completion_tokens"] == output_tokens
        budget = (min(2048, output_tokens // 2) if operation in {
            "numeric_v2_story_frame", "numeric_v2_chapter_generation", "numeric_v2_ending_generation"} else 2048)
        assert options.get("extra_body") == ({"enable_thinking": True, "thinking_budget": budget} if focused else None)
        return Client()
    monkeypatch.setattr(llm_client, "create_chat_llm", create)
    model = NekoWorkshopModel({"model": model_name,
        "max_input_tokens": count_tokens(json.dumps(messages, ensure_ascii=False)),
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1" if compatible else "https://example.invalid/v1",
        **({"api_protocol": "qwen"} if compatible else {})})
    reply = model(messages, max_tokens=output_tokens, max_retries=1, response_format={"type": "json_object"},
                  thinking=None, operation=operation)
    assert reply.content == "{}"
    assert calls == [None if focused and operation not in {
        "numeric_v2_exit_fact_review", "numeric_v2_fact_evidence_review"} else {"type": "json_object"}]


@pytest.mark.parametrize("operation", ["numeric_v2_mainline_generation", "numeric_v2_quality_assessment"])
@pytest.mark.parametrize("margin", [-1, 0, 1])
def test_model_counts_complete_input_and_never_truncates_it(monkeypatch, operation, margin):
    from types import SimpleNamespace
    from utils import llm_client
    from utils.tokenize import count_tokens

    messages = [{"role": "system", "content": "保留完整作者合同。"},
                {"role": "user", "content": "Long story context. " * 80 + "最终不要离开。"}]
    original = deepcopy(messages)
    sent = _with_workshop_watermark(messages)
    size = count_tokens(json.dumps(sent, ensure_ascii=False))
    calls = []
    class Client:
        def invoke(self, actual, **options):
            assert actual == sent
            calls.append("invoke")
            return SimpleNamespace(content="{}", response_metadata={})
        def close(self):
            calls.append("close")
    def create(**kwargs):
        calls.append("create")
        return Client()
    monkeypatch.setattr(llm_client, "create_chat_llm", create)
    model = NekoWorkshopModel({"model": "selected-model", "api_key": "test-key",
        "base_url": "https://example.invalid/v1", "max_input_tokens": size + margin})
    options = dict(max_tokens=100, max_retries=1, response_format={"type": "json_object"},
                   thinking=None, operation=operation)
    if margin < 0:
        with pytest.raises(WorkshopError, match="workshop_model_input_budget_exceeded"):
            model(messages, **options)
        assert calls == []
    else:
        assert model(messages, **options).content == "{}"
        assert calls == ["create", "invoke", "close"]
    assert messages == original


@pytest.mark.parametrize("operation", ["numeric_v2_fact_review_format_repair", "numeric_v2_fact_evidence_review_format_repair"])
@pytest.mark.parametrize("budget", ["full", "author_and_correction", "too_small"])
def test_quality_format_retry_omits_only_malformed_excerpt_when_necessary(monkeypatch, operation, budget):
    from types import SimpleNamespace
    from services.theater_workshop.sdk.generation.quality import _format_repair_messages
    from utils import llm_client
    from utils.tokenize import count_tokens

    author = [{"role": "system", "content": "保留完整作者合同。"},
              {"role": "user", "content": "旧信的来源要完整保留。" * 50}]
    messages = [*author, *_format_repair_messages("{" + "未闭合的响应。" * 700,
                                                ValueError("invalid_json"), "核对原字段和全部结论。")]
    original = deepcopy(messages)
    correction_only = [*author, messages[-1]]
    sent = _with_workshop_watermark(messages if budget == "full" else correction_only)
    cap = count_tokens(json.dumps(sent, ensure_ascii=False))
    calls = []

    class Client:
        def invoke(self, actual, **options):
            calls.append(actual)
            return SimpleNamespace(content="{}", response_metadata={})

        def close(self):
            pass

    monkeypatch.setattr(llm_client, "create_chat_llm", lambda **options: Client())
    model = NekoWorkshopModel({"model": "selected-model", "base_url": "https://example.invalid/v1",
                               "max_input_tokens": cap - (budget == "too_small")})
    options = dict(max_tokens=100, max_retries=1, response_format={"type": "json_object"},
                   thinking=None, operation=operation)
    if budget == "too_small":
        with pytest.raises(WorkshopError, match="workshop_model_input_budget_exceeded"):
            model(messages, **options)
        assert calls == []
    else:
        assert model(messages, **options).content == "{}"
        assert calls == [sent]
    assert messages == original


def test_over_budget_generation_and_quality_preserve_author_content(tmp_path, monkeypatch):
    from utils import llm_client

    config = TestConfig(tmp_path)
    author = open_workshop(config, model_call=fixed_model)
    try:
        draft = setup_project(author.sdk)
        project = author.sdk.generate(draft["project_id"], base_revision=draft["revision"])["project"]
    finally:
        author.sdk.close()
    def unexpected_client(**kwargs):
        pytest.fail("oversized author input must not reach a provider")
    monkeypatch.setattr(llm_client, "create_chat_llm", unexpected_client)
    host = open_workshop(config, model_config={"model": "selected-model",
        "api_key": "test-key", "base_url": "https://example.invalid/v1", "max_input_tokens": 1})
    try:
        with pytest.raises(WorkshopError, match="workshop_model_input_budget_exceeded"):
            host.sdk.assess_quality(project["project_id"], base_revision=project["revision"])
        assert host.sdk.get_project(project["project_id"]) == project

        with pytest.raises(WorkshopError, match="workshop_model_input_budget_exceeded"):
            host.sdk.generate(project["project_id"], base_revision=project["revision"])
        failed = host.sdk.get_project(project["project_id"])
        for field in ("revision", "story", "setup"):
            assert failed[field] == project[field]
        assert failed["generation_state"] == "failed"
    finally:
        host.sdk.close()


def test_public_quality_revision_and_failure_preserve_previous_report(tmp_path):
    from services.theater_workshop.sdk.generation.quality import QualityAssessmentError
    operations = []
    broken = False
    replacement = "小岚把旧信放到桌面，说明日期与当年的误会有关。"
    def model(messages, **options):
        operation = options["operation"]
        operations.append(operation)
        if operation in {"numeric_v2_story_frame", "numeric_v2_chapter_generation", "numeric_v2_ending_generation", "numeric_v2_opening_state_extraction"}:
            return fixed_model(messages, **options)
        if broken:
            return "invalid JSON"
        if operation == "numeric_v2_quality_single_node_optimization":
            return json.dumps({"node_updates": [{"node_id": "mainline_02",
                "story_beat": {"summary": replacement}}]}, ensure_ascii=False)
        return _quality_reply(_quality_payload(weak_dimension="plot", target_node_id="mainline_02"))(messages, **options)
    host = open_workshop(TestConfig(tmp_path), model_call=model)
    try:
        project = setup_project(host.sdk)
        generated = host.sdk.generate(project["project_id"], base_revision=project["revision"])["project"]
        from tests.unit.test_theater_numeric_v2_fixed_narration import _piece, REPORT
        story = deepcopy(generated["story"])
        story["nodes"][1]["story_beat"]["fixed_narrations"] = [_piece("report", REPORT, entry=True)]
        generated = host.sdk.update_project(project["project_id"], base_revision=generated["revision"], changes={"story": story})
        scored = host.sdk.assess_quality(project["project_id"], base_revision=generated["revision"])["project"]
        assert scored["story"] == generated["story"]
        assert scored["revision"] == generated["revision"]
        broken = True
        with pytest.raises(QualityAssessmentError):
            host.sdk.assess_quality(project["project_id"], base_revision=scored["revision"])
        assert host.sdk.get_project(project["project_id"]) == scored
        broken = False
        revised = host.sdk.optimize_node(project["project_id"], "mainline_02", base_revision=scored["revision"])["project"]
        expected = deepcopy(scored["story"])
        next(n for n in expected["nodes"] if n["id"] == "mainline_02")["story_beat"]["summary"] = replacement
        assert revised["story"] == expected
        assert operations.count("numeric_v2_quality_single_node_optimization") == 1
        assert revised["authoring"]["quality_assessment"]["stale"] is True
    finally:
        host.sdk.close()


@pytest.mark.parametrize("new_ending", [False, True])
@pytest.mark.parametrize("author_save", ["none", "editor", "stage", "same_mainline"])
def test_public_branch_preview_explicit_application_and_idempotency(tmp_path, new_ending, author_save):
    from tests.unit.test_theater_numeric_v2_fixed_narration import _piece, REPORT
    fixed = [_piece("report", REPORT, entry=True)]
    path_fixed = [_piece("receipt", "票据注明：封存清单已经交接。", entry=True)] if new_ending else fixed
    from .test_numeric_v2_branch import (
        branchable_project, _path_result_from_context, _ending_goal, _character_state,
    )
    calls = []
    def model(messages, **options):
        calls.append(options["operation"])
        context = prompt_payload(messages[1]["content"])
        if options["operation"] == "numeric_v2_branch_ending":
            return json.dumps({"condition_key": context["condition_candidates"][0]["key"],
                "title":"没有寄出的信", "summary":"两人公开误会的来源，并决定共同承担后果。",
                "opening_scene":"没有寄出的信静静放在晨光下。",
                "ordered_goals":[_ending_goal("结局开场已经展示旧信公开和两人共同承担后果")],
                "irreversible_facts":["误会来源已经公开"], "character_state":_character_state(),
                "catgirl_situation":"她不再独自保守秘密。", "tone":"释然", "fixed_narrations":fixed}, ensure_ascii=False)
        path_result = _path_result_from_context(context)
        for index, scene in enumerate(path_result["scenes"]):
            scene["completion_facts"] = [{
                "id": "evidence_presented", "description": "猫娘已展示带日期的证据。",
                "value_type": "bool", "target_value": True, "visibility": "public",
            }]
            path_result["transitions"][index + 1]["trigger_fact_ids"] = ["evidence_presented"]
        path_result["scenes"][0]["fixed_narrations"] = path_fixed
        return json.dumps(path_result, ensure_ascii=False)
    host = open_workshop(TestConfig(tmp_path), model_call=model)
    try:
        data = branchable_project()
        project = host.sdk.import_story(data["story"])
        project = host.sdk.set_mainline_order(project["project_id"], base_revision=project["revision"],
                                             node_ids=data["authoring"]["mainline_node_ids"])
        assert project["story"] == data["story"]
        pid, revision = project["project_id"], project["revision"]
        if new_ending:
            ending = host.sdk.draft_branch_ending(pid, base_revision=revision, source_node_id="main_1",
                ending_direction="两人公开真相并共同承担代价。", condition_selection={"mode":"recommend"})["draft"]
            if author_save == "editor":
                project = host.sdk.update_project(pid, base_revision=revision,
                    changes={"editor": {"node_positions": {"main_1": {"x": 10, "y": 20}}}})
                revision = project["revision"]
            elif author_save == "stage":
                project = host.sdk.update_project(pid, base_revision=revision, changes={"stage": "publish"})
                revision = project["revision"]
            elif author_save == "same_mainline":
                project = host.sdk.set_mainline_order(pid, base_revision=revision,
                    node_ids=data["authoring"]["mainline_node_ids"])
                revision = project["revision"]
            confirmed = deepcopy(ending["ending"])
            confirmed["title"] = "作者确认后的结局"
            draft = host.sdk.draft_branch_path(pid, base_revision=revision,
                endpoint_mode="new_ending", ending_draft_id=ending["draft_id"], ending=confirmed,
                direction="", length=1)["draft"]
            assert draft["new_ending"]["title"] == confirmed["title"]
            assert calls == ["numeric_v2_branch_ending", "numeric_v2_branch_path"]
        else:
            options = host.sdk.branch_options(pid, "main_3")
            draft = host.sdk.draft_branch_path(pid, base_revision=revision, source_node_id="main_3",
                endpoint_mode="mainline", endpoint_node_id="main_4", length=1,
                direction="误会让两人转而调查旧照片。",
                condition_selection={"mode":"fixed", "key":options["condition_candidates"][1]["key"]})["draft"]
            assert calls == ["numeric_v2_branch_path"]
        assert host.sdk.get_project(pid)["revision"] == revision
        if author_save == "editor":
            project = host.sdk.update_project(pid, base_revision=revision,
                changes={"editor": {"node_positions": {"main_1": {"x": 30, "y": 40}}}})
            revision = project["revision"]
        elif author_save == "stage":
            project = host.sdk.update_project(pid, base_revision=revision, changes={"stage": "story"})
            revision = project["revision"]
        elif author_save == "same_mainline":
            project = host.sdk.set_mainline_order(pid, base_revision=revision,
                node_ids=data["authoring"]["mainline_node_ids"])
            revision = project["revision"]
        applied = host.sdk.apply_branch(pid, draft["draft_id"], base_revision=revision)["project"]
        duplicate = host.sdk.apply_branch(pid, draft["draft_id"], base_revision=revision)["project"]
        assert applied == duplicate
        assert applied["revision"] == revision + 1
        fixed_nodes = [n for n in applied["story"]["nodes"] if "fixed_narrations" in n["story_beat"]]
        assert len(fixed_nodes) == (2 if new_ending else 1)
        assert next(n["story_beat"]["fixed_narrations"] for n in fixed_nodes if n["type"] == "scene") == path_fixed
        if new_ending:
            assert next(n["story_beat"]["fixed_narrations"] for n in fixed_nodes if n["type"] == "ending") == fixed
    finally:
        host.sdk.close()


@pytest.mark.asyncio
async def test_cancelled_install_keeps_story_lock_until_worker_settles(opened, monkeypatch):
    host, config = opened
    project = ready_to_publish(host.sdk)
    entered, release = Event(), Event()
    original = NumericV2PackageRegistry.import_package
    def slow(registry, story):
        entered.set()
        assert release.wait(5)
        return original(registry, story)
    monkeypatch.setattr(NumericV2PackageRegistry, "import_package", slow)
    job = asyncio.create_task(host.install(project["project_id"], base_revision=project["revision"]))
    assert await asyncio.to_thread(entered.wait, 5)
    acquired = Event()
    async def competitor():
        async with numeric_v2_story_session_guard(config.app_docs_dir / "theater",
                                                 project["story"]["meta"]["story_id"]):
            acquired.set()
    other = asyncio.create_task(competitor())
    try:
        job.cancel()
        await asyncio.sleep(.03)
        assert not acquired.is_set()
        assert not job.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await job
    await other
    assert acquired.is_set()
    assert host.sdk.get_project(project["project_id"])["install_result"] is not None


def test_release_smoke_runs_from_source_and_sdk_stays_out_of_frozen_builds(tmp_path):
    from services.theater_workshop.release_smoke import run
    fixture = dict(title="旧信", setup=_generation_setup(), outline=named_outline(), names=NAMES)
    result = asyncio.run(run(fixture))
    assert result["success"] is True
    assert {"resume", "reopen", "maintenance", "load_engine"}.issubset(result["checks"])
    # The SDK has no UI or HTTP caller yet, so it must not ship in the frozen
    # backend. Nuitka follows static imports, so launcher.py must not import it
    # either. The parent services package is included, so each platform must
    # explicitly exclude the workshop subtree.
    repo = Path(__file__).resolve().parents[3]
    for filename in ("build-desktop.yml", "build-desktop-linux.yml"):
        workflow = (repo / ".github/workflows" / filename).read_text(encoding="utf-8")
        # Count the complete parent-package argument. Explicit child includes
        # such as services.knowledge do not require another workshop exclusion.
        include_lines = [
            line for line in workflow.splitlines()
            if re.search(r"--include-package=services(?:\s|[\"']|$)", line)
        ]
        assert include_lines
        assert workflow.count("--nofollow-import-to=services.theater_workshop") == len(include_lines)
        assert "--include-package=services.theater_workshop" not in workflow
    assert "theater_workshop" not in (repo / "launcher.py").read_text(encoding="utf-8")
    # With no frozen entry point, a frozen-only gate in the smoke would be dead code.
    smoke_source = (repo / "services/theater_workshop/release_smoke.py").read_text(encoding="utf-8")
    assert "__compiled__" not in smoke_source
    assert "NEKO_THEATER_WORKSHOP_REQUIRE_FROZEN" not in smoke_source


def test_close_waits_for_inflight_generation_before_releasing_writer(tmp_path):
    entered, release, closed = Event(), Event(), Event()
    config = TestConfig(tmp_path)
    def model(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return fixed_model(*args, **kwargs)
    host = open_workshop(config, model_call=model)
    project = setup_project(host.sdk)
    def close():
        host.sdk.close()
        closed.set()
    try:
        with ThreadPoolExecutor(2) as pool:
            job = pool.submit(host.sdk.generate, project["project_id"], base_revision=project["revision"])
            assert entered.wait(5)
            closing = pool.submit(close)
            try:
                assert not closed.wait(.03)
                with pytest.raises(WorkshopError, match="workshop_clos"):
                    open_workshop(config, model_call=model)
            finally:
                release.set()
            generated = job.result(timeout=5)["project"]
            closing.result(timeout=5)
        assert closed.is_set()
        reopened = open_workshop(config, model_call=model)
        try:
            assert reopened.sdk.get_project(project["project_id"]) == generated
        finally:
            reopened.sdk.close()
    finally:
        release.set()
        host.sdk.close()


def test_process_exit_releases_writer_without_clean_close(tmp_path, tmp_path_factory):
    script = """
import json, os, sys
from tests.unit.theater_workshop.test_sdk_lifecycle import TestConfig, fixed_model, setup_project
from services.theater_workshop.host import open_workshop
h = open_workshop(TestConfig(sys.argv[1]), model_call=fixed_model)
p = setup_project(h.sdk)
h.sdk._store.begin_generation(p['project_id'], base_revision=p['revision'])
print(json.dumps({'project_id': p['project_id']}), flush=True)
os._exit(0)
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                            capture_output=True, text=True, timeout=20,
                            env=child_process_env(tmp_path_factory.mktemp("child-runtime-root")))
    assert result.returncode == 0, result.stderr
    project_id = json.loads(result.stdout.splitlines()[-1])["project_id"]
    host = open_workshop(TestConfig(tmp_path), model_call=fixed_model)
    try:
        assert host.sdk.get_project(project_id)["generation_state"] == "interrupted"
    finally:
        host.sdk.close()


@pytest.mark.parametrize("project_id", ["project_../../outside", "project_/../outside", "project_..\\outside"])
def test_project_ids_cannot_escape_author_root(opened, project_id):
    from services.theater_workshop.sdk import NumericV2ProjectNotFoundError
    with pytest.raises(NumericV2ProjectNotFoundError):
        opened[0].sdk.get_project(project_id)


def test_failed_model_usage_is_available_on_error(opened):
    host, config = opened
    from services.theater_workshop.sdk import LLMCallFailure
    host.sdk._generator._model_call = lambda *args, **kwargs: ModelReply(
        LLMCallFailure("timeout", error_code="model_timeout", exception_type="TimeoutError"), "test-model")
    project = setup_project(host.sdk)
    with pytest.raises(NumericV2GenerationError) as caught:
        host.sdk.generate(project["project_id"], base_revision=project["revision"])
    assert caught.value.attempts == len(caught.value.usage) == 3
    assert all(record["usage_reported"] is False for record in caught.value.usage)
    assert host.sdk.get_project(project["project_id"])["generation_error"]["details"]["attempts"] == 3


def test_import_and_export_preserve_the_bundled_player_handoff_item(opened):
    host, _ = opened
    repo = Path(__file__).resolve().parents[3]
    story = json.loads((repo / "assets/theater/story_a400cd1c2783.json").read_text(encoding="utf-8"))
    sdk = host.sdk
    project = sdk.import_story(story)
    project_id, revision = project["project_id"], project["revision"]
    compiled = sdk.compile(project_id, base_revision=revision)
    validated = sdk.validate(project_id, base_revision=revision)
    exported = sdk.export(project_id, base_revision=validated["revision"])

    key = "scene:mainline_04:sword_delivered"
    assert project["story"]["fact_contract"]["facts"][key]["player_handoff_item"] == ["剑匣", "木匣"]
    assert exported.package_hash == compiled["package_hash"]
    assert exported.json_bytes == compiled["json_bytes"] == InProcessPackageGateway().compile(story).json_bytes


def test_fixed_narration_generation_import_export_and_author_update(tmp_path):
    from tests.unit.test_theater_numeric_v2_fixed_narration import _piece, REPORT
    outline = named_outline()
    fixed = [_piece('report', REPORT, entry=True)]
    outline['mainline_chapters'][0]['fixed_narrations'] = deepcopy(fixed)
    outline['ending']['fixed_narrations'] = deepcopy(fixed)
    host = open_workshop(TestConfig(tmp_path), model_call=lambda messages, **kw: staged_reply(messages, kw["operation"], outline))
    try:
        sdk = host.sdk
        setup = setup_project(sdk)
        project = sdk.generate(setup['project_id'], base_revision=setup['revision'])['project']
        assert project['story']['nodes'][0]['story_beat']['fixed_narrations'] == fixed
        assert project['story']['nodes'][-1]['story_beat']['fixed_narrations'] == fixed
        sdk.compile(project['project_id'], base_revision=project['revision'])
        checked = sdk.validate(project['project_id'], base_revision=project['revision'])
        exported = sdk.export(project['project_id'], base_revision=checked['revision'])
        imported = sdk.import_story(json.loads(exported.json_bytes))
        assert imported['story']['nodes'][0]['story_beat']['fixed_narrations'] == fixed
        edited_story = deepcopy(imported['story'])
        edited_story['nodes'][0]['story_beat']['fixed_narrations'][0]['text'] += '\n作者追加原文。'
        edited = sdk.update_project(imported['project_id'], base_revision=imported['revision'], changes={'story': edited_story})
        sdk.compile(edited['project_id'], base_revision=edited['revision'])
        checked = sdk.validate(edited['project_id'], base_revision=edited['revision'])
        exported = sdk.export(edited['project_id'], base_revision=checked['revision'])
        assert json.loads(exported.json_bytes)['nodes'][0]['story_beat']['fixed_narrations'][0]['text'].endswith('作者追加原文。')
    finally:
        host.sdk.close()


def test_draft_branch_path_accepts_omitted_ending_goal_defaults_and_rejects_invalid_shape(tmp_path):
    from pydantic import ValidationError
    from .test_numeric_v2_branch import (
        branchable_project, _path_result_from_context, _ending_goal, _character_state,
    )

    def model(messages, **options):
        context = prompt_payload(messages[1]["content"])
        if options["operation"] == "numeric_v2_branch_ending":
            return json.dumps({
                "condition_key": context["condition_candidates"][0]["key"],
                "title": "没有寄出的信",
                "summary": "两人公开误会的来源，并决定共同承担后果。",
                "opening_scene": "没有寄出的信静静放在晨光下。",
                "ordered_goals": [_ending_goal("结局开场已经展示旧信公开和两人共同承担后果")],
                "irreversible_facts": ["误会来源已经公开"],
                "character_state": _character_state(),
                "catgirl_situation": "她不再独自保守秘密。",
                "tone": "释然",
            }, ensure_ascii=False)
        path_result = _path_result_from_context(context)
        for index, scene in enumerate(path_result["scenes"]):
            scene["completion_facts"] = [{
                "id": "evidence_presented",
                "description": "猫娘已展示带日期的证据。",
                "value_type": "bool",
                "target_value": True,
                "visibility": "public",
            }]
            path_result["transitions"][index + 1]["trigger_fact_ids"] = ["evidence_presented"]
        return json.dumps(path_result, ensure_ascii=False)

    host = open_workshop(TestConfig(tmp_path), model_call=model)
    try:
        data = branchable_project()
        project = host.sdk.import_story(data["story"])
        project = host.sdk.set_mainline_order(
            project["project_id"],
            base_revision=project["revision"],
            node_ids=data["authoring"]["mainline_node_ids"],
        )
        pid, revision = project["project_id"], project["revision"]
        ending = host.sdk.draft_branch_ending(
            pid,
            base_revision=revision,
            source_node_id="main_1",
            ending_direction="两人公开真相并共同承担代价。",
            condition_selection={"mode": "recommend"},
        )["draft"]
        confirmed = deepcopy(ending["ending"])
        for defaulted_key in ("owner", "delivery_type", "evidence_mode", "anchors", "sources", "timing", "dialogue_policy_after"):
            confirmed["ordered_goals"][0].pop(defaulted_key, None)
        draft = host.sdk.draft_branch_path(
            pid,
            base_revision=revision,
            endpoint_mode="new_ending",
            ending_draft_id=ending["draft_id"],
            ending=confirmed,
            direction="",
            length=1,
        )["draft"]
        assert "fixed_narrations" not in draft["new_ending"]
        assert draft["new_ending"]["ordered_goals"][0]["timing"] == "opening"
        assert draft["new_ending"]["ordered_goals"][0]["sources"] == ["opening"]

        bad = deepcopy(ending["ending"])
        bad["ordered_goals"][0]["timing"] = "turn"
        with pytest.raises(ValidationError):
            host.sdk.draft_branch_path(
                pid,
                base_revision=revision,
                endpoint_mode="new_ending",
                ending_draft_id=ending["draft_id"],
                ending=bad,
                direction="",
                length=1,
            )
    finally:
        host.sdk.close()
