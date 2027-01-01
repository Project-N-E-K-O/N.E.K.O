"""Verify the Numeric v2 HTTP vertical flow and no-commit-on-failure boundary."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
import gc
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from main_routers import numeric_theater_router
from services.theater import numeric_v2_archive
from services.theater.numeric_v2_actor import NumericV2ActorError
from services.theater.numeric_v2_archive import (
    NumericV2ArchiveError,
    NumericV2ArchiveStore,
    build_numeric_v2_memory_messages,
    build_numeric_v2_public_archive,
    quarantined_file_name,
)
from services.theater.numeric_v2_evaluator import (
    NumericV2EvaluationResult,
    NumericV2EvaluatorError,
    NumericV2TransitionOfferReview,
)
from services.theater.numeric_v2_registry import NumericV2PackageError, NumericV2PackageRegistry
from services.theater.numeric_v2_runtime import MetricChangeV2
from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
from utils.cloudsave_runtime import MaintenanceModeError
from memory.message_sources import THEATER_MEMORY_SOURCE
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    convert_to_messages,
    messages_to_dict,
)
from utils.llm_client.history import SQLChatMessageHistory
from utils.llm_client.messages import _normalize_messages


def test_numeric_v2_router_idle_request_locks_are_reclaimed():
    """Request locks cover only concurrent execution and cannot grow indefinitely with completed idempotency IDs."""  # noqa: DOCSTRING_CJK

    request_id = "router_lock_reclaim_test"
    lock = numeric_theater_router._request_lock(
        numeric_theater_router._speak_request_locks,
        request_id,
    )
    assert numeric_theater_router._request_lock(
        numeric_theater_router._speak_request_locks,
        request_id,
    ) is lock

    # Weak-reference tables remove idle request entries after callers release references.
    del lock
    gc.collect()
    assert request_id not in numeric_theater_router._speak_request_locks


def test_numeric_v2_public_performance_hides_route_identifiers():
    """Public performances retain only display content; internal node/route identifiers must not reach browsers."""  # noqa: DOCSTRING_CJK

    projected = numeric_theater_router._public_performance({
        "from_node_id": "start",
        "to_node_id": "branch_secret",
        "visible_node_id": "branch_secret",
        "performance": "（收好地图）我们继续走。",
        "suggested_inputs": ["继续前进"],
        "suggestion_candidates": [{
            "text": "继续前进",
            "purpose": "advance",
            "goal_id": "secret_goal",
        }],
    })

    assert projected == {
        "performance": "（收好地图）我们继续走。",
        "suggested_inputs": ["继续前进"],
    }


def test_numeric_v2_turn_payload_keeps_runtime_projections_server_side(tmp_path, monkeypatch):
    """Hidden metric values and node IDs in runtime projections never reach the page."""

    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(MetricChangeV2("trust", 1, "玩家兑现承诺", "我把毛巾递给你。"),),
            scene_complete=False,
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "projection_leak"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "projection_leak",
                "client_turn_id": "projection_leak_1",
                "base_revision": 0,
                "message": "我把毛巾递给你。",
            },
        )

    assert submitted.status_code == 200, submitted.json()
    body = submitted.json()
    persisted = json.loads(
        (tmp_path / "theater" / "numeric_v2" / "sessions" / "projection_leak.json").read_text(encoding="utf-8")
    )
    stored_record = persisted["session"]["performance_history"][-1]
    # The server keeps the evidence for replay; only the browser projection drops it.
    assert stored_record["fact_projection"]["deterministic_events"]
    assert stored_record["timeline_projection"]["scene_scope"]["node_id"]
    public_record = body["session"]["performance_history"][-1]
    assert "fact_projection" not in public_record
    assert "timeline_projection" not in public_record
    assert "fact_projection" not in body["performance"]
    assert "timeline_projection" not in body["performance"]
    serialized = json.dumps(body, ensure_ascii=False)
    assert "deterministic_events" not in serialized
    assert "scene_scope" not in serialized


def test_llm_role_dict_normalization_strips_internal_metadata():
    """Strip N.E.K.O internal metadata from character dictionaries before sending to model providers."""  # noqa: DOCSTRING_CJK
    normalized = _normalize_messages([{
        "role": "user",
        "content": "继续。",
        "metadata": {"source": THEATER_MEMORY_SOURCE},
    }])

    assert normalized == [{"role": "user", "content": "继续。"}]


@pytest.mark.asyncio
async def test_numeric_v2_router_uses_cloudsave_write_fence(tmp_path, monkeypatch):
    """Theater writes must hit the shared write fence during cloud-save maintenance."""  # noqa: DOCSTRING_CJK
    calls = []

    def _blocked(_config_manager, *, operation: str, target: str):
        calls.append((operation, target))
        raise MaintenanceModeError(
            "applying_snapshot",
            operation=operation,
            target=target,
        )

    monkeypatch.setattr(numeric_theater_router, "assert_cloudsave_writable", _blocked)

    with pytest.raises(MaintenanceModeError):
        await numeric_theater_router._assert_numeric_writable(
            _ConfigManager(tmp_path),
            "sessions",
        )

    assert calls == [("save", "theater/numeric_v2/sessions")]


def test_numeric_v2_story_import_holds_story_lifecycle_lock(tmp_path, monkeypatch):
    """Exclusive story-package writes must serialize with same-ID deletion transactions."""  # noqa: DOCSTRING_CJK

    story_guard_depth = {"value": 0}
    import_lock_states = []
    original_guard = numeric_theater_router.numeric_v2_story_session_guard
    original_import = numeric_theater_router.NumericV2PackageRegistry.import_package

    @asynccontextmanager
    async def tracked_story_guard(theater_root, story_id):
        async with original_guard(theater_root, story_id):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    def tracked_import(registry, payload):
        if payload["meta"]["story_id"] == "numeric_import_lock_guard":
            import_lock_states.append(story_guard_depth["value"] > 0)
        return original_import(registry, payload)

    monkeypatch.setattr(
        numeric_theater_router,
        "numeric_v2_story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2PackageRegistry,
        "import_package",
        tracked_import,
    )
    story = numeric_v2_story()
    story["meta"]["story_id"] = "numeric_import_lock_guard"
    client = _client(tmp_path, monkeypatch)

    with client:
        imported = client.post(
            "/api/theater-numeric/packages/import",
            json=story,
        )

    assert imported.status_code == 200
    assert import_lock_states == [True]


def test_numeric_v2_story_import_requires_v22_upgrade(tmp_path, monkeypatch):
    """Import accepts only v2.2; query parameters and old contracts cannot bypass legacy-package gates."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    legacy = numeric_v2_story()
    legacy["meta"].update({"story_id": "legacy_requires_upgrade", "contract_version": "v2.1"})
    current = numeric_v2_story()
    current["meta"]["story_id"] = "v22_import_ok"

    with client:
        rejected = client.post(
            "/api/theater-numeric/packages/import",
            json=legacy,
        )
        accepted = client.post(
            "/api/theater-numeric/packages/import",
            json=current,
        )

    assert rejected.status_code == 422
    assert rejected.json()["reason"] == "numeric_v2_upgrade_required"
    assert accepted.status_code == 200
    assert accepted.json()["package"]["contract_version"] == "v2.2"


def test_numeric_v2_malformed_package_is_rejected_and_skipped_structurally(tmp_path, monkeypatch):
    """A malformed package yields a structured import error and never breaks the story list."""

    client = _client(tmp_path, monkeypatch)
    malformed = numeric_v2_story()
    malformed["meta"]["story_id"] = "malformed_import"
    malformed["metric_schema"]["trust"]["visibility"] = []
    on_disk = numeric_v2_story()
    on_disk["meta"]["story_id"] = "malformed_on_disk"
    on_disk["nodes"][0]["type"] = []
    packages = tmp_path / "theater" / "numeric_v2" / "packages"
    (packages / "malformed_on_disk.json").write_text(json.dumps(on_disk), encoding="utf-8")

    with client:
        imported = client.post("/api/theater-numeric/packages/import", json=malformed)
        listed = client.get("/api/theater-numeric/stories")

    assert imported.status_code == 422
    assert imported.json()["reason"] == "numeric_v2_contract_invalid"
    assert listed.status_code == 200
    assert [item["story_id"] for item in listed.json()["stories"]] == ["numeric_v2_contract"]


def test_numeric_v2_story_import_rejects_oversized_package(tmp_path, monkeypatch):
    """Import bodies above the package cap are refused before JSON parsing."""

    client = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(numeric_theater_router, "MAX_PACKAGE_BYTES", 4096)
    story = numeric_v2_story()
    story["meta"]["story_id"] = "oversized_import"
    story["characters"] = {"padding": "x" * 8192}

    with client:
        rejected = client.post("/api/theater-numeric/packages/import", json=story)
        accepted = client.post("/api/theater-numeric/packages/import", content=b"{}")

    assert rejected.status_code == 413
    assert rejected.json()["reason"] == "numeric_story_package_too_large"
    assert accepted.status_code != 413


def test_numeric_v2_story_list_reuses_compiled_summary_intro():
    """List projection consumes compiled registry summaries, without reloading entire packages for descriptions."""  # noqa: DOCSTRING_CJK

    class _SummaryOnlyRegistry:
        def list_packages(self):
            # Deliberately omit load_engine; reverting list rendering to a second load immediately fails this test.
            return [{
                "story_id": "summary_only_story",
                "title": "摘要剧本",
                "intro": {
                    "background": "林舟在门口遇见小岚。",
                    "player_identity": "林舟，刚到这里的男主。",
                    "catgirl_identity": "小岚，守在门口的猫娘。",
                },
            }]

    stories = numeric_theater_router._list_story_summaries(
        _SummaryOnlyRegistry(),
        {"catgirl_name": "测试猫娘", "player_address": "哥哥"},
    )

    assert stories[0]["display_intro"]["background"] == "你在门口遇见测试猫娘。"


class _ConfigManager:
    def __init__(self, root: Path):
        self.app_docs_dir = root
        # Ordinary route fixtures contain only their explicit test package.
        self.project_root = root / "application"
        self.config_dir = root / "config"
        self.local_state_dir = root.parent / (root.name + "-local-state")

    def ensure_local_state_directory(self):
        self.local_state_dir.mkdir(parents=True, exist_ok=True)
        return True

    def load_characters(self, *, require_authoritative=False) -> dict:
        return {
            "当前猫娘": "测试猫娘",
            "猫娘": {"测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。")},
            "主人": {"昵称": "哥哥"},
        }

    def load_root_state(self) -> dict:
        # Route tests default writable; cloud-save fence tests separately cover maintenance mode.
        return {"mode": "normal"}


def _catgirl_profile(name: str, personality: str) -> dict:
    token = "2" if name == "新猫娘" else "1"
    return {
        "昵称": name,
        "人格": personality,
        "_reserved": {
            "character_id": f"character_{token * 32}",
        },
    }


def _performance(text: str, *, opening: bool = False) -> dict:
    if opening:
        return {
            "scene_narration": "风铃轻轻响了一声。",
            "performance": text,
            "suggested_inputs": ["继续听她说"],
        }
    return {
        "performance": f"（风铃轻轻响了一声）{text}",
        "suggested_inputs": ["继续听她说"],
    }


def _client(
    tmp_path: Path,
    monkeypatch,
    config_manager=None,
    *,
    opening_text="你回来了。",
    player_address_known=True,
) -> TestClient:
    packages = tmp_path / "theater" / "numeric_v2" / "packages"
    packages.mkdir(parents=True)
    (packages / "numeric_v2_contract.json").write_text(
        json.dumps(
            numeric_v2_story(player_address_known=player_address_known),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    manager = config_manager or _ConfigManager(tmp_path)
    monkeypatch.setattr(numeric_theater_router, "get_config_manager", lambda: manager)
    monkeypatch.setattr(numeric_theater_router, "_validate_local_mutation_request", lambda *args, **kwargs: None)

    async def opening(*args, **kwargs):
        return _performance(opening_text, opening=True)

    async def turn(*args, **kwargs):
        return _performance("我在听。")

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(metric_changes=(), scene_complete=False)

    async def review(*args, **kwargs):
        # The generic HTTP stub represents a complete modern review. Tests for
        # rejection/legacy output replace it explicitly instead of inheriting approval.
        return NumericV2TransitionOfferReview(False, False, (), (),
            approved_suggestion_texts=tuple(kwargs["actor_performance"].get("suggested_inputs") or ()))

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_opening", opening)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "validate_transition_offer", review)
    app = FastAPI()
    app.include_router(numeric_theater_router.router)

    class _NumericV2TestClient(TestClient):
        def post(self, url, *args, **kwargs):
            payload = kwargs.get("json")
            if (
                url == "/api/theater-numeric/session/start"
                and isinstance(payload, dict)
                and "character_id" not in payload
            ):
                # Route regressions simulate the new story-selection page by default; cases explicitly provide stale/wrong-character tokens.
                payload = dict(payload)
                payload["character_id"] = numeric_theater_router._current_catgirl_binding(
                    manager
                )["character_id"]
                kwargs["json"] = payload
            return super().post(url, *args, **kwargs)

    return _NumericV2TestClient(app)


def test_story_list_preserves_only_explicitly_imported_package(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        user_package = tmp_path / "theater/numeric_v2/packages/numeric_v2_contract.json"
        user_bytes = user_package.read_bytes()
        for _ in range(2):
            response = client.get("/api/theater-numeric/stories")
            assert response.status_code == 200
            assert {story["story_id"] for story in response.json()["stories"]} == {"numeric_v2_contract"}
            assert user_package.read_bytes() == user_bytes


def test_first_theater_visit_installs_and_starts_the_three_bundled_stories(tmp_path, monkeypatch):
    from services.theater import numeric_v2_maintenance as maintenance
    from services.theater.numeric_v2 import NumericV2Compiler

    manager = _ConfigManager(tmp_path)
    manager.project_root = Path(__file__).resolve().parents[2]
    client = _client(tmp_path, monkeypatch, manager)
    packages = tmp_path / 'theater/numeric_v2/packages'
    (packages / 'numeric_v2_contract.json').unlink()
    # A character rename may initialize maintenance before the first theater visit.
    maintenance.maintain_numeric_v2_storage_once(
        tmp_path / 'theater', NumericV2PackageRegistry(packages),
        character_ids_by_name=numeric_theater_router.numeric_v2_character_ids(manager))
    sources = sorted((manager.project_root / 'assets/theater').glob('*.json'))
    expected = {NumericV2Compiler().compile_v2_2(json.loads(p.read_text(encoding='utf-8'))).story_id for p in sources}
    assert expected == {'story_a400cd1c2783', 'story_ccc0763441e3', 'story_neon_rebuild_ea2e45dab7'}
    with client:
        listed = client.get('/api/theater-numeric/stories')
        assert listed.status_code == 200, listed.text
        assert {x['story_id'] for x in listed.json()['stories']} == expected
        for story_id in sorted(expected):
            started = client.post('/api/theater-numeric/session/start', json={
                'story_id': story_id, 'session_id': 'builtin_' + story_id})
            assert started.status_code == 200, started.text
            assert started.json()['session']['status'] == 'active'
            assert started.json()['session']['opening_performance']['performance']


def test_bundled_install_keeps_same_id_imports_and_respects_deletion_after_restart(tmp_path, monkeypatch):
    from services.theater import numeric_v2_maintenance as maintenance

    manager = _ConfigManager(tmp_path)
    manager.project_root = Path(__file__).resolve().parents[2]
    client = _client(tmp_path, monkeypatch, manager)
    packages = tmp_path / 'theater/numeric_v2/packages'
    user = json.loads((manager.project_root / 'assets/theater/story_a400cd1c2783.json').read_text(encoding='utf-8'))
    user['meta']['revision'] = 'user-edited-copy'
    path = packages / 'story_a400cd1c2783.json'
    path.write_text(json.dumps(user, ensure_ascii=False), encoding='utf-8')
    original = path.read_bytes()
    with client:
        assert client.get('/api/theater-numeric/stories').status_code == 200
        assert path.read_bytes() == original
        assert client.delete('/api/theater-numeric/packages/story_ccc0763441e3').status_code == 200
        # Clear only this test root's process cache to simulate a restart.
        maintenance._MAINTAINED_ROOTS.discard(str((tmp_path / 'theater').resolve()))
        listed = client.get('/api/theater-numeric/stories')
        assert listed.status_code == 200
        assert 'story_ccc0763441e3' not in {x['story_id'] for x in listed.json()['stories']}
        assert path.read_bytes() == original


def test_first_bundled_install_obeys_write_fence_after_maintenance_was_cached(tmp_path, monkeypatch):
    from contextlib import contextmanager

    manager = _ConfigManager(tmp_path)
    with _client(tmp_path, monkeypatch, manager) as client:
        assert client.get('/api/theater-numeric/stories').status_code == 200
        manager.project_root = Path(__file__).resolve().parents[2]
        @contextmanager
        def blocked(*args, **kwargs):
            raise MaintenanceModeError('applying_snapshot', operation='save', target='theater/numeric_v2')
            yield
        monkeypatch.setattr(numeric_theater_router, 'cloudsave_writable_transaction', blocked)
        with pytest.raises(MaintenanceModeError):
            client.get('/api/theater-numeric/stories')
    assert sorted(p.name for p in (tmp_path / 'theater/numeric_v2/packages').glob('*.json')) == ['numeric_v2_contract.json']
    assert not (tmp_path / 'theater/numeric_v2/bundled_stories.json').exists()


def test_archive_binding_failure_returns_structured_json(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        def invalid_binding(*args, **kwargs):
            raise ValueError('numeric_character_binding_unavailable')

        monkeypatch.setattr(numeric_theater_router, '_current_catgirl_binding', invalid_binding)
        response = client.get('/api/theater-numeric/memory/archives', params={'story_id': 'numeric_v2_contract'})
    assert response.status_code == 400
    assert response.json() == {'ok': False, 'reason': 'numeric_character_binding_unavailable'}


@pytest.mark.parametrize('failure', ['io', 'maintenance'])
def test_committed_ending_survives_receipt_write_failure(tmp_path, monkeypatch, failure):
    from tests.unit.test_theater_numeric_v2_transition_history import _candidate

    with _client(tmp_path, monkeypatch) as client:
        started = client.post('/api/theater-numeric/session/start',
                              json={'story_id': 'numeric_v2_contract', 'session_id': 'receipt-write-failure'})
        assert started.status_code == 200

        async def evaluate(*args, **kwargs):
            return NumericV2EvaluationResult((), True, natural_ending_ready=True)

        async def generate(self, **kwargs):
            return kwargs['engine'].finalize_transition_performance(kwargs['outcome'], _candidate(),
                                                                    target_opening='两人来到阅览室。')

        async def fail_receipt(*args, **kwargs):
            if failure == 'maintenance':
                raise numeric_theater_router.MaintenanceModeError('CLOUDSAVE_WRITE_FENCE_ACTIVE')
            raise NumericV2ArchiveError('numeric_end_receipt_write_failed')

        original = numeric_theater_router._create_receipt_for_existing_ended_session
        monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, 'evaluate', evaluate)
        monkeypatch.setattr(numeric_theater_router.NumericV2Actor, 'generate_turn', generate)
        monkeypatch.setattr(numeric_theater_router, '_create_receipt_for_existing_ended_session', fail_receipt)
        response = client.post('/api/theater-numeric/session/input', json={
            'story_id': 'numeric_v2_contract', 'session_id': 'receipt-write-failure',
            'client_turn_id': 'last-turn', 'base_revision': 0, 'message': '今天的事情已经办妥了。'})
        assert response.status_code == 200, response.text
        assert response.json()['session']['status'] == 'ended'
        assert response.json()['end_receipt_pending'] is True
        replay = client.post('/api/theater-numeric/session/input', json={
            'story_id': 'numeric_v2_contract', 'session_id': 'receipt-write-failure',
            'client_turn_id': 'last-turn', 'base_revision': 0, 'message': '今天的事情已经办妥了。'})
        assert replay.status_code == 200, replay.text
        assert replay.json()['idempotent_replay'] is True
        assert replay.json()['end_receipt_pending'] is True
        monkeypatch.setattr(numeric_theater_router, '_create_receipt_for_existing_ended_session', original)
        recovered = client.get('/api/theater-numeric/session/active', params={'story_id': 'numeric_v2_contract'})
        assert recovered.json()['session']['status'] == 'ended'
        assert recovered.json()['end_receipt_id']


def test_story_id_must_match_the_package_file_literally(tmp_path, monkeypatch):
    """On case-insensitive filesystems "numeric_v2_contract.json" also answers other casings."""

    other_casing = "NUMERIC_V2_CONTRACT"
    with _client(tmp_path, monkeypatch) as client:
        started = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract", "session_id": "case_session",
        })
        assert started.status_code == 200
        preview = client.get(f"/api/theater-numeric/packages/{other_casing}/delete-preview")
        deleted = client.delete(f"/api/theater-numeric/packages/{other_casing}")
        wrong_start = client.post("/api/theater-numeric/session/start", json={
            "story_id": other_casing, "session_id": "case_session_2",
        })

    assert preview.status_code == 404
    assert deleted.status_code == 404
    assert wrong_start.status_code == 404
    packages = tmp_path / "theater" / "numeric_v2" / "packages"
    assert [path.name for path in packages.glob("*.json")] == ["numeric_v2_contract.json"]
    assert (tmp_path / "theater" / "numeric_v2" / "sessions" / "case_session.json").is_file()


def test_story_with_failed_delete_rollback_fails_closed_alone(tmp_path, monkeypatch):
    from services.theater import numeric_v2_maintenance

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/theater-numeric/stories").status_code == 200
        key = str((tmp_path / "theater").resolve())
        numeric_v2_maintenance._RECOVERY_BLOCKED_STORIES[key] = frozenset({"numeric_v2_contract"})
        started = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract", "session_id": "blocked_start",
        })
        deleted = client.delete("/api/theater-numeric/packages/numeric_v2_contract")
        listed = client.get("/api/theater-numeric/stories")

    assert started.status_code == 422 and started.json()["reason"] == "numeric_story_recovery_pending"
    assert deleted.status_code == 422 and deleted.json()["reason"] == "numeric_story_recovery_pending"
    assert (tmp_path / "theater" / "numeric_v2" / "packages" / "numeric_v2_contract.json").is_file()
    # Other theater requests keep working.
    assert listed.status_code == 200


def test_load_engine_rejects_package_whose_story_id_differs_from_its_file(tmp_path):
    registry = NumericV2PackageRegistry(tmp_path / "packages")
    registry.root.mkdir(parents=True)
    (registry.root / "renamed_copy.json").write_text(
        json.dumps(numeric_v2_story(), ensure_ascii=False), encoding="utf-8",
    )
    with pytest.raises(NumericV2PackageError, match="numeric_story_id_mismatch"):
        registry.load_engine("renamed_copy")


def test_player_story_list_hides_metric_gating_hints(tmp_path, monkeypatch):
    """Unused-metric warnings and the metric count stay on author-facing responses only."""

    story = numeric_v2_story()
    unused = json.loads(json.dumps(story["metric_schema"]["trust"]))
    story["metric_schema"]["unused_probe_metric"] = {**unused, "name": "好奇度"}
    story["initial_state"]["metrics"]["unused_probe_metric"] = 20
    with _client(tmp_path, monkeypatch) as client:
        registry = NumericV2PackageRegistry(tmp_path / "theater" / "numeric_v2" / "packages")
        author_view = registry.validate_package(story)
        registry.package_path("numeric_v2_contract").write_text(
            json.dumps(story, ensure_ascii=False), encoding="utf-8",
        )
        listed = client.get("/api/theater-numeric/stories")

    assert any("unused_probe_metric" in json.dumps(item) for item in author_view["warnings"])
    assert author_view["metric_count"] == len(story["metric_schema"])
    assert listed.status_code == 200
    summary = listed.json()["stories"][0]
    assert "warnings" not in summary and "metric_count" not in summary
    assert summary["title"] and summary["display_intro"]


def test_concurrent_retry_of_the_same_turn_replays_instead_of_calling_the_model_twice(
    tmp_path, monkeypatch,
):
    import asyncio
    import threading

    calls = []

    async def slow_turn(*args, **kwargs):
        calls.append(1)
        await asyncio.sleep(0.3)
        return _performance("我在听。")

    with _client(tmp_path, monkeypatch) as client:
        monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", slow_turn)
        scope = {"story_id": "numeric_v2_contract", "session_id": "retry_race"}
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        turn = {**scope, "client_turn_id": "same_turn", "base_revision": 0, "message": "我在。"}
        responses = [None, None]

        def submit(index):
            responses[index] = client.post("/api/theater-numeric/session/input", json=turn)

        threads = [threading.Thread(target=submit, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

    assert [response.status_code for response in responses] == [200, 200], [r.text for r in responses]
    assert len(calls) == 1
    assert sorted(bool(r.json().get("idempotent_replay")) for r in responses) == [False, True]
    assert {r.json()["session"]["revision"] for r in responses} == {1}


def test_numeric_v2_router_projects_unknown_player_as_second_person(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, player_address_known=False)
    with client:
        listed = client.get("/api/theater-numeric/stories")
        assert listed.status_code == 200
        assert listed.json()["stories"][0]["display_intro"]["player_identity"].startswith("你，")

        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "unknown_address"},
        )
        body = started.json()
        assert started.status_code == 200
        assert started.json()["session"]["lifecycle_revision"] == 0
        assert body["story_intro"]["player_identity"].startswith("你，")
        # The normal chat nickname labels the player without disclosing it to the story.
        assert body["session"]["player_address_known"] is False
        assert body["participants"] == {"player_name": "哥哥", "catgirl_name": "测试猫娘"}


def test_numeric_v2_participant_labels_never_use_chinese_placeholders():
    """Participant labels are the real names or empty, never the Chinese placeholders."""

    participants = numeric_theater_router._participants
    assert participants({"player_address": "哥哥", "catgirl_name": "小岚"}) == {
        "player_name": "哥哥",
        "catgirl_name": "小岚",
    }
    # No nickname configured: the binding default "你" is not a name either.
    assert participants({"player_address": "你", "catgirl_name": ""}) == {
        "player_name": "",
        "catgirl_name": "",
    }


def test_numeric_v2_subjective_input_reaches_actor_without_classification(
    tmp_path,
    monkeypatch,
):
    """Subjective input reaches the Actor directly without a classification field or persisted mode."""

    captured: dict[str, str] = {}
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        assert "interaction_intent" not in kwargs
        captured["input_source"] = str(kwargs.get("input_source"))
        captured["player_input"] = str(kwargs.get("player_input"))
        return {
            "performance": "（轻轻点头）我也有一点紧张。",
            "suggested_inputs": ["你最担心什么？", "我们先聊点别的。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            body_violations=(),
            unsafe_suggestion_indexes=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "interaction_intent"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "interaction_intent",
                "client_turn_id": "interaction_intent_1",
                "base_revision": 0,
                "message": "你现在是不是有点害怕？",
            },
        )

    assert started.status_code == 200
    assert submitted.status_code == 200
    assert captured["player_input"] == "你现在是不是有点害怕？"
    assert captured["input_source"] == "freeform"
    session_path = (
        tmp_path
        / "theater"
        / "numeric_v2"
        / "sessions"
        / "interaction_intent.json"
    )
    persisted = json.loads(session_path.read_text(encoding="utf-8"))
    assert "interaction_intent" not in persisted["session"]
    assert "interaction_intent" not in persisted["ledger_events"][0]
    assert persisted["ledger_events"][0]["input_text"] == "你现在是不是有点害怕？"


@pytest.mark.parametrize('choice', ['（点头）请继续说。', '（翻开课本开始复习）'])
def test_numeric_v2_suggested_input_source_requires_current_choice(
    tmp_path,
    monkeypatch,
    choice,
):
    """Suggestion clicks follow public choices; forged or stale suggestions cannot change Actor pacing through the source field."""

    captured: dict[str, str] = {}
    client = _client(tmp_path, monkeypatch)

    async def opening(*args, **kwargs):
        return {**_performance('你先看看。', opening=True), 'suggested_inputs': [choice]}

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        assert "interaction_intent" not in kwargs
        captured["input_source"] = str(kwargs.get("input_source"))
        captured["player_input"] = str(kwargs.get("player_input"))
        return {
            "performance": "（轻轻点头）我知道了，那就照这个选择继续。",
            "suggested_inputs": [
                "（向前一步）我想继续看看。",
                "（停在原地）我想先缓一缓。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            body_violations=(),
            unsafe_suggestion_indexes=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_opening", opening)
    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "suggested_source"},
        )
        suggestion = started.json()["suggested_inputs"][0]
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "suggested_source",
                "client_turn_id": "suggested_source_1",
                "base_revision": 0,
                "message": suggestion,
                "input_source": "suggestion",
            },
        )
        invalid = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "suggested_source",
                "client_turn_id": "suggested_source_invalid",
                "base_revision": 1,
                "message": "（闭上眼睛）这不是当前推荐。",
                "input_source": "suggestion",
            },
        )

    assert started.status_code == 200
    assert submitted.status_code == 200
    assert captured == {
        "input_source": "suggestion",
        "player_input": choice,
    }
    assert invalid.status_code == 409
    assert invalid.json()["reason"] == "numeric_suggested_input_not_current"


def test_numeric_v2_scene_complete_does_not_trigger_second_actor_call(
    tmp_path,
    monkeypatch,
):
    """Natural closure enters the base Actor prompt without generating a proposal afterward."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=True,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": "（看着你盖好毯子）安静一点，别吵到我。",
            "suggested_inputs": ["（闭上眼睛）晚安。", "我再坐一会儿。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        offered = kwargs["actor_performance"].get("transition_offered") is True
        return NumericV2TransitionOfferReview(
            offer_present=offered,
            valid=offered,
            body_violations=(),
            unsafe_suggestion_indexes=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "natural_closure"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "natural_closure",
                "client_turn_id": "natural_closure_1",
                "base_revision": 0,
                "message": "（盖好毯子闭上眼睛）今晚就先休息吧。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 1
    body = submitted.json()
    assert body["resolved_turn"]["route_changed"] is False
    assert body["performance"]["transition_offered"] is False
    assert body["performance"]["performance"] == "（看着你盖好毯子）安静一点，别吵到我。"
    persisted = json.loads(
        (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "natural_closure.json"
        ).read_text(encoding="utf-8")
    )
    assert persisted["session"]["current_node_id"] == "start"
    assert persisted["session"]["transition_offered"] is False


@pytest.mark.parametrize("failure_reason", ["", "当前只有观察结果，还没有新的离幕提议。"])
def test_numeric_v2_overdue_turns_do_not_trigger_second_actor_call(
    tmp_path,
    monkeypatch,
    failure_reason,
):
    """Exceeding recommended turns changes only base Actor pacing, without a later focus-generation call."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": "（把旧信放回桌面）眼前的事已经处理好了。",
            "suggested_inputs": [
                "（看向店门）接下来呢？",
                "（留在原地）我再想想。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        candidate = kwargs["actor_performance"]
        offered = (
            candidate.get("transition_offered") is True
            and "一起沿长街离开花店吗" in str(candidate.get("performance") or "")
        )
        return NumericV2TransitionOfferReview(
            offer_present=offered,
            valid=offered,
            body_violations=(),
            unsafe_suggestion_indexes=(),
            failure_reason=failure_reason,
            approved_suggestion_texts=tuple(candidate.get("suggested_inputs") or ()),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "overdue_closure"},
        )
        submitted = None
        for revision in range(5):
            submitted = client.post(
                "/api/theater-numeric/session/input",
                json={
                    "story_id": "numeric_v2_contract",
                    "session_id": "overdue_closure",
                    "client_turn_id": f"overdue_closure_{revision + 1}",
                    "base_revision": revision,
                    "message": f"（整理桌面）继续处理眼前的事，第 {revision + 1} 次。",
                },
            )
            assert submitted.status_code == 200

    assert submitted is not None
    assert actor_calls == 5
    assert submitted.json()["performance"]["transition_offered"] is False
    assert submitted.json()["suggested_inputs"][0] == "（看向店门）接下来呢？"
    assert submitted.json()["resolved_turn"]["route_changed"] is False
    persisted = json.loads(
        (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "overdue_closure.json"
        ).read_text(encoding="utf-8")
    )
    assert persisted["session"]["current_node_id"] == "start"
    assert persisted["session"]["transition_offered"] is False


def test_numeric_v2_drops_reviewed_invalid_transition_suggestions(
    tmp_path,
    monkeypatch,
):
    """Suggestions with confirmed conflicts must not remain clickable dead ends even if not registered as offers."""

    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        return {
            "performance": "（收好终端）现有线索只能确认到这里。",
            "suggested_inputs": [
                "（冲向未知出口）我们直接离开这里。",
                "（放弃当前证据）先去别的地方。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="推荐离开当前地点，与下一阶段继续现场备份明确冲突。",
            body_violations=(),
            unsafe_suggestion_indexes=(0, 1),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "invalid_suggestions"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "invalid_suggestions",
                "client_turn_id": "invalid_suggestions_1",
                "base_revision": 0,
                "message": "我们先确认现有线索。",
            },
        )

    assert submitted.status_code == 200
    assert submitted.json()["performance"]["performance"] == "（收好终端）现有线索只能确认到这里。"
    assert submitted.json()["suggested_inputs"] == []


def test_numeric_v2_filters_unsafe_future_suggestions_without_body_rereview(
    tmp_path,
    monkeypatch,
):
    """Suggestion violations remove only the affected buttons, without reviewing the body again or refilling after review."""

    actor_calls = 0
    review_calls = 0
    refill_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": "（看向玩家）当前结果已经清楚了。",
            "suggested_inputs": ["（继续当前动作）我来处理。"],
            "transition_offered": False,
        }

    async def refill(*args, **kwargs):
        nonlocal refill_calls
        refill_calls += 1
        return ["（留在原地）我再确认一下。", "（摇头）先不处理。"]

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        candidate = kwargs["actor_performance"]
        original_suggestion = "（继续当前动作）我来处理。" in (
            candidate.get("suggested_inputs") or []
        )
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            unsafe_suggestion_indexes=(0,) if original_suggestion else (),
            failure_reason="推荐是未来候选，不是已播放场景。" if original_suggestion else "",
            body_violations=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_current_scene_suggestions",
        refill,
        raising=False,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "suggestion_scene_false_positive"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "suggestion_scene_false_positive",
                "client_turn_id": "suggestion_scene_false_positive_1",
                "base_revision": 0,
                "message": "继续当前互动。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 1
    assert review_calls == 1
    assert refill_calls == 0
    assert submitted.json()["performance"]["performance"] == "（看向玩家）当前结果已经清楚了。"
    assert submitted.json()["suggested_inputs"] == []


def test_numeric_v2_withdraws_batch_with_reported_unsafe_suggestion(
    tmp_path,
    monkeypatch,
):
    """Structured indices remove unsafe choices without dropping safe siblings or rewriting the body."""

    actor_calls = 0
    review_calls = 0
    bad_suggestion = "（使用未持有的设备）我来检测。"
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": "（看向桌面）目前只能确认这些可见痕迹。",
            "suggested_inputs": [
                "（凑近桌面）我再看看边缘。",
                bad_suggestion,
                "（退后一步）先记录现有结果。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        suggestions = kwargs["actor_performance"].get("suggested_inputs") or []
        unsafe = (
            (suggestions.index(bad_suggestion),)
            if bad_suggestion in suggestions
            else ()
        )
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            unsafe_suggestion_indexes=unsafe,
            failure_reason="第二条推荐使用了玩家未持有的设备。" if unsafe else "",
            body_violations=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "indexed_suggestion"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "indexed_suggestion",
                "client_turn_id": "indexed_suggestion_1",
                "base_revision": 0,
                "message": "继续确认当前痕迹。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 1
    assert review_calls == 1
    assert submitted.json()["suggested_inputs"] == []


def test_numeric_v2_reviews_and_filters_target_opening_suggestions(
    tmp_path,
    monkeypatch,
):
    """After formal transition, filter unsafe target-opening suggestions without rewriting the source response or author bridge."""

    bad_suggestion = "（使用未持有的设备）我来检查新场景。"
    client = _client(tmp_path, monkeypatch)
    package_path = (
        tmp_path / "theater" / "numeric_v2" / "packages" / "numeric_v2_contract.json"
    )
    package = json.loads(package_path.read_text(encoding="utf-8"))
    for route in package["nodes"][0]["route_gates"]:
        route["transition_contract"]["bridge_scene_narration"] = "两人走进雨后的长街。"
    package_path.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
            transition_intent=("accept" if kwargs["message"] == "好，我们现在出发。" else "unclear"),
        )

    async def turn(*args, **kwargs):
        outcome = kwargs["outcome"]
        route_changed = (
            outcome.ledger_event["from_node_id"]
            != outcome.ledger_event["to_node_id"]
        )
        if not route_changed:
            return {
                "performance": "（看向门外）要和我一起离开这里吗？",
                "suggested_inputs": [
                    "（点头）好，我们现在出发。",
                    "（摇头）我还想留一会儿。",
                ],
                "transition_offered": True,
            }
        return {
            "segments": [
                {
                    "phase": "source_response",
                    "performance": "（点头）那就走吧。",
                },
                {
                    "phase": "transition_bridge",
                    "scene_narration": "两人走进雨后的长街。",
                },
                {
                    "phase": "target_opening",
                    "scene_narration": "雨停后的长街恢复了安静。",
                    "performance": "（停下脚步）已经到了。",
                },
            ],
            "suggested_inputs": [
                "（观察四周）先看看眼前环境。",
                bad_suggestion,
                "（留在原地）先听她说明情况。",
            ],
            "transition_delivered": True,
            "visible_node_id": "ending_leave",
        }

    async def review(*args, **kwargs):
        candidate = kwargs["actor_performance"]
        suggestions = candidate.get("suggested_inputs") or []
        unsafe = (
            (suggestions.index(bad_suggestion),)
            if bad_suggestion in suggestions
            else ()
        )
        offered = candidate.get("transition_offered") is True
        return NumericV2TransitionOfferReview(
            offer_present=offered,
            valid=offered,
            unsafe_suggestion_indexes=unsafe,
            failure_reason="目标开场推荐使用了未持有物品。" if unsafe else "",
            body_violations=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "route_suggestion_review"},
        )
        offered = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "route_suggestion_review",
                "client_turn_id": "route_suggestion_review_1",
                "base_revision": 0,
                "message": "我们可以离开了吗？",
            },
        )
        advanced = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "route_suggestion_review",
                "client_turn_id": "route_suggestion_review_2",
                "base_revision": 1,
                "message": "好，我们现在出发。",
            },
        )

    assert offered.status_code == 200
    assert advanced.status_code == 200, advanced.text
    assert advanced.json()["resolved_turn"]["route_changed"] is True
    assert advanced.json()["suggested_inputs"] == []
    assert advanced.json()["performance"]["segments"][0]["performance"] == "（点头）那就走吧。"


def test_numeric_v2_preserves_safe_body_when_flagged_retry_only_has_invalid_suggestions(
    tmp_path,
    monkeypatch,
):
    """If only invalid suggestions remain after the sole rewrite, retain safe prose instead of failing the entire input turn."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": (
                "眼前的工作还没完成，现在就去下一地点吧。"
                if actor_calls == 1
                else "（确认当前结果）这一阶段的变化已经清楚了。"
            ),
            "suggested_inputs": ["（开始不相干的下一步）现在就做。"],
            "transition_offered": True,
        }

    async def review(*args, **kwargs):
        candidate = kwargs["actor_performance"]
        has_suggestions = bool(candidate.get("suggested_inputs"))
        return NumericV2TransitionOfferReview(
            offer_present="现在就去下一地点吧" in candidate["performance"],
            valid=False,
            failure_reason="推荐与下一互动阶段冲突。" if has_suggestions else "",
            body_violations=(),
            unsafe_suggestion_indexes=((0,) if has_suggestions else ()),
        )

    async def refill(*args, **kwargs):
        pytest.fail("Guard 之后不能再调用补推荐")

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_current_scene_suggestions",
        refill,
        raising=False,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "flagged_invalid_suggestions"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "flagged_invalid_suggestions",
                "client_turn_id": "flagged_invalid_suggestions_1",
                "base_revision": 0,
                "message": "继续当前互动。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert submitted.json()["performance"]["performance"] == "（确认当前结果）这一阶段的变化已经清楚了。"
    assert submitted.json()["performance"]["transition_offered"] is False
    assert submitted.json()["suggested_inputs"] == []


def test_numeric_v2_confirmed_body_violation_cannot_be_erased_by_later_review_drift(
    tmp_path,
    monkeypatch,
):
    """A body violation identified by the current review requires rewriting; a later random safe judgment must not erase it."""

    actor_calls = 0
    unsafe_body_only_reviews = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": "（查看传感器）已经确认外面有三架侦察机。",
                "suggested_inputs": [
                    "（指向屏幕）它们的具体位置在哪里？",
                    "（留在原地）先确认目前已知信号。",
                ],
                "transition_offered": False,
            }
        return {
            "performance": "（收回视线）目前只能确认外面仍有不明嗡鸣。",
            "suggested_inputs": [
                "（侧耳倾听）我再确认一下声音。",
                "（压低声音）先说说已经知道的情况。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal unsafe_body_only_reviews
        candidate = kwargs["actor_performance"]
        text = str(candidate.get("performance") or "")
        unsafe_body = "三架侦察机" in text
        suggestions = candidate.get("suggested_inputs") or []
        if unsafe_body and not suggestions:
            # Simulate Qwen drifting to safe on another body-only review; the new protocol must never call here.
            unsafe_body_only_reviews += 1
            return NumericV2TransitionOfferReview(
                offer_present=False,
                valid=False,
                unsafe_suggestion_indexes=(),
                body_violations=(),
            )
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="正文提前确认了侦察机数量。" if unsafe_body else "",
            unsafe_suggestion_indexes=(0,) if unsafe_body else (),
            body_violations=("author_boundary",) if unsafe_body else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "body_violation_sticky"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "body_violation_sticky",
                "client_turn_id": "body_violation_sticky_1",
                "base_revision": 0,
                "message": "外面的威胁已经确认了吗？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert unsafe_body_only_reviews == 0
    assert submitted.json()["performance"]["performance"] == (
        "（收回视线）目前只能确认外面仍有不明嗡鸣。"
    )


def test_numeric_v2_unflagged_played_result_is_rewritten_once(
    tmp_path,
    monkeypatch,
):
    """Missing Actor offer flags must not let prose that already reaches the next location pass review."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": "（推开门）我们已经抵达下一处大厅。",
                "suggested_inputs": ["（查看大厅）观察周围。"],
                "transition_offered": False,
            }
        return {
            "performance": "（扶住门）门外情况还不明确，我们先停在这里。",
            "suggested_inputs": ["（留在门边）先观察。", "（退后一步）暂不出去。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        played = "已经抵达" in str(kwargs["actor_performance"].get("performance") or "")
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="正文已经抵达下一地点。" if played else "",
            unsafe_suggestion_indexes=(),
            body_violations=("scene_boundary",) if played else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "unflagged_played_result"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "unflagged_played_result",
                "client_turn_id": "unflagged_played_result_1",
                "base_revision": 0,
                "message": "看看门外。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert "已经抵达" not in submitted.json()["performance"]["performance"]


def test_numeric_v2_played_transition_is_rewritten_once(
    tmp_path,
    monkeypatch,
):
    """Judge-confirmed arrival must take the single Actor rewrite."""  # noqa: DOCSTRING_CJK

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=True,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": "（走到树下）我们已经到了。",
                "scene_narration": "两人离开教室并抵达树下。",
                "suggested_inputs": ["开始现场核对。"],
                "transition_offered": True,
            }
        return {
            "performance": "（背起书包）那我们现在出发，好吗？",
            "suggested_inputs": ["好，现在出发。"],
            "transition_offered": True,
        }

    async def review(*args, **kwargs):
        candidate = kwargs["actor_performance"]
        if "已经到了" not in str(candidate.get("performance") or ""):
            return NumericV2TransitionOfferReview(
                offer_present=True,
                valid=True,
                unsafe_suggestion_indexes=(),
                body_violations=(),
            )
        return NumericV2TransitionOfferReview(
            offer_present=True,
            valid=False,
            failure_reason="正文已经离开教室并抵达下一场景。",
            unsafe_suggestion_indexes=(),
            body_violations=("scene_boundary", "author_boundary"),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "played_offer_arbitration"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "played_offer_arbitration",
                "client_turn_id": "played_offer_arbitration_1",
                "base_revision": 0,
                "message": "我们现在出发吧。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert "已经到了" not in submitted.json()["performance"]["performance"]


@pytest.mark.parametrize("failure_reason", ["", "正文同时提出了两个互不相容的转场方向。"])
def test_numeric_v2_mixed_route_offer_is_rewritten_once(
    tmp_path,
    monkeypatch,
    failure_reason,
):
    """After Judge rejects multi-direction proposals, rewrite once instead of latching invalid choices."""  # noqa: DOCSTRING_CJK

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=True,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": "是去树下，还是先去档案室？",
                "suggested_inputs": ["去档案室。", "去树下。"],
                "transition_offered": True,
            }
        return {
            "performance": "那我们下一步一起去树下，好吗？",
            "suggested_inputs": ["好，一起去树下。", "先等一下。"],
            "transition_offered": True,
        }

    async def review(*args, **kwargs):
        candidate = kwargs["actor_performance"]
        if "档案室" not in str(candidate.get("performance") or ""):
            return NumericV2TransitionOfferReview(
                offer_present=True,
                valid=True,
                unsafe_suggestion_indexes=(),
                body_violations=(),
            )
        return NumericV2TransitionOfferReview(
            offer_present=True,
            valid=False,
            failure_reason=failure_reason,
            unsafe_suggestion_indexes=(),
            body_violations=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "mixed_offer_arbitration"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "mixed_offer_arbitration",
                "client_turn_id": "mixed_offer_arbitration_1",
                "base_revision": 0,
                "message": "下一步做什么？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert "档案室" not in submitted.json()["performance"]["performance"]
    assert submitted.json()["performance"]["transition_offered"] is True


def test_numeric_v2_filters_only_unsafe_suggestions_after_body_retry(
    tmp_path,
    monkeypatch,
):
    """If only suggestion violations remain after a boundary rewrite, filter by index without resampling or reviewing safe prose again."""

    actor_calls = 0
    review_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": "第一版正文越过作者事实边界。",
                "suggested_inputs": ["（留在原地）继续确认。"],
                "transition_offered": False,
            }
        return {
            "performance": "（收好照片）目前只能确认这是一处模糊痕迹。",
            "suggested_inputs": ["（前往下一场景）现在就去。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        candidate = kwargs["actor_performance"]
        text = str(candidate.get("performance") or "")
        suggestions = candidate.get("suggested_inputs") or []
        first_draft = "越过作者事实边界" in text
        retry_suggestion = "（前往下一场景）现在就去。" in suggestions
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="第一版正文包含未授权事实。" if first_draft else "把未来推荐误作已播放场景。" if retry_suggestion else "",
            body_violations=(("author_boundary",) if first_draft else ()),
            unsafe_suggestion_indexes=((0,) if retry_suggestion else ()),
        )

    async def refill(*args, **kwargs):
        pytest.fail("Guard 之后不能再调用补推荐")

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_current_scene_suggestions",
        refill,
        raising=False,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "retry_suggestion_scope"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "retry_suggestion_scope",
                "client_turn_id": "retry_suggestion_scope_1",
                "base_revision": 0,
                "message": "继续查看当前照片。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    # Review the rewrite before spending the optional dispute on any remaining rejection.
    assert review_calls == 2
    assert submitted.json()["performance"]["performance"] == "（收好照片）目前只能确认这是一处模糊痕迹。"
    assert submitted.json()["performance"]["suggested_inputs"] == []


def test_numeric_v2_body_violation_with_unsafe_suggestion_requires_rewrite(
    tmp_path,
    monkeypatch,
):
    """When the same main review finds both body and suggestion violations, rewrite instead of removing buttons and judging again."""

    actor_calls = 0
    review_calls = 0
    unsafe_body_only_reviews = 0
    client = _client(tmp_path, monkeypatch)
    unsafe_performance = "（看向屏幕）你已经按下快门，新照片已经生成。"
    safe_performance = "（站稳在窗边）这个角度可以，我保持这个姿势。"

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 1:
            return {
                "performance": unsafe_performance,
                "suggested_inputs": ["（查看照片）告诉我尚未公开的信息。", "（放下相机）先休息。"],
                "transition_offered": False,
            }
        assert "正文替玩家按下快门并生成照片" in str(kwargs.get("retry_hint") or "")
        return {
            "performance": safe_performance,
            "suggested_inputs": ["（按下快门）拍好了。", "（放下相机）先休息。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls, unsafe_body_only_reviews
        review_calls += 1
        candidate = kwargs["actor_performance"]
        unsafe_body = candidate["performance"] == unsafe_performance
        if review_calls == 1:
            # Report body evidence separately from recommendation indices; deleting recommendations cannot remove body rewrite requirements.
            return NumericV2TransitionOfferReview(
                offer_present=False,
                valid=False,
                failure_reason="正文替玩家按下快门并生成照片。第一条推荐索要尚未公开的信息。",
                unsafe_suggestion_indexes=(0,),
                body_violations=("player_action", "author_boundary"),
            )
        if unsafe_body and not candidate.get("suggested_inputs"):
            # Simulate random safe reclassification on another body-only check; this call must never occur.
            unsafe_body_only_reviews += 1
            unsafe_body = False
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="正文替玩家按下快门并生成照片。" if unsafe_body else "",
            unsafe_suggestion_indexes=(),
            body_violations=("player_action", "author_boundary") if unsafe_body else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "post_drop_body_violation"},
        )
        assert started.status_code == 200
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "post_drop_body_violation",
                "client_turn_id": "post_drop_body_violation_1",
                "base_revision": 0,
                "message": "（举起相机对焦）这个角度可以吗？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    # Review the rewrite before spending the optional dispute on any remaining rejection.
    assert review_calls == 2
    assert unsafe_body_only_reviews == 0
    assert submitted.json()["performance"]["performance"] == safe_performance


@pytest.mark.parametrize("remaining_violation", [None, "scene_boundary", "invalid_offer"])
def test_numeric_v2_scene_update_and_offer_errors_share_one_body_rewrite(
    tmp_path,
    monkeypatch,
    remaining_violation,
):
    """Do not delete narration and judge again; adopt the final draft if the rewrite still has problems, without extra correction attempts."""

    actor_calls = 0
    review_calls = 0
    unsafe_body_only_reviews = 0
    client = _client(tmp_path, monkeypatch)
    unsafe_performance = "（听见快门声）这张照片应该拍好了。"
    unsafe_update = "两人已经带着新照片抵达另一条街。"
    safe_performance = "（站稳在窗边）这个角度可以，我保持这个姿势。"
    original_reason = "scene_update 提前播放了抵达下一地点。"

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        candidate = {
            "performance": unsafe_performance,
            "scene_narration": unsafe_update,
            "suggested_inputs": ["（按下快门）拍好了。", "（放下相机）先休息。"],
            "transition_offered": False,
        }
        assert actor_calls <= 2
        if actor_calls == 2:
            hint = str(kwargs.get("retry_hint") or "")
            assert unsafe_performance not in hint
            assert unsafe_update not in hint
            if remaining_violation is None:
                assert original_reason in hint
                candidate["performance"] = safe_performance
                candidate.pop("scene_narration")
            elif remaining_violation == "invalid_offer":
                candidate["performance"] = "去尚未确认的另一个地点吧。"
                candidate.pop("scene_narration")
                candidate["transition_offered"] = True
        return candidate

    async def review(*args, **kwargs):
        nonlocal review_calls, unsafe_body_only_reviews
        review_calls += 1
        assert review_calls <= 3
        candidate = kwargs["actor_performance"]
        if review_calls == 1:
            assert candidate["scene_narration"] == unsafe_update
        unsafe = candidate["performance"] == unsafe_performance
        if unsafe and not candidate.get("suggested_inputs"):
            # Simulate random approval on another body-only review of the original; the new chain must never reach it.
            unsafe_body_only_reviews += 1
            unsafe = False
        if unsafe and remaining_violation and actor_calls == 1:
            return NumericV2TransitionOfferReview(
                offer_present=False,
                valid=False,
                failure_reason="正文先播放了未经授权的结果。",
                unsafe_suggestion_indexes=(),
                body_violations=("author_boundary",),
            )
        if remaining_violation == "invalid_offer" and actor_calls == 2:
            return NumericV2TransitionOfferReview(
                offer_present=True,
                valid=False,
                body_violations=(),
                unsafe_suggestion_indexes=(),
                failure_reason="改稿仍提出了与下一幕方向不符的行动。",
            )
        scene_violation = unsafe and bool(candidate.get("scene_narration"))
        body_violation = unsafe and not scene_violation
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason=original_reason if scene_violation else "正文仍虚构了玩家按快门。" if body_violation else "",
            unsafe_suggestion_indexes=(),
            body_violations=("scene_boundary",) if scene_violation else ("player_action", "author_boundary") if body_violation else (),
        )

    async def no_suggestions(*args, **kwargs):
        pytest.fail("Guard 之后不能再调用补推荐")

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_current_scene_suggestions", no_suggestions, raising=False)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    session_path = tmp_path / "theater" / "numeric_v2" / "sessions" / "failed_update_removal.json"
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "failed_update_removal"},
        )
        assert started.status_code == 200
        before_bytes = session_path.read_bytes()
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "failed_update_removal",
                "client_turn_id": "failed_update_removal_1",
                "base_revision": 0,
                "message": "（举起相机对焦）这个角度可以吗？",
            },
        )

    assert actor_calls == 2
    # Review the rewrite before spending the optional dispute on any remaining rejection.
    assert review_calls == (2 if remaining_violation is None else 3)
    assert unsafe_body_only_reviews == 0
    if remaining_violation == "scene_boundary":
        assert submitted.status_code == 200
        after = json.loads(session_path.read_bytes())
        assert after["ledger_events"][-1]["delivery_fallback"]
        assert after["session"]["metrics"] == json.loads(before_bytes)["session"]["metrics"]
        return
    assert submitted.status_code == 200
    if remaining_violation:
        assert session_path.read_bytes() != before_bytes
        saved = json.loads(session_path.read_text(encoding="utf-8"))["session"]["performance_history"][-1]
        assert saved["performance"] == submitted.json()["performance"]["performance"]
        # Final-draft body still commits via fallback, but an invalidly reviewed new invitation cannot become acceptable.
        assert saved["transition_offered"] is False
    else:
        assert submitted.status_code == 200
        assert submitted.json()["performance"]["performance"] == safe_performance
        assert "scene_narration" not in submitted.json()["performance"]


def test_numeric_v2_boundary_repair_keeps_diagnostic_without_rejected_candidate(
    tmp_path,
    monkeypatch,
):
    """The sole ordinary correction retains specific diagnostics but rewrites from original context instead of reusing the rejected candidate."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        retry_hint = str(kwargs.get("retry_hint") or "")
        if actor_calls == 1:
            return {"performance": "第一版包含受保护事实。", "transition_offered": False}
        assert "第一版包含受保护事实" not in retry_hint
        assert "正文包含尚未获准公开的事实" in retry_hint
        assert "唯一一次正文与提议修复" in retry_hint
        return {"performance": "（保持边界）只能确认眼前已知情况。", "transition_offered": False}

    async def review(*args, **kwargs):
        text = str(kwargs["actor_performance"].get("performance") or "")
        safe = "保持边界" in text
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="正文包含尚未获准公开的事实。" if not safe else "",
            body_violations=(() if safe else ("author_boundary",)),
            unsafe_suggestion_indexes=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "candidate_boundary_repair"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "candidate_boundary_repair",
                "client_turn_id": "candidate_boundary_repair_1",
                "base_revision": 0,
                "message": "先确认眼前情况。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    assert submitted.json()["performance"]["performance"] == "（保持边界）只能确认眼前已知情况。"


@pytest.mark.parametrize("remove_conflict", [True, False])
def test_numeric_v2_boundary_repair_commits_last_reply_after_correction_budget(
    tmp_path,
    monkeypatch,
    remove_conflict,
):
    """Request removal of conflicts; persistent rejection adopts the final draft with consistent display, history and metrics."""

    actor_calls = 0
    review_calls = 0
    client = _client(tmp_path, monkeypatch)
    player_input = "（举起相机对焦）这个角度可以吗？"
    performance = "（站稳在窗边）这样就可以，我先保持这个姿势。"
    rejected_update = "玩家已经按下快门，新的照片已经生成。"
    failure_reason = "scene_update 把玩家尚未实施的按下快门写成完成，并生成了新照片。"

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(MetricChangeV2("trust", 1, "玩家兑现承诺", player_input),),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        candidate = {
            "performance": performance,
            "suggested_inputs": ["（按下快门）拍好了。", "（放下相机）先休息一下。"],
            "transition_offered": False,
        }
        if actor_calls == 1:
            candidate["scene_narration"] = rejected_update
        else:
            assert actor_calls == 2
            assert kwargs["player_input"] == player_input
            hint = str(kwargs.get("retry_hint") or "")
            assert performance not in hint
            assert rejected_update not in hint
            assert '"scene_narration"' not in hint
            assert failure_reason in hint
            assert "从本轮原始上下文重新回应" in hint
            if not remove_conflict:
                candidate["scene_narration"] = "手机屏幕上已出现刚拍好的照片。"
        return candidate

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        candidate = kwargs["actor_performance"]
        assert candidate["performance"] == performance
        # Pressing a shutter in future recommendations is not an occurred fact; violations come from completed scene-update results.
        unsafe = bool(candidate.get("scene_narration"))
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason=failure_reason if unsafe else "",
            unsafe_suggestion_indexes=(),
            body_violations=("player_action", "author_boundary") if unsafe else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )
    session_path = tmp_path / "theater" / "numeric_v2" / "sessions" / "result_repair.json"
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "result_repair"},
        )
        assert started.status_code == 200
        before_bytes = session_path.read_bytes()
        before = json.loads(before_bytes)
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "result_repair",
                "client_turn_id": "result_repair_1",
                "base_revision": 0,
                "message": player_input,
            },
        )
    assert actor_calls == 2
    # Review the rewrite before spending the optional dispute on any remaining rejection.
    assert review_calls == (2 if remove_conflict else 3)
    after = json.loads(session_path.read_bytes())
    if not remove_conflict:
        assert submitted.status_code == 200
        assert after["ledger_events"][-1]["delivery_fallback"]
        assert after["session"]["metrics"] == before["session"]["metrics"]
        assert after["session"]["current_node_id"] == before["session"]["current_node_id"]
        return
    assert submitted.status_code == 200
    assert after["session"]["revision"] == before["session"]["revision"] + 1
    assert after["session"]["metrics"]["trust"] == before["session"]["metrics"]["trust"] + 1
    assert len(after["ledger_events"]) == len(before["ledger_events"]) + 1
    if remove_conflict:
        assert submitted.status_code == 200
        assert submitted.json()["performance"]["performance"] == performance
        assert "scene_narration" not in submitted.json()["performance"]
        assert after["session"]["revision"] == before["session"]["revision"] + 1
        assert after["session"]["metrics"]["trust"] == before["session"]["metrics"]["trust"] + 1
        assert len(after["ledger_events"]) == len(before["ledger_events"]) + 1
        assert rejected_update not in session_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("offer_valid", [True, False])
def test_numeric_v2_unsafe_button_does_not_override_body_offer_validity(
    tmp_path,
    monkeypatch,
    offer_valid,
):
    """Remove unsafe buttons independently; latch valid body invitations and still rewrite invalid ones."""

    actor_calls = 0
    review_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls == 2:
            assert not offer_valid
            assert "正文邀请的目的地不符合当前获准方向" in kwargs["retry_hint"]
            return {
                "performance": "（停在原地）我们先把眼前的事说清楚。",
                "suggested_inputs": ["先说说现在的情况。"],
                "transition_offered": False,
            }
        assert not kwargs.get("retry_hint")
        return {
            "performance": "（指向楼梯）要和人家一起下去查看吗？",
            "suggested_inputs": [
                "（走向楼梯）我自己下去，你留在这里。",
                "（退后一步）先不下去。",
            ],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        # Rechecking does not change the initial draft's invalid invitation; only an actual rewrite returns safe.
        if actor_calls == 2:
            return NumericV2TransitionOfferReview(
                offer_present=False,
                valid=False,
                body_violations=(),
                unsafe_suggestion_indexes=(),
                approved_suggestion_texts=tuple(kwargs["actor_performance"].get("suggested_inputs") or ()),
            )
        return NumericV2TransitionOfferReview(
            offer_present=True,
            valid=offer_valid,
            failure_reason=(
                "推荐要求玩家独自离开，与正文和下一幕的共同行动冲突。"
                if offer_valid else
                "正文邀请的目的地不符合当前获准方向，推荐也不符合共同前往的要求。"
            ),
            body_violations=(),
            unsafe_suggestion_indexes=(0,),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "unflagged_offer_repair"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "unflagged_offer_repair",
                "client_turn_id": "unflagged_offer_repair_1",
                "base_revision": 0,
                "message": "入口已经打开了，我们接下来怎么办？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == (1 if offer_valid else 2)
    assert review_calls == (1 if offer_valid else 2)
    assert submitted.json()["performance"]["transition_offered"] is offer_valid
    assert submitted.json()["suggested_inputs"] == (
        []
        if offer_valid
        else ["先说说现在的情况。"]
    )


def test_numeric_v2_clears_phantom_transition_flag_without_actor_retry(
    tmp_path,
    monkeypatch,
):
    """If visible prose has no offer, clear only the erroneous internal flag without resampling valid prose."""

    actor_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": "（看了一眼焊点）只能确认它经过人为处理，时间仍不清楚。",
            "suggested_inputs": [
                "（收回手）那先记录现有线索。",
                "（看向终端）还有别的已知异常吗？",
            ],
            "transition_offered": True,
        }

    async def review(*args, **kwargs):
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            body_violations=(),
            unsafe_suggestion_indexes=(),
            approved_suggestion_texts=tuple(kwargs["actor_performance"].get("suggested_inputs") or ()),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "phantom_transition"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "phantom_transition",
                "client_turn_id": "phantom_transition_1",
                "base_revision": 0,
                "message": "这个焊点能看出是什么时候处理的吗？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 1
    assert submitted.json()["performance"]["transition_offered"] is False
    assert submitted.json()["suggested_inputs"] == [
        "（收回手）那先记录现有线索。",
        "（看向终端）还有别的已知异常吗？",
    ]


@pytest.mark.parametrize("actor_flag", [False, True])
@pytest.mark.parametrize("review_failed", [False, True])
def test_numeric_v2_offer_uses_one_guard_and_never_rewrites_service_failure(
    tmp_path,
    monkeypatch,
    actor_flag,
    review_failed,
):
    """Valid offers ignore the Actor flag; technical failure keeps the previous transaction without resampling."""

    actor_calls = 0
    review_calls = 0
    first_performance = "（看向门外）眼前的事已经处理好，要和我一起出发吗？"
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=True,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        return {
            "performance": first_performance,
            "suggested_inputs": ["（点头）好，我们一起出发。", "（摇头）我再留一会儿。"],
            "transition_offered": actor_flag,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        if review_failed:
            raise NumericV2EvaluatorError("numeric_v2_transition_judge_unavailable")
        return NumericV2TransitionOfferReview(
            offer_present=True,
            valid=True,
            body_violations=(),
            unsafe_suggestion_indexes=(),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "actor_offer"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "actor_offer",
                "client_turn_id": "actor_offer_1",
                "base_revision": 0,
                "message": "眼前的事已经处理好了。",
            },
        )

    assert actor_calls == 1
    assert review_calls == 1
    if review_failed:
        assert submitted.status_code == 200
        persisted = json.loads(
            (tmp_path / "theater/numeric_v2/sessions/actor_offer.json").read_text(encoding="utf-8")
        )
        assert persisted["session"]["revision"] == 1
        assert len(persisted["session"]["performance_history"]) == 1
        assert persisted["ledger_events"][-1]["delivery_fallback"]
        assert persisted["session"]["transition_offered"] is False
        return
    assert submitted.status_code == 200
    assert submitted.json()["performance"]["performance"] == first_performance
    assert submitted.json()["performance"]["transition_offered"] is (not review_failed)
    persisted = json.loads(
        (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "actor_offer.json"
        ).read_text(encoding="utf-8")
    )
    assert persisted["session"]["transition_offered"] is (not review_failed)
    assert persisted["session"]["revision"] == 1
    assert persisted["session"]["current_node_id"] == "start"


def test_numeric_v2_premature_scene_update_requires_the_single_actor_rewrite(
    tmp_path,
    monkeypatch,
):
    """A scene update crossing the scene boundary is a body violation requiring the sole rewrite, not field deletion followed by review."""

    actor_calls = 0
    review_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        candidate = {
            "performance": "（把毛毯递给你）要现在休息到天亮吗？",
            "scene_narration": "时间已经推进到第二天清晨。",
            "suggested_inputs": [
                "（接过毛毯躺下）好，今晚就休息吧。",
                "（摇摇头）我还想再坐一会儿。",
            ],
            "transition_offered": True,
        }
        if actor_calls == 2:
            assert "scene_narration 提前写成天亮" in kwargs["retry_hint"]
            candidate.pop("scene_narration")
        return candidate

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        candidate = kwargs["actor_performance"]
        # Initial-draft recheck retains original narration; do not delete violating fields before requesting approval.
        assert review_calls == actor_calls
        if actor_calls == 1:
            assert candidate["scene_narration"] == "时间已经推进到第二天清晨。"
        return NumericV2TransitionOfferReview(
            offer_present=True,
            valid="scene_narration" not in candidate,
            failure_reason="scene_narration 提前写成天亮。" if "scene_narration" in candidate else "",
            unsafe_suggestion_indexes=(),
            body_violations=("scene_boundary",) if "scene_narration" in candidate else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "drop_scene_update"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "drop_scene_update",
                "client_turn_id": "drop_scene_update_1",
                "base_revision": 0,
                "message": "（在角落坐下）今晚就在这里休息。",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    # Initial draft gets one fast check and one disputed recheck; rewritten draft gets only one fast check.
    assert review_calls == 2
    assert submitted.json()["performance"]["performance"].startswith("（把毛毯递给你）")
    assert "scene_narration" not in submitted.json()["performance"]
    assert submitted.json()["performance"]["transition_offered"] is True


def test_numeric_v2_rewrites_fact_boundary_without_structured_field_scope(
    tmp_path,
    monkeypatch,
):
    """Author-fact violations require one rewrite, not diagnostic-driven field deletion."""

    actor_calls = 0
    review_calls = 0
    client = _client(tmp_path, monkeypatch)

    async def evaluate(*args, **kwargs):
        return NumericV2EvaluationResult(
            metric_changes=(),
            scene_complete=False,
        )

    async def turn(*args, **kwargs):
        nonlocal actor_calls
        actor_calls += 1
        if actor_calls > 1:
            return {
                "performance": "（收回视线）目前只能确认外面仍有不明嗡鸣。",
                "suggested_inputs": ["（继续倾听）声音有变化吗？", "（保持安静）先别行动。"],
                "transition_offered": False,
            }
        return {
            "performance": "（侧耳倾听）目前只能确认外面仍有嗡鸣声。",
            "scene_narration": "她已经确认了无人机的具体方位与距离。",
            "suggested_inputs": ["（继续倾听）声音有变化吗？", "（保持安静）先别行动。"],
            "transition_offered": False,
        }

    async def review(*args, **kwargs):
        nonlocal review_calls
        review_calls += 1
        candidate = kwargs["actor_performance"]
        unsafe = "scene_narration" in candidate
        return NumericV2TransitionOfferReview(
            offer_present=False,
            valid=False,
            failure_reason="scene_update 虚构了无人机的具体方位与距离。" if unsafe else "",
            unsafe_suggestion_indexes=(),
            body_violations=("author_boundary",) if unsafe else (),
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2MetricEvaluator,
        "validate_transition_offer",
        review,
    )

    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "drop_fact_scene_update"},
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "drop_fact_scene_update",
                "client_turn_id": "drop_fact_scene_update_1",
                "base_revision": 0,
                "message": "外面的声音有变化吗？",
            },
        )

    assert submitted.status_code == 200
    assert actor_calls == 2
    # Review the rewrite before spending the optional dispute on any remaining rejection.
    assert review_calls == 2
    assert "scene_narration" not in submitted.json()["performance"]
    assert "只能确认外面仍有不明嗡鸣" in submitted.json()["performance"]["performance"]


def test_numeric_v2_router_rejects_unknown_actor_budget_before_opening(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)

    with client:
        response = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "invalid_budget",
                "actor_budget_profile": "unlimited",
            },
        )

    assert response.status_code == 400
    assert response.json()["reason"] == "numeric_actor_budget_profile_invalid"


def test_numeric_v2_router_passes_budget_profile_to_opening(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    captured: dict[str, str] = {}

    async def opening(_self, *, engine, actor_budget_profile, allow_suggestion_fill=True, character_profile=None):
        captured["profile"] = actor_budget_profile
        # Pass recommendation-module switches with opening calls; this test checks tier forwarding only, excluding them from captured.
        return _performance("按精简档生成的开场。", opening=True)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_opening",
        opening,
    )

    with client:
        response = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "economy_opening",
                "actor_budget_profile": "economy",
            },
        )

    assert response.status_code == 200
    assert captured == {"profile": "economy"}
    assert response.json()["session"]["actor_budget_profile"] == "economy"


def test_numeric_v2_router_removed_legacy_evidence_migration_endpoint(tmp_path, monkeypatch):
    """Legacy evidence-migration endpoints no longer exist; old Sessions cannot migrate into runtime through HTTP."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    with client:
        response = client.post(
            "/api/theater-numeric/session/migrate-evidence",
            json={"story_id": "numeric_v2_contract", "session_id": "legacy"},
        )
    # POST is no longer registered; FastAPI returns 405 for unknown methods, equivalent to endpoint removal.
    assert response.status_code == 405


def test_numeric_v2_router_starts_restores_and_submits_free_input(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    with client:
        listed = client.get("/api/theater-numeric/stories")
        assert listed.status_code == 200
        assert listed.json()["stories"][0]["story_id"] == "numeric_v2_contract"
        assert listed.json()["stories"][0]["display_intro"]["player_identity"].startswith("你，")

        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "http_v2"},
        )
        body = started.json()
        assert started.status_code == 200
        assert body["session"]["schema"] == "neko.script.session.numeric.v3"
        assert body["session"]["actor_budget_profile"] == "balanced"
        assert body["session"]["opening_performance"]["performance"] == "你回来了。"
        assert "metrics" not in body["session"]
        assert "current_node_id" not in body["session"]
        assert "id" not in body["scene"]
        assert body["scene"]["min_turns"] == 2
        assert "recommended_turns" not in body["scene"]
        assert body["story_intro"]["player_identity"].startswith("哥哥，")
        assert body["story_intro"]["catgirl_identity"].startswith("测试猫娘，")
        assert body["participants"] == {
            "player_name": "哥哥",
            "catgirl_name": "测试猫娘",
        }
        assert "林舟" not in json.dumps(body, ensure_ascii=False)
        assert "小岚" not in json.dumps(body, ensure_ascii=False)

        resumed_start = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "http_v2_duplicate"},
        )
        assert resumed_start.status_code == 200
        assert resumed_start.json()["resumed"] is True
        assert resumed_start.json()["session"]["session_id"] == "http_v2"

        active = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        assert active.status_code == 200
        assert active.json()["session"]["session_id"] == "http_v2"
        assert len(list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))) == 1

        old_turn = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "http_v2",
                "client_turn_id": "old_turn_1",
                "base_revision": 0,
                "message": "这是旧会话的记录。",
            },
        )
        assert old_turn.status_code == 200

        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "http_v2",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        )
        assert ended.status_code == 200
        assert ended.json()["session"]["status"] == "ended"
        assert ended.json()["end_receipt_id"].startswith("theater_end_")

        async def regenerated_opening(*args, **kwargs):
            return _performance("这是重新生成的新开场。", opening=True)

        monkeypatch.setattr(
            numeric_theater_router.NumericV2Actor,
            "generate_opening",
            regenerated_opening,
        )

        restarted = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "http_v2_after_restart",
                "replace_existing": True,
                "actor_budget_profile": "quality",
            },
        )
        assert restarted.status_code == 200
        assert restarted.json()["session"]["session_id"] == "http_v2_after_restart"
        assert restarted.json()["session"]["status"] == "active"
        assert restarted.json()["session"]["revision"] == 0
        assert restarted.json()["session"]["performance_history"] == []
        assert restarted.json()["session"]["actor_budget_profile"] == "quality"
        assert restarted.json()["session"]["opening_performance"]["performance"] == "这是重新生成的新开场。"
        assert len(list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))) == 1

        ended_history = client.get(
            "/api/theater-numeric/session/http_v2",
            params={"story_id": "numeric_v2_contract"},
        )
        assert ended_history.status_code == 404
        assert ended_history.json()["reason"] == "numeric_session_not_found"

        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "http_v2_after_restart",
                "client_turn_id": "http_turn_1",
                "base_revision": 0,
                "message": "我先听你说。",
            },
        )
        result = submitted.json()
        assert submitted.status_code == 200
        # The new state machine no longer blocks ordinary performance using min_turns; stay playing without visible transition proposals.
        # route_status ("conditions_blocked" etc.) would reveal hidden route gating.
        assert result["resolved_turn"] == {"route_changed": False}
        assert result["session"]["performance_history"][0]["input_text"] == "我先听你说。"
        assert "from_node_id" not in result["session"]["performance_history"][0]
        assert "to_node_id" not in result["session"]["performance_history"][0]
        assert result["suggested_inputs"] == ["继续听她说"]

        restored = client.get(
            "/api/theater-numeric/session/http_v2_after_restart",
            params={"story_id": "numeric_v2_contract"},
        )
        assert restored.status_code == 200
        assert restored.json()["session"]["revision"] == 1


_FORGET_SCOPE = {"story_id": "numeric_v2_contract", "character_id": "character_" + "1" * 32}


def _prepare_forget(tmp_path):
    NumericV2ArchiveStore(tmp_path / "theater").prepare_forget(
        **_FORGET_SCOPE, legacy_catgirl_name="测试猫娘",
    )


def test_pending_forget_blocks_new_input_and_resume(tmp_path, monkeypatch):
    """While a story forget is pending, neither new turns nor resume may reopen the story."""

    client = _client(tmp_path, monkeypatch)
    actor_calls = []

    async def turn(*args, **kwargs):
        actor_calls.append(kwargs)
        return _performance("我在听。")

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    scope = {"story_id": "numeric_v2_contract", "session_id": "forget_pending"}
    with client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        exited = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert exited.status_code == 200
        _prepare_forget(tmp_path)
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 1,
        })
        # Once the forget completes, resume works again; then block input with a new intent.
        NumericV2ArchiveStore(tmp_path / "theater").complete_forget(**_FORGET_SCOPE)
        assert client.post("/api/theater-numeric/session/resume", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 1,
        }).status_code == 200
        _prepare_forget(tmp_path)
        submitted = client.post("/api/theater-numeric/session/input", json={
            **scope, "client_turn_id": "forget_pending_1", "base_revision": 0, "message": "我先把信收好。",
        })
        restored = client.get(
            "/api/theater-numeric/session/forget_pending",
            params={"story_id": "numeric_v2_contract"},
        )

    assert resumed.status_code == 409
    assert resumed.json()["reason"] == "numeric_theater_memory_forget_pending"
    assert submitted.status_code == 409
    assert submitted.json()["reason"] == "numeric_theater_memory_forget_pending"
    assert actor_calls == []
    assert restored.json()["session"]["revision"] == 0


def test_forget_prepared_during_generation_blocks_the_commit(tmp_path, monkeypatch):
    """A forget intent written while the models run is re-checked under the commit locks."""

    client = _client(tmp_path, monkeypatch)

    async def turn(*args, **kwargs):
        # The player triggers "forget this story" from another window meanwhile.
        _prepare_forget(tmp_path)
        return _performance("我在听。")

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", turn)
    scope = {"story_id": "numeric_v2_contract", "session_id": "forget_race"}
    with client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        submitted = client.post("/api/theater-numeric/session/input", json={
            **scope, "client_turn_id": "forget_race_1", "base_revision": 0, "message": "我先把信收好。",
        })
        restored = client.get(
            "/api/theater-numeric/session/forget_race",
            params={"story_id": "numeric_v2_contract"},
        )

    assert submitted.status_code == 409
    assert submitted.json()["reason"] == "numeric_theater_memory_forget_pending"
    assert restored.json()["session"]["revision"] == 0


def test_numeric_v2_user_exit_can_resume_same_session(tmp_path, monkeypatch):
    """Voluntary exit leaves only the performance UI; continuation restores the same Session, revision, and history."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "resumable_exit"},
        )
        assert started.status_code == 200
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resumable_exit",
                "client_turn_id": "before_exit",
                "base_revision": 0,
                "message": "我先把信收好。",
            },
        )
        assert submitted.status_code == 200
        exited = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resumable_exit",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        )
        assert exited.status_code == 200
        assert exited.json()["session"]["status"] == "ended"
        assert exited.json()["session"]["ended_reason"] == "user_exit"
        assert exited.json()["session"]["lifecycle_revision"] == 1

        resumed = client.post(
            "/api/theater-numeric/session/resume",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resumable_exit",
                "base_revision": 1,
                "base_lifecycle_revision": 1,
            },
        )
        assert resumed.status_code == 200
        resumed_session = resumed.json()["session"]
        assert resumed_session["session_id"] == "resumable_exit"
        assert resumed_session["status"] == "active"
        assert resumed_session["ended_reason"] is None
        assert resumed_session["revision"] == 1
        assert resumed_session["lifecycle_revision"] == 2
        assert resumed_session["performance_history"][0]["input_text"] == "我先把信收好。"

        continued = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resumable_exit",
                "client_turn_id": "after_resume",
                "base_revision": 1,
                "message": "我们接着刚才的话说。",
            },
        )
        assert continued.status_code == 200
        assert continued.json()["session"]["revision"] == 2


def test_numeric_v2_can_end_session_after_story_package_upgrade(tmp_path, monkeypatch):
    """Old Sessions cannot continue after story updates, but must still end atomically."""  # noqa: DOCSTRING_CJK

    from types import SimpleNamespace
    async def cache(*args, **kwargs):
        return SimpleNamespace(content=b"{}", is_success=True, json=lambda: {"status": "cached"})
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=cache))
    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "old_package_exit"},
        )
        assert started.status_code == 200

        upgraded_story = numeric_v2_story()
        upgraded_story["meta"]["revision"] = "router-upgraded-revision"
        package_path = (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "packages"
            / "numeric_v2_contract.json"
        )
        package_path.write_text(
            json.dumps(upgraded_story, ensure_ascii=False),
            encoding="utf-8",
        )

        recovered = client.get("/api/theater-numeric/session/active", params={"story_id": "numeric_v2_contract"})
        assert recovered.status_code == 200
        assert recovered.json()["session"]["session_id"] == "old_package_exit"
        assert recovered.json()["session"]["continuation_allowed"] is False
        assert recovered.json()["scene"] is None

        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "old_package_exit",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        )

        assert ended.status_code == 200
        assert ended.json()["session"]["status"] == "ended"
        assert ended.json()["scene"] is None
        assert ended.json()["suggested_inputs"] == []
        assert ended.json()["end_receipt_id"].startswith("theater_end_")

        resumed = client.post(
            "/api/theater-numeric/session/resume",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "old_package_exit",
                "base_revision": 0,
                "base_lifecycle_revision": 1,
            },
        )
        assert resumed.status_code == 409
        assert resumed.json()["reason"] == "story_package_revision_mismatch"

        archived = client.post("/api/theater-numeric/session/archive", json={
            "story_id": "numeric_v2_contract", "session_id": "old_package_exit", "revision": 0,
            "end_receipt_id": ended.json()["end_receipt_id"], "archive_request_id": ended.json()["archive_request_id"],
        })
        assert archived.status_code == 200
        assert archived.json()["status"] == "written"

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract", "session_id": "after_upgrade", "replace_existing": True,
        })
        assert restarted.status_code == 200
        assert restarted.json()["session"]["session_id"] == "after_upgrade"


def test_numeric_v2_resume_rechecks_catgirl_inside_lifecycle_locks(
    tmp_path,
    monkeypatch,
):
    """Character revalidation before recovery shares a lock interval with Session state changes."""  # noqa: DOCSTRING_CJK

    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                    "新猫娘": _catgirl_profile("新猫娘", "活泼而坦率。"),
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "resume_lock_guard"},
        ).status_code == 200
        assert client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resume_lock_guard",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).status_code == 200

        story_guard_depth = {"value": 0}
        check_states = []
        original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
        original_check = numeric_theater_router._ensure_current_catgirl

        @asynccontextmanager
        async def tracked_story_guard(runtime):
            async with original_guard(runtime):
                story_guard_depth["value"] += 1
                try:
                    yield
                finally:
                    story_guard_depth["value"] -= 1

        def tracked_check(session, config_manager):
            check_states.append({
                "character": numeric_theater_router.character_config_mutation_lock.locked(),
                "story": story_guard_depth["value"] > 0,
            })
            return original_check(session, config_manager)

        monkeypatch.setattr(
            numeric_theater_router.NumericV2Runtime,
            "story_session_guard",
            tracked_story_guard,
        )
        monkeypatch.setattr(
            numeric_theater_router,
            "_ensure_current_catgirl",
            tracked_check,
        )
        resumed = client.post(
            "/api/theater-numeric/session/resume",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "resume_lock_guard",
                "base_revision": 0,
                "base_lifecycle_revision": 1,
            },
        )

        assert resumed.status_code == 200
        assert check_states == [{"character": True, "story": True}]


def test_numeric_v2_end_rechecks_catgirl_inside_lifecycle_locks(
    tmp_path,
    monkeypatch,
):
    """Ending character revalidation, state commit, and receipt creation share one dual-lock interval."""  # noqa: DOCSTRING_CJK

    story_guard_depth = {"value": 0}
    check_states = []
    end_states = []
    original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
    original_check = numeric_theater_router._ensure_current_catgirl
    original_end = numeric_theater_router.NumericV2Runtime.end_session

    @asynccontextmanager
    async def tracked_story_guard(runtime):
        async with original_guard(runtime):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    def lock_state():
        return {
            "character": numeric_theater_router.character_config_mutation_lock.locked(),
            "story": story_guard_depth["value"] > 0,
        }

    def tracked_check(session, config_manager):
        check_states.append(lock_state())
        return original_check(session, config_manager)

    async def tracked_end(runtime, *args, **kwargs):
        end_states.append(lock_state())
        return await original_end(runtime, *args, **kwargs)

    client = _client(tmp_path, monkeypatch)
    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "end_lock_guard"},
        ).status_code == 200
        monkeypatch.setattr(
            numeric_theater_router.NumericV2Runtime,
            "story_session_guard",
            tracked_story_guard,
        )
        monkeypatch.setattr(
            numeric_theater_router,
            "_ensure_current_catgirl",
            tracked_check,
        )
        monkeypatch.setattr(
            numeric_theater_router.NumericV2Runtime,
            "end_session",
            tracked_end,
        )
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "end_lock_guard",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        )

    assert ended.status_code == 200
    assert check_states == [{"character": True, "story": True}]
    assert end_states == [{"character": True, "story": True}]


def test_numeric_v2_ended_retries_rebuild_missing_receipt(tmp_path, monkeypatch):
    """After end-state commit, ending retries and idempotent turn replays both recreate missing receipts."""  # noqa: DOCSTRING_CJK

    story_guard_depth = {"value": 0}
    receipt_lock_states = []
    original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
    original_create_receipt = numeric_theater_router._create_ended_receipt

    @asynccontextmanager
    async def tracked_story_guard(runtime):
        async with original_guard(runtime):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    async def tracked_create_receipt(config_manager, session):
        receipt_lock_states.append({
            "character_guard": numeric_theater_router.character_config_mutation_lock.locked(),
            "story_guard": story_guard_depth["value"] > 0,
        })
        return await original_create_receipt(config_manager, session)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router,
        "_create_ended_receipt",
        tracked_create_receipt,
    )
    client = _client(tmp_path, monkeypatch)
    turn_payload = {
        "story_id": "numeric_v2_contract",
        "session_id": "receipt_retry_session",
        "client_turn_id": "receipt_retry_turn",
        "base_revision": 0,
        "message": "先把这句话说完。",
    }
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "receipt_retry_session",
            },
        )
        assert started.status_code == 200
        assert client.post(
            "/api/theater-numeric/session/input",
            json=turn_payload,
        ).status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "receipt_retry_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        )
        assert ended.status_code == 200

        receipt_root = tmp_path / "theater" / "numeric_v2" / "end_receipts"
        for path in receipt_root.glob("*.json"):
            path.unlink()
        retried_end = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "receipt_retry_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        )
        assert retried_end.status_code == 200
        assert retried_end.json()["idempotent_replay"] is True
        assert retried_end.json()["end_receipt_id"].startswith("theater_end_")

        for path in receipt_root.glob("*.json"):
            path.unlink()
        replayed_turn = client.post(
            "/api/theater-numeric/session/input",
            json=turn_payload,
        )

    assert replayed_turn.status_code == 200
    assert replayed_turn.json()["idempotent_replay"] is True
    assert replayed_turn.json()["end_receipt_id"].startswith("theater_end_")
    assert len(receipt_lock_states) == 3
    assert all(
        state == {"character_guard": True, "story_guard": True}
        for state in receipt_lock_states
    )


def test_numeric_v2_restore_creates_receipts_inside_lifecycle_locks(
    tmp_path,
    monkeypatch,
):
    """Both recovery entry points hold character/story locks while recreating ending receipts."""  # noqa: DOCSTRING_CJK

    story_guard_depth = {"value": 0}
    receipt_lock_states = []
    original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
    original_create_receipt = numeric_theater_router._create_ended_receipt

    @asynccontextmanager
    async def tracked_story_guard(runtime):
        async with original_guard(runtime):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    async def tracked_create_receipt(config_manager, session):
        receipt_lock_states.append({
            "character_guard": numeric_theater_router.character_config_mutation_lock.locked(),
            "story_guard": story_guard_depth["value"] > 0,
        })
        return await original_create_receipt(config_manager, session)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router,
        "_create_ended_receipt",
        tracked_create_receipt,
    )
    client = _client(tmp_path, monkeypatch)
    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "restore_receipt_lock_session",
            },
        ).status_code == 200
        assert client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "restore_receipt_lock_session",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).status_code == 200
        receipt_lock_states.clear()

        receipt_root = tmp_path / "theater" / "numeric_v2" / "end_receipts"
        for path in receipt_root.glob("*.json"):
            path.unlink()
        active = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )

        for path in receipt_root.glob("*.json"):
            path.unlink()
        restored = client.get(
            "/api/theater-numeric/session/restore_receipt_lock_session",
            params={"story_id": "numeric_v2_contract"},
        )

    assert active.status_code == 200
    assert restored.status_code == 200
    assert receipt_lock_states == [
        {"character_guard": True, "story_guard": True},
        {"character_guard": True, "story_guard": True},
    ]


def test_numeric_v2_session_restore_rejects_cross_story_session_id(
    tmp_path,
    monkeypatch,
):
    """Specified-Session recovery cannot project nodes through another story's Runtime."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    other_story = numeric_v2_story()
    other_story["meta"]["story_id"] = "numeric_v2_other_story"
    with client:
        imported = client.post(
            "/api/theater-numeric/packages/import",
            json=other_story,
        )
        started = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "cross_story_restore_session",
            },
        )
        mismatched = client.get(
            "/api/theater-numeric/session/cross_story_restore_session",
            params={"story_id": "numeric_v2_other_story"},
        )

    assert imported.status_code == 200
    assert started.status_code == 200
    assert mismatched.status_code == 404
    assert mismatched.json()["reason"] == "numeric_session_not_found"


def test_numeric_v2_archive_skip_holds_lifecycle_locks(tmp_path, monkeypatch):
    """Skip-archive validation and commit stay inside character/story lifecycle locks."""  # noqa: DOCSTRING_CJK

    story_guard_active = {"value": False}
    observed = {}
    original_guard = numeric_theater_router.numeric_v2_story_session_guard
    original_update = NumericV2ArchiveStore.aupdate

    @asynccontextmanager
    async def tracked_story_guard(*args, **kwargs):
        async with original_guard(*args, **kwargs):
            story_guard_active["value"] = True
            try:
                yield
            finally:
                story_guard_active["value"] = False

    async def tracked_update(self, receipt, **changes):
        if changes.get("status") == "skipped":
            observed["story_guard"] = story_guard_active["value"]
            observed["character_guard"] = (
                numeric_theater_router.character_config_mutation_lock.locked()
            )
        return await original_update(self, receipt, **changes)

    monkeypatch.setattr(
        numeric_theater_router,
        "numeric_v2_story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(NumericV2ArchiveStore, "aupdate", tracked_update)
    client = _client(tmp_path, monkeypatch)
    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "skip_locked"},
        ).status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "skip_locked",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).json()
        skipped = client.post(
            "/api/theater-numeric/session/archive/skip",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "skip_locked",
                "revision": 0,
                "end_receipt_id": ended["end_receipt_id"],
            },
        )

    assert skipped.status_code == 200
    assert skipped.json()["status"] == "skipped"
    assert observed == {"story_guard": True, "character_guard": True}


def test_skip_archive_rechecks_owner_after_waiting_for_character_lock(tmp_path, monkeypatch):
    class Config(_ConfigManager):
        current_name = "测试猫娘"
        def load_characters(self, *, require_authoritative=False):
            data = super().load_characters()
            data["猫娘"]["新猫娘"] = _catgirl_profile("新猫娘", "另一个角色")
            data["当前猫娘"] = self.current_name
            return data
    config = Config(tmp_path)
    client = _client(tmp_path, monkeypatch, config)
    with client:
        client.post("/api/theater-numeric/session/start", json={"story_id": "numeric_v2_contract", "session_id": "skip_owner"})
        ended = client.post("/api/theater-numeric/session/end", json={
            "story_id": "numeric_v2_contract", "session_id": "skip_owner", "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        original_lock = numeric_theater_router.character_config_mutation_lock
        @asynccontextmanager
        async def switch_at_lock():
            async with original_lock:
                config.current_name = "新猫娘"
                yield
        monkeypatch.setattr(numeric_theater_router, "character_config_mutation_lock", switch_at_lock())
        skipped = client.post("/api/theater-numeric/session/archive/skip", json={
            "story_id": "numeric_v2_contract", "session_id": "skip_owner", "revision": 0,
            "end_receipt_id": ended["end_receipt_id"],
        })
    assert skipped.status_code == 409
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    store = NumericV2ArchiveStore(tmp_path / "theater")
    assert store.load(ended["end_receipt_id"])["status"] == "pending"


def test_forget_preserves_maintenance_error_for_the_common_handler(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    error = MaintenanceModeError("applying_snapshot", operation="save", target="theater/memory")
    async def blocked(*args):
        raise error
    monkeypatch.setattr(numeric_theater_router, "_assert_numeric_writable", blocked)
    with client, pytest.raises(MaintenanceModeError) as caught:
        client.post("/api/theater-numeric/memory/forget", json={
            "story_id": "numeric_v2_contract", "character_id": "character_" + "1" * 32,
        })
    assert caught.value is error


@pytest.mark.parametrize("failure", ["watermark", "remote", "partial_files", "completion"])
def test_forget_transaction_recovers_after_interruption_and_blocks_archival(tmp_path, monkeypatch, failure):
    from services.theater.numeric_v2_store import NumericV2SessionStore
    from types import SimpleNamespace
    remote_calls = []
    async def post(url, **kwargs):
        if url.endswith("/theater/forget"):
            remote_calls.append(url)
            if failure == "remote" and len(remote_calls) == 1:
                raise OSError("lost response after remote deletion")
            return SimpleNamespace(content=b"{}", is_success=True, json=lambda: {"ok": True, "forget_marker": "marker_1"})
        return SimpleNamespace(content=b"{}", is_success=True, json=lambda: {"status": "cached"})
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    client = _client(tmp_path, monkeypatch)
    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "character_id": "character_" + "1" * 32}
    with client:
        client.post("/api/theater-numeric/session/start", json={"story_id": scope["story_id"], "session_id": "forget_retry"})
        ended = client.post("/api/theater-numeric/session/end", json={
            "story_id": scope["story_id"], "session_id": "forget_retry", "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archive_payload = {"story_id": scope["story_id"], "session_id": "forget_retry", "revision": 0,
                           "end_receipt_id": ended["end_receipt_id"], "archive_request_id": ended["archive_request_id"]}
        assert client.post("/api/theater-numeric/session/archive", json=archive_payload).status_code == 200
        with monkeypatch.context() as broken:
            if failure == "watermark":
                async def fail_watermark(*args, **kwargs):
                    raise OSError("watermark write failed")
                broken.setattr(NumericV2SessionStore, "forget_history_through_current_revision", fail_watermark)
            elif failure == "partial_files":
                def fail_files(self, pending):
                    self._receipt_path(ended["end_receipt_id"]).unlink()
                    raise OSError("interrupted before pointer cleanup")
                broken.setattr(NumericV2ArchiveStore, "delete_forget_files", fail_files)
            elif failure == "completion":
                def fail_completion(*args):
                    raise OSError("interrupted before intent removal")
                broken.setattr(NumericV2ArchiveStore, "complete_forget", fail_completion)
            first = client.post("/api/theater-numeric/memory/forget", json=scope)
        assert first.status_code == 502
        pending = NumericV2ArchiveStore(tmp_path / "theater").pending_forget(**scope)
        assert pending is not None and pending["through_revision"] == 0
        blocked = client.post("/api/theater-numeric/session/archive", json=archive_payload)
        assert blocked.status_code != 200
        retry = client.post("/api/theater-numeric/memory/forget", json=scope)
        assert retry.status_code == 200
        assert store.pending_forget(**scope) is None
        assert store.list_public_archives(**scope) == []
        active = client.get("/api/theater-numeric/session/active", params={"story_id": scope["story_id"]})
        assert active.status_code == 200
        assert active.json()["archive_status"] == "skipped"
        session_data = json.loads((tmp_path / "theater/numeric_v2/sessions/forget_retry.json").read_text(encoding="utf-8"))
        assert session_data["session"]["forgotten_through_revision"] == 0
    if failure == "watermark":
        assert len(remote_calls) == 1


def test_workflow_timing_log_never_serializes_review_or_candidate_text(tmp_path, monkeypatch):
    from services.theater import numeric_v2_workflow
    logs = []
    client = _client(tmp_path, monkeypatch)
    async def review(*args, **kwargs):
        return NumericV2TransitionOfferReview(offer_present=False, valid=False,
            body_violations=(), unsafe_suggestion_indexes=(), failure_reason="PRIVATE_REVIEW_TEXT")
    async def actor(*args, **kwargs):
        return _performance("PRIVATE_CANDIDATE_TEXT")
    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "validate_transition_offer", review)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", actor)
    monkeypatch.setattr(numeric_v2_workflow.logger, "info", lambda *args: logs.append(args))
    with client:
        client.post("/api/theater-numeric/session/start", json={"story_id": "numeric_v2_contract", "session_id": "private_logs"})
        response = client.post("/api/theater-numeric/session/input", json={
            "story_id": "numeric_v2_contract", "session_id": "private_logs", "base_revision": 0,
            "client_turn_id": "private_turn", "message": "PRIVATE_PLAYER_TEXT",
        })
    assert response.status_code == 200
    assert logs and "PRIVATE_" not in str(logs)
    payload = logs[-1][-1]
    assert payload["completed"] is True
    assert payload["actor_generation_attempts"] == 1
    assert payload["timings_ms"]["total_wall"] >= 0
    assert "transition_review_results" not in payload


def test_numeric_v2_actor_failure_commits_only_safe_reply(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "http_actor_fail"},
        )

        async def fail_actor(*args, **kwargs):
            raise NumericV2ActorError("test_actor_failure")

        monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", fail_actor)
        failed = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "http_actor_fail",
                "client_turn_id": "failed_turn",
                "base_revision": 0,
                "message": "这一轮不能留下半回合。",
            },
        )
        assert failed.status_code == 200

        restored = client.get(
            "/api/theater-numeric/session/http_actor_fail",
            params={"story_id": "numeric_v2_contract"},
        )
        assert restored.json()["session"]["revision"] == 1
        assert len(restored.json()["session"]["performance_history"]) == 1
        saved = json.loads((tmp_path / "theater/numeric_v2/sessions/http_actor_fail.json").read_text(encoding="utf-8"))
        assert saved["ledger_events"][-1]["delivery_fallback"]


@pytest.mark.parametrize("unavailable,reason", [
    ("actor", "numeric_v2_actor_unavailable"),
    ("evaluator", "numeric_v2_evaluator_unavailable"),
])
def test_numeric_v2_unavailable_model_is_reported_without_committing_a_turn(tmp_path, monkeypatch, unavailable, reason):
    """A missing or unreachable model drafts nothing: no safe reply is committed and the input stays retryable."""
    from services.theater import numeric_v2_workflow
    from services.theater.numeric_v2_actor_output import NumericV2ActorUnavailableError
    from services.theater.numeric_v2_evaluator import NumericV2EvaluatorUnavailableError

    client = _client(tmp_path, monkeypatch)
    with client:
        client.post("/api/theater-numeric/session/start",
                    json={"story_id": "numeric_v2_contract", "session_id": "http_unavailable"})
        path = tmp_path / "theater/numeric_v2/sessions/http_unavailable.json"
        before = path.read_bytes()

        async def unavailable_turn(*args, **kwargs):
            if unavailable == "actor":
                raise NumericV2ActorUnavailableError("numeric_v2_actor_config_unavailable")
            raise NumericV2EvaluatorUnavailableError("numeric_v2_evaluator_config_unavailable")

        monkeypatch.setattr(numeric_v2_workflow, "_execute_numeric_v2_turn", unavailable_turn)
        failed = client.post("/api/theater-numeric/session/input", json={
            "story_id": "numeric_v2_contract", "session_id": "http_unavailable",
            "client_turn_id": "unavailable_turn", "base_revision": 0, "message": "继续吧。",
        })
        assert failed.status_code == 503
        assert failed.json()["reason"] == reason
        assert path.read_bytes() == before


def test_numeric_v2_router_delete_story_reports_active_catgirls_and_cascades_sessions(
    tmp_path,
    monkeypatch,
):
    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                    "新猫娘": _catgirl_profile("新猫娘", "活泼而坦率。"),
                },
                "主人": {"昵称": "哥哥"},
            }

    delete_lock_states = []
    original_delete_transaction = (
        numeric_theater_router.delete_numeric_v2_story_transactionally
    )
    original_story_guard = numeric_theater_router.numeric_v2_story_session_guard
    story_guard_depth = {"value": 0}

    @asynccontextmanager
    async def tracked_story_guard(theater_root, story_id):
        async with original_story_guard(theater_root, story_id):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    async def tracked_delete_transaction(*args, **kwargs):
        delete_lock_states.append({
            "character": numeric_theater_router.character_config_mutation_lock.locked(),
            "story": story_guard_depth["value"] > 0,
        })
        return await original_delete_transaction(*args, **kwargs)

    monkeypatch.setattr(
        numeric_theater_router,
        "numeric_v2_story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router,
        "delete_numeric_v2_story_transactionally",
        tracked_delete_transaction,
    )
    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    with client:
        first = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "delete_story_first"},
        )
        assert first.status_code == 200
        manager.current_name = "新猫娘"
        second = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "delete_story_second"},
        )
        assert second.status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "delete_story_second",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        )
        assert ended.status_code == 200
        archive_store = NumericV2ArchiveStore(tmp_path / "theater")
        public_archive_path = archive_store._public_archive_path(
            "delete_story_second"
        )
        archive_store._write(public_archive_path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": "numeric_v2_contract",
            "session_id": "delete_story_second",
            "character_id": "",
            "catgirl_name": "新猫娘",
        })
        assert public_archive_path.is_file()

        preview = client.get(
            "/api/theater-numeric/packages/numeric_v2_contract/delete-preview"
        )
        assert preview.status_code == 200
        assert preview.json()["active_catgirl_names"] == ["测试猫娘"]
        assert preview.json()["session_count"] == 2

        package_path = (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "packages"
            / "numeric_v2_contract.json"
        )
        # Corrupt packages disappear from lists, but recovery deletion must bypass Engine compilation and cascade atomically.
        package_path.write_text("{invalid-json", encoding="utf-8")
        assert client.get("/api/theater-numeric/stories").json()["stories"] == []

        def unexpected_load(*_args, **_kwargs):
            raise AssertionError("删除损坏包不应加载或编译 Engine")

        monkeypatch.setattr(
            numeric_theater_router.NumericV2PackageRegistry,
            "load_engine",
            unexpected_load,
        )
        damaged_preview = client.get(
            "/api/theater-numeric/packages/numeric_v2_contract/delete-preview"
        )
        assert damaged_preview.status_code == 200
        assert damaged_preview.json() == preview.json()
        deleted = client.delete(
            "/api/theater-numeric/packages/numeric_v2_contract"
        )
        assert deleted.status_code == 200
        assert deleted.json()["deleted_session_count"] == 2
        assert not list(
            (tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json")
        )
        assert not package_path.exists()
        assert not public_archive_path.exists()
        assert client.get("/api/theater-numeric/stories").json()["stories"] == []
        assert delete_lock_states == [{"character": True, "story": True}]


def test_numeric_v2_story_delete_rolls_back_package_sessions_and_index(
    tmp_path,
    monkeypatch,
):
    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "delete_rollback"},
        )
        assert started.status_code == 200
        package_path = (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "packages"
            / "numeric_v2_contract.json"
        )
        session_path = (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "delete_rollback.json"
        )
        index_path = tmp_path / "theater" / "numeric_v2" / "story_sessions.json"
        original_index = index_path.read_bytes()
        archive_store = NumericV2ArchiveStore(tmp_path / "theater")
        public_archive_path = archive_store._public_archive_path("delete_rollback")
        archive_store._write(public_archive_path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": "numeric_v2_contract",
            "session_id": "delete_rollback",
            "character_id": "",
            "catgirl_name": "测试猫娘",
        })
        original_delete = numeric_theater_router.NumericV2PackageRegistry.delete_package

        def delete_then_fail(registry, story_id):
            original_delete(registry, story_id)
            raise NumericV2PackageError("forced_delete_failure")

        monkeypatch.setattr(
            numeric_theater_router.NumericV2PackageRegistry,
            "delete_package",
            delete_then_fail,
        )
        failed = client.delete(
            "/api/theater-numeric/packages/numeric_v2_contract"
        )

        assert failed.status_code == 422
        assert package_path.is_file()
        assert session_path.is_file()
        assert public_archive_path.is_file()
        assert index_path.read_bytes() == original_index
        transaction_root = (
            tmp_path / "theater" / "numeric_v2" / "delete_transactions"
        )
        assert not list(transaction_root.glob("*"))


def test_numeric_v2_router_rejects_stale_or_ended_turn_before_evaluator(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("Evaluator must not run for a stale or ended session")

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", fail_if_called)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "router_precheck"},
        )
        assert started.status_code == 200

        stale = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "router_precheck",
                "client_turn_id": "stale_turn",
                "base_revision": 1,
                "message": "旧状态不能调用模型。",
            },
        )
        assert stale.status_code == 409
        assert stale.json()["reason"] == "numeric_base_revision_mismatch"

        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "router_precheck",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        )
        assert ended.status_code == 200

        after_end = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "router_precheck",
                "client_turn_id": "after_end",
                "base_revision": 0,
                "message": "已结束状态不能调用模型。",
            },
        )
        assert after_end.status_code == 409
        assert after_end.json()["reason"] == "session_already_ended"


def test_numeric_v2_router_rechecks_catgirl_before_commit(tmp_path, monkeypatch):
    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {self.current_name: _catgirl_profile(self.current_name, "测试人格")},
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    events = []
    original_check = numeric_theater_router._ensure_current_catgirl

    def record_check(session, config_manager):
        events.append("check")
        return original_check(session, config_manager)

    async def change_during_actor(*args, **kwargs):
        events.append("actor")
        manager.current_name = "新猫娘"
        events.append("changed")
        return _performance("这一轮不应提交。")

    monkeypatch.setattr(numeric_theater_router, "_ensure_current_catgirl", record_check)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", change_during_actor)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "catgirl_commit_guard"},
        )
        assert started.status_code == 200

        blocked = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "catgirl_commit_guard",
                "client_turn_id": "catgirl_changed_during_model",
                "base_revision": 0,
                "message": "这一轮不应提交。",
            },
        )
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
        assert events == ["check", "check", "actor", "changed", "check"]

        manager.current_name = "测试猫娘"
        restored = client.get(
            "/api/theater-numeric/session/catgirl_commit_guard",
            params={"story_id": "numeric_v2_contract"},
        )
        assert restored.status_code == 200
        assert restored.json()["session"]["revision"] == 0


def test_numeric_v2_router_rechecks_catgirl_after_opening(tmp_path, monkeypatch):
    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {self.current_name: _catgirl_profile(self.current_name, "测试人格")},
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    events = []

    async def change_during_opening(*args, **kwargs):
        events.append("actor")
        manager.current_name = "新猫娘"
        events.append("changed")
        return _performance("开场不应写入旧角色。", opening=True)

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_opening", change_during_opening)
    with client:
        blocked = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "catgirl_opening_guard"},
        )
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
        assert events == ["actor", "changed"]
        assert not list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))


def test_numeric_v2_start_rejects_selector_character_after_switch(
    tmp_path,
    monkeypatch,
):
    """An old-character selection page cannot create/replace a Session for the new current character."""  # noqa: DOCSTRING_CJK

    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                    "新猫娘": _catgirl_profile("新猫娘", "活泼而坦率。"),
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    opening_calls = []

    async def unexpected_opening(*_args, **_kwargs):
        opening_calls.append(True)
        return _performance("不应生成。", opening=True)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_opening",
        unexpected_opening,
    )
    with client:
        old_character_id = client.get("/api/theater-numeric/stories").json()[
            "character_id"
        ]
        manager.current_name = "新猫娘"
        blocked = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "stale_selector_start",
                "character_id": old_character_id,
            },
        )

    assert blocked.status_code == 409
    assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
    assert opening_calls == []
    assert not list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))


def test_numeric_v2_router_rechecks_package_after_opening(tmp_path, monkeypatch):
    """If stories are deleted during opening generation, late results cannot recreate orphan Sessions."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    package_path = (
        tmp_path
        / "theater"
        / "numeric_v2"
        / "packages"
        / "numeric_v2_contract.json"
    )

    async def delete_during_opening(*_args, **_kwargs):
        package_path.unlink()
        return _performance("这个开场不应提交。", opening=True)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_opening",
        delete_during_opening,
    )

    with client:
        blocked = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "deleted_story_start"},
        )

    assert blocked.status_code == 404
    assert blocked.json()["reason"] == "numeric_story_not_found"
    assert not list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))


def test_numeric_v2_router_locks_final_session_creation_only(tmp_path, monkeypatch):
    """Opening generation does not hold locks long; final revalidation and Session creation hold both lifecycle locks."""  # noqa: DOCSTRING_CJK

    story_guard_depth = {"value": 0}
    actor_lock_states = []
    commit_lock_states = []
    original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
    original_start = numeric_theater_router.NumericV2Runtime.start_session

    @asynccontextmanager
    async def tracked_story_guard(runtime):
        async with original_guard(runtime):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    async def tracked_opening(*_args, **_kwargs):
        actor_lock_states.append({
            "character": numeric_theater_router.character_config_mutation_lock.locked(),
            "story": story_guard_depth["value"] > 0,
        })
        return _performance("开场生成完成。", opening=True)

    async def tracked_start(runtime, *args, **kwargs):
        commit_lock_states.append({
            "character": numeric_theater_router.character_config_mutation_lock.locked(),
            "story": story_guard_depth["value"] > 0,
        })
        return await original_start(runtime, *args, **kwargs)

    client = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "start_session",
        tracked_start,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_opening",
        tracked_opening,
    )

    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "locked_start"},
        )

    assert started.status_code == 200
    assert actor_lock_states == [{"character": False, "story": False}]
    assert commit_lock_states == [{"character": True, "story": True}]


def test_numeric_v2_router_preserves_each_catgirls_story_session(tmp_path, monkeypatch):
    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                    "新猫娘": _catgirl_profile("新猫娘", "活泼而坦率。"),
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)

    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "catgirl_before_change"},
        )
        assert started.status_code == 200
        manager.current_name = "新猫娘"
        second = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "catgirl_after_change"},
        )
        assert second.status_code == 200
        assert second.json()["session"]["session_id"] == "catgirl_after_change"
        assert sorted(
            path.stem
            for path in (tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json")
        ) == ["catgirl_after_change", "catgirl_before_change"]

        stale_tab = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "catgirl_before_change",
                "client_turn_id": "stale_tab_turn",
                "base_revision": 0,
                "message": "旧页面不能推进新演绎。",
            },
        )
        assert stale_tab.status_code == 409
        assert stale_tab.json()["reason"] == "catgirl_changed_requires_new_session"

        manager.current_name = "测试猫娘"
        restored_first = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        assert restored_first.status_code == 200
        assert restored_first.json()["session"]["session_id"] == "catgirl_before_change"

        manager.current_name = "新猫娘"
        restored_second = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        assert restored_second.status_code == 200
        assert restored_second.json()["session"]["session_id"] == "catgirl_after_change"


def test_numeric_v2_router_rejects_reusing_id_when_same_catgirl_profile_changed(
    tmp_path,
    monkeypatch,
):
    class _MutableProfileConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.personality = "安静而认真。"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": "测试猫娘",
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", self.personality)
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _MutableProfileConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "same_id_profile"},
        )
        assert started.status_code == 200
        manager.personality = "更新后更活泼。"

        replacement = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "same_id_profile",
                "replace_existing": True,
            },
        )
        active_replacement = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "same_id_profile_new",
                "replace_existing": True,
            },
        )

        assert replacement.status_code == 400
        assert replacement.json()["reason"] == "numeric_replacement_session_id_must_differ"
        assert active_replacement.status_code == 409
        assert active_replacement.json()["reason"] == "numeric_active_session_cannot_restart"
        assert (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "same_id_profile.json"
        ).is_file()


def test_numeric_v2_restart_keeps_ended_session_when_new_opening_fails(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "restart_source"},
        )
        assert started.status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "restart_source",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        )
        assert ended.status_code == 200

        async def failed_opening(*args, **kwargs):
            raise NumericV2ActorError("numeric_v2_actor_model_call_failed")

        monkeypatch.setattr(
            numeric_theater_router.NumericV2Actor,
            "generate_opening",
            failed_opening,
        )
        restarted = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "restart_target",
                "replace_existing": True,
            },
        )

        assert restarted.status_code == 502
        assert restarted.json()["reason"] == "numeric_v2_actor_failed"
        active = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        assert active.status_code == 200
        assert active.json()["session"]["session_id"] == "restart_source"
        assert active.json()["session"]["status"] == "ended"
        sessions = tmp_path / "theater" / "numeric_v2" / "sessions"
        assert (sessions / "restart_source.json").is_file()
        assert not (sessions / "restart_target.json").exists()


@pytest.mark.parametrize("cleanup_error", [
    OSError("cleanup failed"),
    numeric_theater_router.NumericV2StoreRevisionConflictError("numeric_storage_root_changed"),
    MaintenanceModeError("applying_snapshot", operation="delete", target="theater/receipts"),
])
def test_numeric_v2_restart_stays_successful_when_old_receipt_cleanup_fails(
    tmp_path,
    monkeypatch,
    cleanup_error,
):
    """Failed old-receipt cleanup after new Session commit cannot reverse success."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "cleanup_source"},
        ).status_code == 200
        assert client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "cleanup_source",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).status_code == 200

        def fail_cleanup(_self, _session_id, *, session=None):
            raise cleanup_error

        monkeypatch.setattr(
            NumericV2ArchiveStore,
            "delete_session_receipts",
            fail_cleanup,
        )
        restarted = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "cleanup_target",
                "replace_existing": True,
            },
        )
        active = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )

    assert restarted.status_code == 200
    assert restarted.json()["session"]["session_id"] == "cleanup_target"
    assert active.status_code == 200
    assert active.json()["session"]["session_id"] == "cleanup_target"


def test_numeric_tts_merges_committed_dialogue_blocks_without_actions(tmp_path, monkeypatch):
    captured = {}
    story_guard_depth = {"value": 0}
    original_guard = numeric_theater_router.NumericV2Runtime.story_session_guard
    original_restore = numeric_theater_router.NumericV2Runtime.restore_session
    restore_calls = []

    @asynccontextmanager
    async def tracked_story_guard(runtime):
        async with original_guard(runtime):
            story_guard_depth["value"] += 1
            try:
                yield
            finally:
                story_guard_depth["value"] -= 1

    async def capture_speech(*args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        captured["character_lock_held"] = (
            numeric_theater_router.character_config_mutation_lock.locked()
        )
        captured["story_lock_held"] = story_guard_depth["value"] > 0
        return {"audio_queued": True, "speech_id": "speech-1"}

    async def tracked_restore(runtime, session_id):
        restore_calls.append(story_guard_depth["value"] > 0)
        return await original_restore(runtime, session_id)

    monkeypatch.setattr(numeric_theater_router, "speak_committed_line", capture_speech)
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "story_session_guard",
        tracked_story_guard,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "restore_session",
        tracked_restore,
    )
    client = _client(
        tmp_path,
        monkeypatch,
        opening_text="（她抬起眼睛）你回来了。（她让开门口）先进来吧。",
    )
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "numeric_tts_binding"},
        )
        assert started.status_code == 200

        narration = client.post(
            "/api/theater-numeric/session/speak-block",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "numeric_tts_binding",
                "revision": 0,
                "block_index": 0,
                "playback_request_id": "tts-narration",
                "lifecycle_revision": 0,
            },
        )
        assert narration.status_code == 422
        assert narration.json()["reason"] == "numeric_speak_block_not_dialogue"
        restore_calls.clear()

        dialogue = client.post(
            "/api/theater-numeric/session/speak-block",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "numeric_tts_binding",
                "revision": 0,
                "block_index": 2,
                "dialogue_block_indexes": [2, 4],
                "playback_request_id": "tts-dialogue",
                "lifecycle_revision": 0,
            },
        )

    assert dialogue.status_code == 200
    assert dialogue.json()["speech_id"] == "speech-1"
    assert dialogue.json()["dialogue_block_count"] == 2
    assert captured["character_name"] == "测试猫娘"
    assert captured["args"][0] == "你回来了。 先进来吧。"
    assert captured["interrupt_audio"] is True
    assert captured["character_lock_held"] is True
    assert captured["story_lock_held"] is True
    assert restore_calls == [False, True]


@pytest.mark.parametrize("change", ["exit", "exit_current", "exit_resume", "resume_current", "ending", "none"])
@pytest.mark.parametrize("during_request", [False, True])
def test_numeric_tts_fences_lifecycle_changes(tmp_path, monkeypatch, change, during_request):
    """Reject stale speech while allowing current speech and natural ending playback."""
    queued = []
    original_restore = numeric_theater_router.NumericV2Runtime.restore_session
    scope = {"story_id": "numeric_v2_contract", "session_id": "tts_lifecycle"}

    async def capture_speech(*args, **kwargs):
        queued.append(args[0])
        return {"audio_queued": True, "speech_id": "lifecycle-speech"}

    async def change_lifecycle(runtime):
        if change == "none":
            return
        await runtime.end_session(scope["session_id"], base_revision=0,
            base_lifecycle_revision=0, reason="natural_ending" if change == "ending" else "user_exit")
        if change in {"exit_resume", "resume_current"}:
            await runtime.resume_session(scope["session_id"], base_revision=0, base_lifecycle_revision=1)

    async def restore_then_change(runtime, session_id):
        stored = await original_restore(runtime, session_id)
        # Place the lifecycle change between the unlocked read and final enqueue guard.
        monkeypatch.setattr(numeric_theater_router.NumericV2Runtime, "restore_session", original_restore)
        await change_lifecycle(runtime)
        return stored

    monkeypatch.setattr(numeric_theater_router, "speak_committed_line", capture_speech)
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        if during_request:
            monkeypatch.setattr(numeric_theater_router.NumericV2Runtime, "restore_session", restore_then_change)
        else:
            runtime = client.portal.call(numeric_theater_router._runtime_for_story,
                numeric_theater_router.get_config_manager(), scope["story_id"])
            client.portal.call(change_lifecycle, runtime)
        # A natural ending response carries its new lifecycle version.
        lifecycle_revision = 1 if change == "ending" and not during_request else 0
        if not during_request and change in {"exit_current", "resume_current"}:
            lifecycle_revision = 1 if change == "exit_current" else 2
        response = client.post("/api/theater-numeric/session/speak-block", json={**scope,
            "revision": 0, "lifecycle_revision": lifecycle_revision, "block_index": 1,
            "playback_request_id": f"tts-{change}-{during_request}"})
        allowed = change == "none" or (change in {"ending", "resume_current"} and not during_request)
        assert response.status_code == (200 if allowed else 409), response.text
        assert bool(queued) is allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["malformed", "unreadable", "missing", "non_object", "bad_map", "duplicate_name"])
async def test_numeric_audit_defers_when_character_source_is_unavailable(tmp_path, monkeypatch, failure):
    """Fallback profiles must never quarantine real saves or consume the audit-once marker."""
    import builtins
    from contextlib import nullcontext
    from tests.unit.test_character_memory_regression import _make_config_manager
    from services.theater import numeric_v2_maintenance
    from services.theater.numeric_v2_identity import numeric_v2_catgirl_binding

    cm = _make_config_manager(tmp_path)
    cm.save_characters({"当前猫娘": "C0", "猫娘": {
        f"C{i}": {"_reserved": {"character_id": "character_" + f"{i + 1:032x}"}}
        for i in range(8)}, "主人": {"昵称": "哥哥"}}, bypass_write_fence=True)
    root = numeric_theater_router._numeric_root(cm)
    registry = numeric_theater_router.NumericV2PackageRegistry(root / "numeric_v2" / "packages")
    registry.import_package(numeric_v2_story())
    runtime = numeric_theater_router.NumericV2Runtime(registry.load_engine("numeric_v2_contract"), root)
    for i in range(8):
        await runtime.start_session(session_id=f"audit_c{i}",
            catgirl_binding=numeric_v2_catgirl_binding(cm, f"C{i}"),
            opening_performance=_performance("你回来了。", opening=True))
    before = {path: path.read_bytes() for path in (root / "numeric_v2").rglob("*.json")}
    config_path = Path(cm.get_config_path("characters.json"))
    original_config = config_path.read_bytes()
    cm._characters_cache = None
    monkeypatch.setattr(numeric_theater_router, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(numeric_theater_router, "_numeric_write_transaction", lambda *a: nullcontext)
    with monkeypatch.context() as broken:
        if failure == "unreadable":
            original_open = builtins.open
            def unreadable(path, *args, **kwargs):
                if Path(path) == config_path:
                    raise PermissionError("test-unreadable")
                return original_open(path, *args, **kwargs)
            broken.setattr(builtins, "open", unreadable)
        elif failure == "missing":
            config_path.unlink()
        elif failure == "duplicate_name":
            ambiguous = json.loads(original_config)
            ambiguous["猫娘"][" C0 "] = ambiguous["猫娘"].pop("C1")
            config_path.write_text(json.dumps(ambiguous), encoding="utf-8")
        else:
            config_path.write_text({"malformed": '{"猫娘":', "non_object": '[]',
                                    "bad_map": '{"猫娘": []}'}[failure], encoding="utf-8")
        with pytest.raises(ValueError, match="numeric_character_config_unavailable"):
            await numeric_theater_router._registry(cm)
    after = {path: path.read_bytes() for path in (root / "numeric_v2").rglob("*.json")}
    assert after == before
    assert not (root / "numeric_v2" / "quarantine").exists()
    assert str(root.resolve()) not in numeric_v2_maintenance._MAINTAINED_ROOTS
    config_path.write_bytes(original_config)
    await numeric_theater_router._registry(cm)
    assert str(root.resolve()) in numeric_v2_maintenance._MAINTAINED_ROOTS
    assert len(list((root / "numeric_v2" / "sessions").glob("*.json"))) == 8


def test_numeric_end_receipt_archives_public_performance_once(tmp_path, monkeypatch):
    captured = {"calls": 0}

    class _MemoryResponse:
        content = b'{"status":"success","count":1}'
        is_success = True

        @staticmethod
        def json():
            return {"status": "success", "count": 1}

    class _MemoryClient:
        async def post(self, url, *, json, timeout):
            captured["calls"] += 1
            captured["character_lock_held"] = (
                numeric_theater_router.character_config_mutation_lock.locked()
            )
            captured["url"] = url
            captured["payload"] = json
            captured["timeout"] = timeout
            return _MemoryResponse()

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: _MemoryClient(),
    )
    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "archive_session"},
        )
        assert started.status_code == 200
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_session",
                "client_turn_id": "archive_turn",
                "base_revision": 0,
                "message": "我把信放在桌上。",
            },
        )
        assert submitted.status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        ).json()
        receipt = {
            "story_id": "numeric_v2_contract",
            "session_id": "archive_session",
            "revision": 1,
            "end_receipt_id": ended["end_receipt_id"],
        }

        archived = client.post(
            "/api/theater-numeric/session/archive",
            json={**receipt, "archive_request_id": ended["archive_request_id"]},
        )
        archive_detail = client.get(
            "/api/theater-numeric/memory/archive",
            params={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_session",
            },
        )
        archive_store = NumericV2ArchiveStore(tmp_path / "theater")
        # Simulate interruption after persisting the written receipt but before writing the Session watermark pointer.
        archive_store._write(
            archive_store._session_path("archive_session"),
            {
                "receipt_id": ended["end_receipt_id"],
                "archived_through_revision": -1,
            },
        )
        replay = client.post(
            "/api/theater-numeric/session/archive",
            json={**receipt, "archive_request_id": ended["archive_request_id"]},
        )
        repaired_pointer = archive_store._read(
            archive_store._session_path("archive_session")
        )
        restored = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        restarted = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_session_next_run",
                "replace_existing": True,
            },
        )

    assert archived.status_code == 200
    assert archived.json()["status"] == "written"
    assert archive_detail.status_code == 200
    public_archive = archive_detail.json()["archive"]
    assert public_archive["opening"]["performance"] == "风铃轻轻响了一声。\n\n你回来了。"
    performed_at = public_archive["turns"][0]["performed_at"]
    assert datetime.fromisoformat(performed_at).tzinfo is not None
    assert public_archive["turns"] == [{
        "revision": 1,
        "performed_at": performed_at,
        "player_input": "我把信放在桌上。",
        "performance": "（风铃轻轻响了一声）我在听。",
        "parts": [
            {"kind": "action", "phase": "ordinary", "text": "（风铃轻轻响了一声）"},
            {"kind": "dialogue", "phase": "ordinary", "text": "我在听。"},
        ],
    }]
    assert "metrics" not in json.dumps(public_archive, ensure_ascii=False)
    assert replay.status_code == 200
    assert replay.json()["status"] == "already_written"
    assert repaired_pointer["archived_through_revision"] == 1
    assert restored.json()["end_receipt_id"] == receipt["end_receipt_id"]
    assert restored.json()["archive_status"] == "written"
    assert restarted.status_code == 200
    assert restarted.json()["session"]["session_id"] == "archive_session_next_run"
    assert not (
        tmp_path / "theater" / "numeric_v2" / "sessions" / "archive_session.json"
    ).exists()
    assert captured["calls"] == 1
    assert captured["character_lock_held"] is False
    assert captured["url"].endswith("/%E6%B5%8B%E8%AF%95%E7%8C%AB%E5%A8%98")
    assert captured["payload"]["idempotency_key"] == ended["archive_request_id"]
    memory_text = captured["payload"]["input_history"]
    memory_messages = json.loads(memory_text)
    assert "我在听。" in memory_text
    assert "我把信放在桌上。" not in memory_text
    assert [message["role"] for message in memory_messages] == ["system"]
    assert all(
        message["metadata"]["source"] == THEATER_MEMORY_SOURCE
        for message in memory_messages
    )
    assert all(message["metadata"]["episode_status"] == "paused" for message in memory_messages)
    assert memory_messages[0]["metadata"]["memory_tier"] == "episode_summary"
    assert memory_messages[0]["metadata"]["message_kind"] == "episode_summary"
    assert "【" not in memory_text
    assert "metrics" not in memory_text
    assert "suggested_inputs" not in memory_text
    assert "mainline_" not in memory_text

    # Episode capsules remain system messages after shared conversion, preserving internal provenance metadata.
    persisted_messages = messages_to_dict(convert_to_messages(memory_messages))
    assert [message["type"] for message in persisted_messages] == ["system"]
    assert all(
        message["data"]["metadata"]["source"] == THEATER_MEMORY_SOURCE
        for message in persisted_messages
    )
    public_archives = list(
        (tmp_path / "theater" / "numeric_v2" / "public_archives").glob("*.json")
    )
    assert len(public_archives) == 1
    public_archive = json.loads(public_archives[0].read_text(encoding="utf-8"))
    assert public_archive["schema"] == "neko.theater.numeric.v2.public-archive"
    assert public_archive["session_id"] == "archive_session"
    assert public_archive["turns"][0]["player_input"] == "我把信放在桌上。"
    assert "我在听。" in public_archive["turns"][0]["performance"]
    assert "metrics" not in json.dumps(public_archive, ensure_ascii=False)
    assert "mainline_" not in json.dumps(public_archive, ensure_ascii=False)


def test_numeric_archive_written_retry_respects_cloudsave_write_fence(
    tmp_path,
    monkeypatch,
):
    """Maintenance mode cannot implicitly repair Session archive watermarks through written-receipt retries."""  # noqa: DOCSTRING_CJK

    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_fence_replay",
            },
        )
        assert started.status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_fence_replay",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).json()

        archive_store = NumericV2ArchiveStore(tmp_path / "theater")
        receipt = archive_store.load(ended["end_receipt_id"])
        assert receipt is not None
        archive_store.update(
            receipt,
            status="written",
            archive_request_id=ended["archive_request_id"],
        )
        session_pointer_path = archive_store._session_path("archive_fence_replay")
        # Simulate interruption between persisting a written receipt and committing the Session watermark.
        archive_store._write(
            session_pointer_path,
            {
                "receipt_id": ended["end_receipt_id"],
                "archived_through_revision": -1,
            },
        )
        fence_calls = []

        def _blocked(_config_manager, *, operation: str, target: str):
            fence_calls.append((operation, target))
            raise MaintenanceModeError(
                "applying_snapshot",
                operation=operation,
                target=target,
            )

        monkeypatch.setattr(
            numeric_theater_router,
            "assert_cloudsave_writable",
            _blocked,
        )
        blocked_response = client.post(
            "/api/theater-numeric/session/archive",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "archive_fence_replay",
                "revision": 0,
                "end_receipt_id": ended["end_receipt_id"],
                "archive_request_id": ended["archive_request_id"],
            },
        )
        assert blocked_response.status_code == 409
        blocked_body = blocked_response.json()
        assert blocked_body["archive_status"] == "written"
        assert blocked_body["archive_public_pending"] is False
        assert blocked_body["retryable"] is True

    pointer = archive_store._read(session_pointer_path)
    assert fence_calls == [("save", "theater/numeric_v2/archives")]
    assert pointer["archived_through_revision"] == -1


def test_numeric_story_memory_can_be_pinned_and_forgotten(tmp_path, monkeypatch):
    """Explicit forgetting clears hot memories, cold archives, and old receipts, retaining the Session."""  # noqa: DOCSTRING_CJK

    captured = {"forgotten": False}
    pin_lock_states = []
    original_pin = NumericV2ArchiveStore.set_public_archive_pinned

    def tracked_pin(store, *args, **kwargs):
        pin_lock_states.append(
            numeric_theater_router.character_config_mutation_lock.locked()
        )
        return original_pin(store, *args, **kwargs)

    monkeypatch.setattr(
        NumericV2ArchiveStore,
        "set_public_archive_pinned",
        tracked_pin,
    )

    class _MemoryResponse:
        content = b"{}"
        is_success = True

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class _MemoryClient:
        async def post(self, url, *, json, timeout):
            if url.endswith("/theater/forget"):
                captured["forgotten"] = True
                return _MemoryResponse({
                    "ok": True,
                    "forget_marker": "marker_1",
                    "removed_recent": 1,
                    "removed_time_index": 3,
                })
            return _MemoryResponse({"status": "cached", "count": 1})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: _MemoryClient(),
    )
    client = _client(tmp_path, monkeypatch)
    with client:
        client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "forget_session"},
        )
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "forget_session",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).json()
        archived = client.post(
            "/api/theater-numeric/session/archive",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "forget_session",
                "revision": 0,
                "end_receipt_id": ended["end_receipt_id"],
                "archive_request_id": ended["archive_request_id"],
            },
        )
        listed = client.get(
            "/api/theater-numeric/memory/archives",
            params={"story_id": "numeric_v2_contract"},
        )
        pinned = client.post(
            "/api/theater-numeric/memory/archive/pin",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "forget_session",
                "pinned": True,
            },
        )
        forgotten = client.post(
            "/api/theater-numeric/memory/forget",
            json={
                "story_id": "numeric_v2_contract",
                "character_id": "character_" + "1" * 32,
            },
        )
        after = client.get(
            "/api/theater-numeric/memory/archives",
            params={"story_id": "numeric_v2_contract"},
        )
        active = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )

    session_payload = json.loads(
        (
            tmp_path
            / "theater"
            / "numeric_v2"
            / "sessions"
            / "forget_session.json"
        ).read_text(encoding="utf-8")
    )

    assert archived.json()["status"] == "written"
    assert len(listed.json()["archives"]) == 1
    assert pinned.json()["archive"]["pinned"] is True
    assert pin_lock_states == [True]
    assert forgotten.json() == {
        "ok": True,
        "removed_recent": 1,
        "removed_time_index": 3,
        "removed_archives": 1,
        "removed_receipts": 2,
    }
    assert captured["forgotten"] is True
    assert after.json()["archives"] == []
    assert active.json()["session"]["session_id"] == "forget_session"
    assert active.json()["archive_status"] == "skipped"
    assert session_payload["session"]["forgotten_through_revision"] == 0


@pytest.mark.parametrize("read_failure", ["permission", "invalid_json"])
def test_numeric_story_memory_forget_aborts_before_partial_delete_on_receipt_read_error(
    tmp_path,
    monkeypatch,
    read_failure,
):
    """Unreadable/unparseable receipts abort forgetting before memory-digest deletion."""  # noqa: DOCSTRING_CJK

    memory_calls = []

    class _UnexpectedMemoryClient:
        async def post(self, *_args, **_kwargs):
            memory_calls.append(True)
            raise AssertionError("本地遗忘目标预检失败后不能删除记忆摘要")

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: _UnexpectedMemoryClient(),
    )
    client = _client(tmp_path, monkeypatch)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "forget_receipt_io_failure",
            },
        )
        assert started.status_code == 200
        ended = client.post(
            "/api/theater-numeric/session/end",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "forget_receipt_io_failure",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).json()

        archive_store = NumericV2ArchiveStore(tmp_path / "theater")
        receipt_path = archive_store._receipt_path(ended["end_receipt_id"])
        pointer_path = archive_store._session_path("forget_receipt_io_failure")
        path_type = type(receipt_path)
        original_read_text = path_type.read_text

        def transient_read(path, *args, **kwargs):
            if path == receipt_path:
                if read_failure == "invalid_json":
                    return "{"
                raise PermissionError("temporary receipt failure")
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(path_type, "read_text", transient_read)
        forgotten = client.post(
            "/api/theater-numeric/memory/forget",
            json={
                "story_id": "numeric_v2_contract",
                "character_id": "character_" + "1" * 32,
            },
        )

    assert forgotten.status_code == 502
    assert forgotten.json()["reason"] == "numeric_theater_memory_forget_failed"
    assert memory_calls == []
    assert receipt_path.is_file()
    assert pointer_path.is_file()


def test_numeric_story_memory_can_be_forgotten_after_package_deletion(
    tmp_path,
    monkeypatch,
):
    """After package deletion, stable story_id still clears residual memories."""  # noqa: DOCSTRING_CJK

    captured = {}

    class _MemoryResponse:
        content = b"{}"
        is_success = True

        @staticmethod
        def json():
            return {
                "ok": True,
                "forget_marker": "marker_1",
                "removed_recent": 1,
                "removed_time_index": 1,
            }

    class _MemoryClient:
        async def post(self, url, *, json, timeout):
            captured["url"] = url
            captured["payload"] = json
            captured["character_lock_held"] = (
                numeric_theater_router.character_config_mutation_lock.locked()
            )
            return _MemoryResponse()

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: _MemoryClient(),
    )
    client = _client(tmp_path, monkeypatch)
    with client:
        deleted = client.delete(
            "/api/theater-numeric/packages/numeric_v2_contract",
        )
        forgotten = client.post(
            "/api/theater-numeric/memory/forget",
            json={
                "story_id": "numeric_v2_contract",
                "character_id": "character_" + "1" * 32,
            },
        )

    assert deleted.status_code == 200
    assert forgotten.status_code == 200
    assert forgotten.json() == {
        "ok": True,
        "removed_recent": 1,
        "removed_time_index": 1,
        "removed_archives": 0,
        "removed_receipts": 0,
    }
    assert captured["payload"] == {"story_id": "numeric_v2_contract"}
    assert captured["character_lock_held"] is False


def test_numeric_story_memory_forget_rejects_switched_character(
    tmp_path,
    monkeypatch,
):
    """Old-character confirmation dialogs cannot delete the new current character's memories."""  # noqa: DOCSTRING_CJK

    class _MutableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "测试猫娘"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                    "新猫娘": _catgirl_profile("新猫娘", "活泼而坦率。"),
                },
                "主人": {"昵称": "哥哥"},
            }

    class _UnexpectedMemoryClient:
        async def post(self, *_args, **_kwargs):
            raise AssertionError("角色不匹配时不能调用记忆删除")

    manager = _MutableConfigManager(tmp_path)
    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: _UnexpectedMemoryClient(),
    )
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    with client:
        listed = client.get("/api/theater-numeric/stories")
        old_character_id = listed.json()["character_id"]
        manager.current_name = "新猫娘"
        blocked = client.post(
            "/api/theater-numeric/memory/forget",
            json={
                "story_id": "numeric_v2_contract",
                "character_id": old_character_id,
            },
        )

    assert blocked.status_code == 409
    assert blocked.json()["reason"] == "catgirl_changed_requires_refresh"


def test_numeric_memory_projection_builds_one_compact_episode_summary():
    """Full performances remain in Session; daily memory receives one ordered episode summary."""  # noqa: DOCSTRING_CJK

    session = SimpleNamespace(
        story_package_id="numeric_v2_contract",
        session_id="memory_projection",
        revision=2,
        opening_performance={
            "scene_narration": "雨点敲在窗沿。",
            "performance": "（抬起头）你来了。",
        },
        performance_history=(
            {
                "revision": 1,
                "input_text": "把合同递给她。",
                "performance": "（接过合同）我看看。",
            },
            {
                "revision": 2,
                "input_text": "一起去找中介。",
                "segments": [
                    {
                        "phase": "source_response",
                        "performance": "（站起身）走吧。",
                    },
                    {
                        "phase": "transition_bridge",
                        "scene_narration": "雨停后，两人来到街角。",
                    },
                    {
                        "phase": "target_opening",
                        "scene_narration": "卷帘门已经落锁。",
                        "performance": "（攥紧合同）他们跑了。",
                    },
                ],
            },
        ),
    )

    messages = build_numeric_v2_memory_messages(
        title="雨夜合租",
        session=session,
        ending=None,
    )

    assert [message["role"] for message in messages] == ["system"]
    capsule = messages[0]
    transition_text = json.dumps(capsule["content"], ensure_ascii=False)
    expected_order = [
        "走吧。",
        "雨停后，两人来到街角。",
        "卷帘门已经落锁。",
        "他们跑了。",
    ]
    assert [transition_text.index(text) for text in expected_order] == sorted(
        transition_text.index(text) for text in expected_order
    )
    assert capsule["metadata"]["memory_tier"] == "episode_summary"
    assert capsule["metadata"]["episode_summary"]
    assert "把合同递给她" not in transition_text
    assert "一起去找中介" not in transition_text
    assert "【" not in json.dumps(messages, ensure_ascii=False)


def test_sql_history_serialization_preserves_theater_and_allowed_runtime_metadata():
    """Theater metadata and allowlisted runtime fields coexist in one time-indexed message."""  # noqa: DOCSTRING_CJK

    history = SQLChatMessageHistory.__new__(SQLChatMessageHistory)
    serialized = json.loads(history._serialize(HumanMessage(
        content="把合同递过去。",
        additional_kwargs={
            "anti_repeat_response_id": "response-1",
            "private_note": "不能进入时间索引",
        },
        metadata={"source": THEATER_MEMORY_SOURCE, "session_id": "memory_projection"},
    )))

    assert serialized == {
        "type": "human",
        "data": {
            "content": "把合同递过去。",
            "additional_kwargs": {
                "anti_repeat_response_id": "response-1",
            },
            "metadata": {
                "source": THEATER_MEMORY_SOURCE,
                "session_id": "memory_projection",
            },
        },
    }
    assert HumanMessage(
        content="把合同递过去。",
        metadata={"source": THEATER_MEMORY_SOURCE},
    ).to_openai() == {
        "role": "user",
        "content": "把合同递过去。",
    }


def test_numeric_archive_retries_transient_windows_permission_error(monkeypatch):
    from services.theater import numeric_v2_archive

    monkeypatch.setattr(numeric_v2_archive, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(numeric_v2_archive, "time", SimpleNamespace(sleep=lambda _: None))
    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("busy")
        return "ready"

    assert numeric_v2_archive._retry_windows_permission_error(operation) == "ready"
    assert attempts == 3


@pytest.mark.asyncio
async def test_numeric_end_receipt_concurrent_creation_converges(tmp_path):
    """Concurrent reads of one ending fact obtain the same receipt and archive request ID."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="numeric_v2_contract",
        session_id="receipt_concurrent",
        revision=7,
        catgirl_binding={
            "character_id": "character_" + "1" * 32,
            "catgirl_name": "测试猫娘",
        },
    )

    receipts = await asyncio.gather(
        *(store.acreate_or_get(session) for _ in range(8))
    )

    assert len({item["receipt_id"] for item in receipts}) == 1
    assert len({item["archive_request_id"] for item in receipts}) == 1
    assert receipts[0]["archive_request_id"].startswith("theater_archive_")

    # Continuing a Session produces a new revision; exiting again must create a new memory receipt.
    later_session = SimpleNamespace(
        story_package_id=session.story_package_id,
        session_id=session.session_id,
        revision=8,
        catgirl_binding=session.catgirl_binding,
    )
    later_receipt = await store.acreate_or_get(later_session)
    assert later_receipt["receipt_id"] != receipts[0]["receipt_id"]
    assert later_receipt["revision"] == 8


def test_numeric_archive_receipt_advances_incremental_watermark_after_success(tmp_path):
    """Exiting after continuation archives only new public turns since the last successful write."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_" + "1" * 32,
        "catgirl_name": "测试猫娘",
    }
    first_session = SimpleNamespace(
        story_package_id="numeric_v2_contract",
        session_id="incremental_archive",
        revision=3,
        catgirl_binding=binding,
    )
    first_receipt = store.create_or_get(first_session)
    assert first_receipt["archive_from_revision"] == 1
    assert first_receipt["archive_through_revision"] == 3
    assert first_receipt["include_opening"] is True

    store.update(first_receipt, status="written")
    resumed_session = SimpleNamespace(
        story_package_id=first_session.story_package_id,
        session_id=first_session.session_id,
        revision=6,
        catgirl_binding=binding,
    )
    resumed_receipt = store.create_or_get(resumed_session)

    assert resumed_receipt["archive_from_revision"] == 4
    assert resumed_receipt["archive_through_revision"] == 6
    assert resumed_receipt["include_opening"] is False


def test_numeric_archive_forget_watermark_excludes_previous_transcript(tmp_path):
    """Archiving a continued old Session writes only turns after explicit forgetting."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="numeric_v2_contract",
        session_id="forgotten_archive",
        revision=2,
        forgotten_through_revision=1,
        catgirl_binding={
            "character_id": "character_" + "1" * 32,
            "catgirl_name": "测试猫娘",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "这是已遗忘的开场。"},
        performance_history=(
            {
                "revision": 1,
                "input_text": "这是已遗忘的输入。",
                "performance": "这是已遗忘的回应。",
            },
            {
                "revision": 2,
                "input_text": "这是遗忘后的输入。",
                "performance": "这是遗忘后的回应。",
            },
        ),
    )

    receipt = store.create_or_get(session)
    archive = build_numeric_v2_public_archive(
        title="遗忘边界测试",
        session=session,
        ending=None,
    )

    assert receipt["archive_from_revision"] == 2
    assert receipt["archive_through_revision"] == 2
    assert receipt["include_opening"] is False
    assert archive["opening"] == {"performance": "", "parts": [], "performed_at": ""}
    assert [turn["revision"] for turn in archive["turns"]] == [2]
    assert archive["turns"][0]["player_input"] == "这是遗忘后的输入。"
    assert archive["turns"][0]["performance"] == "这是遗忘后的回应。"


def test_numeric_archive_receipt_repairs_watermark_before_next_revision(tmp_path):
    """Even without endpoint retries, the next exit repairs watermarks from written receipts first."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_" + "1" * 32,
        "catgirl_name": "测试猫娘",
    }
    first_session = SimpleNamespace(
        story_package_id="numeric_v2_contract",
        session_id="interrupted_watermark",
        revision=3,
        catgirl_binding=binding,
    )
    first_receipt = store.create_or_get(first_session)
    interrupted_written = {**first_receipt, "status": "written"}
    # Write the receipt without the Session pointer, simulating power loss between atomic writes.
    store._write(
        store._receipt_path(first_receipt["receipt_id"]),
        interrupted_written,
    )

    resumed_receipt = store.create_or_get(SimpleNamespace(
        story_package_id=first_session.story_package_id,
        session_id=first_session.session_id,
        revision=6,
        catgirl_binding=binding,
    ))

    assert resumed_receipt["archive_from_revision"] == 4
    assert resumed_receipt["include_opening"] is False


def test_numeric_receipt_gc_preserves_legacy_written_receipt_until_cold_archive_exists(tmp_path):
    """GC cannot prematurely destroy pre-upgrade receipts written to memory but not cold archives."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_legacy_archive",
        "catgirl_name": "小葵",
    }
    first = SimpleNamespace(
        story_package_id="story_legacy_archive",
        session_id="legacy_archive_session",
        revision=1,
        catgirl_binding=binding,
    )
    first_receipt = store.create_or_get(first)
    store.update(first_receipt, status="written")
    second = SimpleNamespace(
        story_package_id=first.story_package_id,
        session_id=first.session_id,
        revision=2,
        catgirl_binding=binding,
    )
    second_receipt = store.create_or_get(second)
    store.update(second_receipt, status="skipped")

    store.cleanup_receipts({first.session_id})

    assert store.has_written_receipt_for_session(first.session_id) is True
    assert store._receipt_path(first_receipt["receipt_id"]).is_file()
    assert store.load_for_session(first.session_id)["receipt_id"] == second_receipt["receipt_id"]


def test_numeric_receipt_gc_aborts_on_transient_receipt_read_failure(
    tmp_path,
    monkeypatch,
):
    """Temporarily unreadable receipts abort GC, preserving pointers and compatibility evidence."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_receipt_transient_io",
        session_id="receipt_transient_io_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_receipt_transient_io",
            "catgirl_name": "小葵",
        },
    )
    receipt = store.create_or_get(session)
    receipt_path = store._receipt_path(receipt["receipt_id"])
    pointer_path = store._session_path(session.session_id)
    path_type = type(receipt_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == receipt_path:
            raise PermissionError("temporary receipt failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    with pytest.raises(
        NumericV2ArchiveError,
        match="numeric_end_receipt_read_failed",
    ):
        store.cleanup_receipts({session.session_id})

    assert receipt_path.is_file()
    assert pointer_path.is_file()


def test_numeric_public_archives_keep_latest_five_plus_pinned(tmp_path):
    """Cold archives are bounded by default; user-favorited old playthroughs bypass automatic eviction."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)

    def session(index: int):
        return SimpleNamespace(
            story_package_id="story_retention",
            session_id=f"session_{index}",
            revision=index,
            catgirl_binding={
                "character_id": "character_retention",
                "catgirl_name": "小葵",
                "player_address": "哥哥",
            },
            opening_performance={"performance": "你来了。"},
            performance_history=(),
        )

    store.write_public_archive(title="有界剧本", session=session(0), ending=None)
    store.set_public_archive_pinned(
        story_id="story_retention",
        session_id="session_0",
        character_id="character_retention",
        legacy_catgirl_name="小葵",
        pinned=True,
    )
    for index in range(1, 7):
        store.write_public_archive(title="有界剧本", session=session(index), ending=None)

    archives = store.list_public_archives(
        story_id="story_retention",
        character_id="character_retention",
        legacy_catgirl_name="小葵",
    )
    assert len(archives) == 6
    assert {archive["session_id"] for archive in archives} == {
        "session_0", "session_2", "session_3", "session_4", "session_5", "session_6",
    }
    assert next(item for item in archives if item["session_id"] == "session_0")["pinned"] is True

    store.set_public_archive_pinned(
        story_id="story_retention",
        session_id="session_0",
        character_id="character_retention",
        legacy_catgirl_name="小葵",
        pinned=False,
    )
    remaining = store.list_public_archives(
        story_id="story_retention",
        character_id="character_retention",
        legacy_catgirl_name="小葵",
    )
    assert {archive["session_id"] for archive in remaining} == {
        "session_2", "session_3", "session_4", "session_5", "session_6",
    }


def test_numeric_public_archive_stage_can_commit_or_discard(tmp_path):
    """Memory-request failures retain only pending copies, destroyable if users choose no recording afterward."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_stage",
        session_id="session_stage",
        revision=1,
        catgirl_binding={
            "character_id": "character_stage",
            "catgirl_name": "小葵",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)

    store.stage_public_archive(
        receipt=receipt,
        title="两阶段归档",
        session=session,
        ending=None,
    )
    assert not store._public_archive_path(session.session_id).exists()
    assert store._staged_archive_path(receipt["receipt_id"]).is_file()
    store.discard_staged_public_archive(receipt["receipt_id"])
    assert not store._staged_archive_path(receipt["receipt_id"]).exists()

    store.stage_public_archive(
        receipt=receipt,
        title="两阶段归档",
        session=session,
        ending=None,
    )
    store.commit_staged_public_archive(receipt)
    assert store._public_archive_path(session.session_id).is_file()
    assert not store._staged_archive_path(receipt["receipt_id"]).exists()


def _stage_and_break(tmp_path, breaker):
    """Stage a normal receipt and let the caller damage the staged copy the way a mixed-up stage would."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_commit_guard",
        session_id="session_commit_guard",
        revision=2,
        catgirl_binding={
            "character_id": "character_commit_guard",
            "catgirl_name": "小葵",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "你来了。"},
        opening_performed_at="2026-12-20T10:00:00+00:00",
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="提交守卫", session=session, ending=None)
    staged_path = store._staged_archive_path(receipt["receipt_id"])
    staged = store._read(staged_path)
    breaker(staged)
    store._write(staged_path, staged)
    return store, receipt, session, staged_path


def test_commit_refuses_a_staged_copy_the_read_path_would_reject(tmp_path):
    """A payload the listing/detail paths refuse must not consume the only cold copy as published."""

    store, receipt, session, staged_path = _stage_and_break(tmp_path, lambda staged: staged.pop("schema"))

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert staged_path.is_file()
    assert not store._public_archive_path(session.session_id).exists()


def test_commit_refuses_a_staged_copy_from_another_character(tmp_path):
    """The retry authorizes from the receipt, so a staged body of another character must not ship."""

    def swap_character(staged):
        staged["character_id"] = "character_someone_else"

    store, receipt, session, staged_path = _stage_and_break(tmp_path, swap_character)

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert staged_path.is_file()
    assert not store._public_archive_path(session.session_id).exists()


def test_commit_refuses_a_staged_copy_from_another_performance(tmp_path):
    """Same story and character, another opening clock: publishing would credit turns nobody performed."""

    def swap_opening(staged):
        staged["opening"]["performed_at"] = "2026-12-19T10:00:00+00:00"

    store, receipt, session, staged_path = _stage_and_break(tmp_path, swap_opening)

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert staged_path.is_file()
    assert not store._public_archive_path(session.session_id).exists()


def test_commit_refuses_a_staged_copy_reaching_past_the_confirmed_revision(tmp_path):
    """The published revision and the watermark come from the staged body, so it must not exceed the receipt."""

    def raise_revision(staged):
        staged["revision"] = 5

    store, receipt, session, staged_path = _stage_and_break(tmp_path, raise_revision)

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert staged_path.is_file()
    assert not store._public_archive_path(session.session_id).exists()


def test_commit_still_publishes_a_pre_upgrade_receipt_without_a_version(tmp_path):
    """Receipts written before the version fields existed keep the identity checks as their only bound."""

    store, receipt, session, staged_path = _stage_and_break(tmp_path, lambda staged: None)
    legacy_receipt = {
        key: value
        for key, value in receipt.items()
        if key not in {"revision", "archive_through_revision"}
    }

    result = store.commit_staged_public_archive(legacy_receipt)

    assert result.status == "complete"
    assert not staged_path.exists()
    assert store._public_archive_path(session.session_id).is_file()


def _unverifiable_confirmation(tmp_path, suffix: str):
    """A written receipt whose staged copy and cold archive are both gone, i.e. its save is unrecoverable."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id=f"story_orphan_{suffix}",
        session_id=f"session_orphan_{suffix}",
        revision=3,
        catgirl_binding={
            "character_id": f"character_orphan_{suffix}",
            "catgirl_name": "小葵",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "开场。"},
        opening_performed_at="2026-12-21T10:00:00+00:00",
        performance_history=(),
    )
    receipt = store.update(store.create_or_get(session), status="written")
    assert not store._staged_archive_path(receipt["receipt_id"]).exists()
    assert not store._public_archive_path(session.session_id).exists()
    return store, session, receipt


def test_restart_keeps_a_confirmation_nothing_can_verify(tmp_path):
    """Deleting this receipt would erase the player's last record of a save no archive can prove."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "restart")

    store.delete_session_receipts(session.session_id, session=session)

    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    assert store.load(receipt["receipt_id"]) is None
    assert not store._session_path(session.session_id).exists()


def test_cleanup_keeps_a_pointerless_confirmation_nothing_can_verify(tmp_path):
    """Startup cleanup must keep the same record when the Session pointer is already gone."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "cleanup")
    store._session_path(session.session_id).unlink()

    store.cleanup_receipts(set())

    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    assert store.load(receipt["receipt_id"]) is None


def test_public_archive_backfill_tolerates_a_retention_marker_failure(tmp_path, monkeypatch):
    """Retention cleanup runs after the archive is written, so its failure must not fail a restart backfill."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_backfill_retention",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }
    session = SimpleNamespace(
        story_package_id="story_backfill_retention",
        session_id="session_backfill_retention",
        revision=3,
        catgirl_binding=binding,
        opening_performance={"performance": "开场。"},
        performance_history=(),
    )

    def failing_prune(self, **_kwargs):
        raise OSError("retention directory unavailable")

    def failing_marker(self, **_kwargs):
        raise OSError("retention directory read-only")

    monkeypatch.setattr(NumericV2ArchiveStore, "prune_public_archives", failing_prune)
    monkeypatch.setattr(NumericV2ArchiveStore, "_mark_retention_pending", failing_marker)

    # The archive itself is written; only the maintenance cleanup fails, so the caller must still succeed.
    result = store.write_public_archive(title="补建", session=session, ending=None)

    assert store._public_archive_path(session.session_id).is_file()
    assert store._read(store._public_archive_path(session.session_id))["revision"] == 3
    assert getattr(result, "scan_complete", True) is False


def test_unrelated_corrupt_archive_does_not_block_successor_receipt_creation(tmp_path):
    """Retention cleanup retries separately, so an unreadable unrelated archive cannot block saving later revisions."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_retention_retry",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_retention_retry",
            session_id="session_retention_retry",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    corrupt_path = store.public_archive_root / ("0" * 64 + ".json")
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{", encoding="utf-8")
    first = session(0)
    first_receipt = store.create_or_get(first)
    store.stage_public_archive(receipt=first_receipt, title="保留清理", session=first, ending=None)
    first_receipt = store.update(first_receipt, status="written")
    assert store.has_pending_public_archive(first_receipt) is True
    committed = store.commit_staged_public_archive(first_receipt)

    assert committed.status == "complete"
    assert store.has_pending_public_archive(first_receipt) is False
    assert not store._staged_archive_path(first_receipt["receipt_id"]).exists()
    assert store._public_archive_path(first.session_id).is_file()
    pending_markers = list(store.retention_pending_root.glob("*.json"))
    assert len(pending_markers) == 1

    second = session(1)
    second_receipt = store.create_or_get(second)
    assert second_receipt["receipt_id"] != first_receipt["receipt_id"]
    assert second_receipt["revision"] == 1
    assert store._read(store._session_path(second.session_id))["receipt_id"] == second_receipt["receipt_id"]

    corrupt_path.unlink()
    store.stage_public_archive(receipt=second_receipt, title="保留清理", session=second, ending=None)
    second_receipt = store.update(second_receipt, status="written")
    assert store.commit_staged_public_archive(second_receipt).status == "complete"
    assert list(store.retention_pending_root.glob("*.json")) == []


def test_retention_marker_keeps_stable_character_id_across_rename_and_name_reuse(tmp_path):
    """A legacy archive's retention retry must stay bound to its character ID after rename and name reuse."""

    store = NumericV2ArchiveStore(tmp_path)
    story_id = "story_retention_rename"
    old_name = "旧名"
    new_name = "新名"
    original_id = "character_retention_original"
    successor_id = "character_retention_successor"
    legacy_archive_path = store._public_archive_path("legacy_retention_session")
    store._write(legacy_archive_path, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": "legacy_retention_session",
        "character_id": "",
        "catgirl_name": old_name,
        "pinned": False,
    })
    corrupt_path = store.public_archive_root / ("1" * 64 + ".json")
    corrupt_path.write_text("{", encoding="utf-8")

    store.set_public_archive_pinned(
        story_id=story_id,
        session_id="legacy_retention_session",
        character_id="",
        legacy_catgirl_name=old_name,
        pinned=True,
    )
    assert list(store.retention_pending_root.glob("*.json")) == []

    store.set_public_archive_pinned(
        story_id=story_id,
        session_id="legacy_retention_session",
        character_id=original_id,
        legacy_catgirl_name=old_name,
        pinned=True,
    )

    markers = list(store.retention_pending_root.glob("*.json"))
    assert len(markers) == 1
    marker = store._read(markers[0])
    assert marker["character_id"] == original_id
    assert marker["legacy_catgirl_name"] == old_name

    corrupt_path.unlink()
    store.update_character_binding(
        character_id=original_id,
        legacy_catgirl_name=old_name,
        catgirl_name=new_name,
    )
    migrated = store._read(legacy_archive_path)
    assert migrated["character_id"] == original_id
    assert migrated["catgirl_name"] == new_name

    successor_paths = []
    for index in range(6):
        session_id = f"successor_retention_{index}"
        path = store._public_archive_path(session_id)
        store._write(path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": story_id,
            "session_id": session_id,
            "character_id": successor_id,
            "catgirl_name": old_name,
            "revision": index,
            "updated_at": f"2026-12-19T00:{index:02d}:00+00:00",
            "pinned": False,
        })
        successor_paths.append(path)

    store._prune_public_archives_with_retry(
        story_id="story_retention_trigger",
        character_id="character_retention_trigger",
        legacy_catgirl_name="触发角色",
    )

    assert all(path.is_file() for path in successor_paths)
    assert legacy_archive_path.is_file()
    assert list(store.retention_pending_root.glob("*.json")) == []


def test_pin_stays_effective_when_retention_marker_cannot_be_written(tmp_path, monkeypatch):
    """A favorite is already durable; a retention marker failure must not report the pin as failed."""

    store = NumericV2ArchiveStore(tmp_path)
    story_id = "story_pin_marker_failure"
    character_id = "character_pin_marker_failure"
    session_id = "session_pin_marker_failure"
    path = store._public_archive_path(session_id)
    store._write(path, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "pinned": False,
    })
    # 扫描不完整时清理只能挂重试标记；让这次标记写入失败，模拟磁盘或权限故障。
    (store.public_archive_root / ("3" * 64 + ".json")).write_text("{", encoding="utf-8")

    def _fail(*_args, **_kwargs):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(store, "_mark_retention_pending", _fail)

    result = store.set_public_archive_pinned(
        story_id=story_id,
        session_id=session_id,
        character_id=character_id,
        legacy_catgirl_name="",
        pinned=True,
    )

    # 收藏已经落盘生效，接口必须如实回成功；清理留给后续任意清理补做。
    assert result["pinned"] is True
    assert store._read(path)["pinned"] is True


def test_retention_marker_write_failure_does_not_block_receipt_handoff(
    tmp_path,
    monkeypatch,
):
    """A durable publish must complete even when the retention retry marker cannot be written."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_retention_marker_failure",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_retention_marker_failure",
            session_id="session_retention_marker_failure",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = session(0)
    first_receipt = store.create_or_get(first)
    store.stage_public_archive(receipt=first_receipt, title="保留清理", session=first, ending=None)
    first_receipt = store.update(first_receipt, status="written")
    corrupt_path = store.public_archive_root / ("2" * 64 + ".json")
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{", encoding="utf-8")

    original_write = NumericV2ArchiveStore._write

    def fail_marker_write(path, value):
        if path.parent == store.retention_pending_root:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_write(path, value)

    monkeypatch.setattr(NumericV2ArchiveStore, "_write", staticmethod(fail_marker_write))

    # 可见副本已写入即发布完成；写不了保留重试标记只是维护降级，不能让暂存和旧回执继续挂住后继交接。
    assert store.commit_staged_public_archive(first_receipt).status == "complete"
    published = store._read(store._public_archive_path(first.session_id))
    assert published["revision"] == 0
    assert store._staged_archive_path(first_receipt["receipt_id"]).is_file() is False
    assert store.has_pending_public_archive(first_receipt) is False

    takeover = store.create_or_get(session(1))
    assert takeover["receipt_id"] != first_receipt["receipt_id"]
    assert store._read(store._session_path(first.session_id))["receipt_id"] == takeover["receipt_id"]


def test_numeric_superseded_written_receipt_does_not_overwrite_a_newer_cold_archive(tmp_path):
    """A resumed Session's newer written receipt owns the public archive; an old retry must not replace it."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_superseded_archive",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int, opening: str):
        return SimpleNamespace(
            story_package_id="story_superseded_archive",
            session_id="session_superseded_archive",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": opening},
            performance_history=(),
        )

    first = session(1, "旧版本开场。")
    first_receipt = store.create_or_get(first)
    store.stage_public_archive(
        receipt=first_receipt,
        title="替身档案",
        session=first,
        ending=None,
    )
    staged_path = store._staged_archive_path(first_receipt["receipt_id"])
    first_archive = store._read(staged_path)
    store.update(first_receipt, status="written")
    store.commit_staged_public_archive(first_receipt)
    second = session(2, "新版本开场。")
    second_receipt = store.create_or_get(second)
    store.stage_public_archive(
        receipt=second_receipt,
        title="替身档案",
        session=second,
        ending=None,
    )
    store.update(second_receipt, status="written")
    store.commit_staged_public_archive(second_receipt)
    public_path = store._public_archive_path(second.session_id)
    published = store._read(public_path)
    assert published["revision"] == 2
    assert "新版本开场" in published["opening"]["performance"]

    # Legacy leftover staged copies belong to the superseded receipt and must not overwrite the newer archive.
    store._write(staged_path, first_archive)
    result = store.commit_staged_public_archive(first_receipt)
    assert result.status == "superseded"
    assert result == 0
    assert staged_path.exists()
    assert store._read(public_path) == published


def test_a_superseded_written_receipt_is_not_reported_as_pending_publication(tmp_path):
    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_superseded_pending",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_superseded_pending",
            session_id="session_superseded_pending",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = session(1)
    first_receipt = store.create_or_get(first)
    store.stage_public_archive(receipt=first_receipt, title="旧档案", session=first, ending=None)
    first_receipt = store.update(first_receipt, status="written")
    assert store.has_pending_public_archive(first_receipt) is True
    store.commit_staged_public_archive(first_receipt)
    second = session(2)
    second_receipt = store.create_or_get(second)
    store.stage_public_archive(receipt=second_receipt, title="新档案", session=second, ending=None)
    second_receipt = store.update(second_receipt, status="written")
    store.commit_staged_public_archive(second_receipt)
    # A legacy leftover staged copy for the older receipt must not be reported or published.
    store._write(store._staged_archive_path(first_receipt["receipt_id"]), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": second.story_package_id,
        "session_id": second.session_id,
        "character_id": binding["character_id"],
        "revision": 1,
    })
    assert store.has_pending_public_archive(first_receipt) is False
    assert store.commit_staged_public_archive(first_receipt).status == "superseded"


def test_numeric_public_archive_detail_rejects_other_character(tmp_path):
    """Knowing a Session ID cannot grant cross-character access to full performance details."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_private_archive",
        session_id="session_private_archive",
        revision=0,
        catgirl_binding={
            "character_id": "character_archive_owner",
            "catgirl_name": "小葵",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    store.write_public_archive(title="归属测试", session=session, ending=None)

    with pytest.raises(
        NumericV2ArchiveError,
        match="numeric_public_archive_not_found",
    ):
        store.load_public_archive(
            story_id=session.story_package_id,
            session_id=session.session_id,
            character_id="character_archive_other",
            legacy_catgirl_name="其他猫娘",
        )


def test_numeric_receipt_gc_keeps_only_active_session_pointer(tmp_path):
    """Cold-start receipt GC retains only latest pointers for still-recoverable Sessions."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)

    def session(index: int):
        return SimpleNamespace(
            story_package_id="story_receipt_gc",
            session_id=f"receipt_session_{index}",
            revision=index,
            catgirl_binding={
                "character_id": "character_receipt_gc",
                "catgirl_name": "小葵",
            },
        )

    for index in range(3):
        store.create_or_get(session(index))

    result = store.cleanup_receipts({"receipt_session_2"})

    assert result == {"receipts_removed": 2, "pointers_removed": 2}
    assert len(list(store.root.glob("theater_end_*.json"))) == 1
    assert len(list(store.root.glob("session-*.json"))) == 1


def test_numeric_receipt_gc_keeps_written_staged_archive_when_session_file_is_gone(tmp_path):
    """Cold start must not delete a written receipt whose confirmed cold archive is only staged."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_gc_pending_publish",
        session_id="gc_pending_publish_session",
        revision=3,
        catgirl_binding={
            "character_id": "character_gc_pending",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(
        receipt=receipt,
        title="待发布",
        session=session,
        ending=None,
    )
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    assert store.has_staged_public_archive(receipt_id)
    assert not store._public_archive_path(session.session_id).is_file()

    # The Session file is missing (crash, or a startup audit that dropped it). The written
    # receipt still owns the only copy of the confirmed archive, so cleanup keeps the pointer,
    # the receipt and the staged copy instead of dropping a performance already reported saved.
    assert store.cleanup_receipts(set()) == {"receipts_removed": 0, "pointers_removed": 0}
    assert store.load(receipt_id) is not None
    assert store.has_staged_public_archive(receipt_id)
    assert store.load_for_session(session.session_id) is not None

    # Publishing clears the staged copy, and the next cold start then drops the orphan.
    assert store.commit_staged_public_archive(receipt).status == "complete"
    assert store._public_archive_path(session.session_id).is_file()
    assert not store.has_staged_public_archive(receipt_id)
    assert store.cleanup_receipts(set()) == {"receipts_removed": 1, "pointers_removed": 1}
    assert store.load(receipt_id) is None


def test_numeric_receipt_gc_keeps_staged_archive_when_the_pointer_is_lost(tmp_path):
    """A written staged archive survives when both the Session file and its pointer are gone."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_gc_lost_pointer",
        session_id="gc_lost_pointer_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_gc_lost_pointer",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(
        receipt=receipt,
        title="待发布",
        session=session,
        ending=None,
    )
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    # A crash between the receipt write and the pointer watermark leaves no pointer behind,
    # and the Session file itself is gone too: the receipt loop must still keep both files.
    next(store.root.glob("session-*.json")).unlink()

    assert store.cleanup_receipts(set()) == {"receipts_removed": 0, "pointers_removed": 0}
    assert store.load(receipt_id) is not None
    assert store.has_staged_public_archive(receipt_id)


def test_numeric_receipt_rebuild_adopts_a_written_receipt_after_the_pointer_is_lost(tmp_path):
    """Reading an ended Session without its pointer must continue the written receipt, not reopen save/skip."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_rebuild_written",
        session_id="rebuild_written_session",
        revision=2,
        catgirl_binding={
            "character_id": "character_rebuild_written",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(
        receipt=receipt,
        title="待发布",
        session=session,
        ending=None,
    )
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    next(store.root.glob("session-*.json")).unlink()

    # The pointer is gone but the receipt and its staged cold archive remain: rebuilding it as
    # pending would offer save/skip again, and skip would retract the remembered performance.
    rebuilt = store.create_or_get(session)

    assert rebuilt["receipt_id"] == receipt_id
    assert rebuilt["status"] == "written"
    assert store.load(receipt_id)["status"] == "written"
    assert store.has_pending_public_archive(rebuilt) is True
    assert store._read(store._session_path(session.session_id)) == {
        "receipt_id": receipt_id,
        "archived_through_revision": 2,
    }
    # A second read is idempotent, and publishing then clears the staged copy as usual.
    assert store.create_or_get(session)["status"] == "written"
    assert store.commit_staged_public_archive(rebuilt).status == "complete"
    assert store.has_pending_public_archive(store.create_or_get(session)) is False


def test_numeric_receipt_rebuild_replaces_an_unreadable_detached_receipt(tmp_path):
    """A corrupt receipt must not fail every read of an ended Session whose pointer was lost."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_rebuild_corrupt",
        session_id="rebuild_corrupt_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_rebuild_corrupt",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    # Half a receipt (manual edit, or a copy made outside the atomic writer) and no pointer:
    # adoption cannot read it, and raising here would keep /session/active broken until the
    # file is removed by hand. It must fall back to the pre-adoption behaviour instead.
    receipt_path.write_text("{", encoding="utf-8")
    next(store.root.glob("session-*.json")).unlink()

    rebuilt = store.create_or_get(session)

    assert rebuilt["receipt_id"] == receipt_id
    assert rebuilt["status"] == "pending"
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["status"] == "pending"
    assert store._read(store._session_path(session.session_id)) == {
        "receipt_id": receipt_id,
        "archived_through_revision": -1,
    }
    # The rewritten receipt is readable again, so the Session stays readable afterwards.
    assert store.create_or_get(session)["status"] == "pending"


def test_numeric_receipt_rebuild_keeps_an_unreadable_detached_receipt_when_io_fails(
    tmp_path,
    monkeypatch,
):
    """A temporarily unreadable receipt still aborts the rebuild instead of being overwritten."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_rebuild_locked",
        session_id="rebuild_locked_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_rebuild_locked",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    receipt_path = store._receipt_path(str(receipt["receipt_id"]))
    receipt_path.write_text('{"schema": "locked"}', encoding="utf-8")
    next(store.root.glob("session-*.json")).unlink()
    path_type = type(receipt_path)
    original_read_text = path_type.read_text

    def transient_read(path, *args, **kwargs):
        if path == receipt_path:
            raise PermissionError("temporary receipt failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", transient_read)

    # A locked file may still hold a valid written receipt and its staged archive, so the
    # rebuild must not replace it with a fresh pending one.
    with pytest.raises(NumericV2ArchiveError, match="numeric_end_receipt_read_failed"):
        store.create_or_get(session)

    # Checked through bytes: the patched reader refuses this path on purpose.
    assert receipt_path.read_bytes() == b'{"schema": "locked"}'
    assert not store._session_path(session.session_id).exists()


def test_numeric_receipt_rebuild_keeps_a_published_written_receipt_written(tmp_path):
    """A written receipt whose archive already published stays written when only the pointer is lost."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_rebuild_published",
        session_id="rebuild_published_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_rebuild_published",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="已发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    assert store.commit_staged_public_archive(receipt).status == "complete"
    next(store.root.glob("session-*.json")).unlink()

    rebuilt = store.create_or_get(session)

    assert rebuilt["status"] == "written"
    assert store.has_pending_public_archive(rebuilt) is False
    assert store._read(store._session_path(session.session_id))["archived_through_revision"] == 1


def test_numeric_successor_receipt_publishes_a_staged_written_version_after_pointer_loss(tmp_path):
    """Continuing a Session must publish a confirmed-but-staged version before the successor takes the pointer."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_chain",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_chain",
            session_id="successor_chain_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    store.commit_staged_public_archive(first)

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    second_id = str(second["receipt_id"])
    # Publication failed and the pointer was lost on its own: the staged copy is the only cold copy.
    next(store.root.glob("session-*.json")).unlink()

    third = store.create_or_get(session(3))

    public_path = store._public_archive_path("successor_chain_session")
    published = store._read(public_path)
    assert published["revision"] == 2
    assert any("第2幕内容" in turn["performance"] for turn in published["turns"])
    assert not store.has_staged_public_archive(second_id)
    assert store.has_pending_public_archive(second) is False
    # The successor still owns the pointer, and the now-redundant older receipt is collected.
    pointer = store._read(store._session_path("successor_chain_session"))
    assert pointer["receipt_id"] == third["receipt_id"]
    # Revision 2 reached memory when it was published just now: the lost pointer must not make the
    # successor claim that range again, or the next save re-archives an already recorded performance.
    assert pointer["archived_through_revision"] == 2
    assert third["archive_from_revision"] == 3
    assert third["archive_through_revision"] == 3
    assert third["include_opening"] is False
    assert store.cleanup_receipts({"successor_chain_session"})["receipts_removed"] == 1
    assert store.load(second_id) is None
    assert store._read(public_path)["revision"] == 2


def test_numeric_successor_receipt_recovers_the_watermark_from_a_published_version_after_pointer_loss(tmp_path):
    """A version that already published still counts as archived when the Session pointer is lost."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_published",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_published",
            session_id="successor_published_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    assert store.commit_staged_public_archive(first).status == "complete"

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    # Published normally: the staged copy is consumed, so nothing but the receipt and the cold
    # archive still record that revision 2 reached memory.
    assert store.commit_staged_public_archive(second).status == "complete"
    assert store.has_staged_public_archive(str(second["receipt_id"])) is False
    next(store.root.glob("session-*.json")).unlink()

    third = store.create_or_get(session(3))

    assert third["status"] == "pending"
    assert third["archive_from_revision"] == 3
    assert third["archive_through_revision"] == 3
    assert third["include_opening"] is False
    pointer = store._read(store._session_path("successor_published_session"))
    assert pointer["receipt_id"] == third["receipt_id"]
    assert pointer["archived_through_revision"] == 2


def test_numeric_successor_receipt_recovers_the_watermark_from_the_cold_archive_after_pointer_loss(tmp_path):
    """Cleanup may reclaim the receipt too; the published cold archive still names the watermark."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_cold_only",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_cold_only",
            session_id="successor_cold_only_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    assert store.commit_staged_public_archive(first).status == "complete"

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    assert store.commit_staged_public_archive(second).status == "complete"
    # Pointer lost and cleanup reclaimed the newest receipt: only the version-1 receipt and the
    # version-2 cold archive are left, so the cold archive alone has to carry revision 2.
    next(store.root.glob("session-*.json")).unlink()
    store._receipt_path(str(second["receipt_id"])).unlink()

    third = store.create_or_get(session(3))

    assert third["archive_from_revision"] == 3
    assert third["include_opening"] is False
    assert store._read(store._session_path("successor_cold_only_session"))["archived_through_revision"] == 2
    assert store._read(store._public_archive_path("successor_cold_only_session"))["revision"] == 2


def test_numeric_successor_receipt_ignores_another_characters_published_version_after_pointer_loss(tmp_path):
    """Another character's written receipt of the same Session must not advance this receipt's range."""

    store = NumericV2ArchiveStore(tmp_path)

    def session(revision: int, character_id: str):
        return SimpleNamespace(
            story_package_id="story_successor_other_cast",
            session_id="successor_other_cast_session",
            revision=revision,
            catgirl_binding={"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"},
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    foreign = store.create_or_get(session(2, "character_successor_other_cast_b"))
    store.stage_public_archive(
        receipt=foreign, title="别的角色", session=session(2, "character_successor_other_cast_b"), ending=None,
    )
    foreign = store.update(foreign, status="written")
    assert store.commit_staged_public_archive(foreign).status == "complete"
    next(store.root.glob("session-*.json")).unlink()

    own = store.create_or_get(session(3, "character_successor_other_cast_a"))

    # The other character's version is not this character's memory: the range still starts at 1,
    # but its cold archive must not be credited either.
    assert own["archive_from_revision"] == 1
    assert own["include_opening"] is True
    assert store._read(store._session_path("successor_other_cast_session"))["archived_through_revision"] == -1


def test_numeric_successor_receipt_ignores_a_cold_archive_written_for_another_performance(tmp_path):
    """A pre-upgrade restart may publish a newer Session under the same id; that revision is not this performance's memory."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "successor_foreign_performance"
    character_id = "character_successor_foreign_performance"
    binding = {"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(revision: int, opening_performed_at: str):
        return SimpleNamespace(
            story_package_id="story_successor_foreign_performance",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store._write(store._receipt_path("theater_end_" + "5" * 40), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": "theater_end_" + "5" * 40,
        "story_id": "story_successor_foreign_performance",
        "session_id": session_id,
        "revision": 1,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "status": "written",
        "archive_through_revision": 1,
    })
    # The parked cold archive belongs to another performance that reused this id: its opening clock
    # differs, so its revision never entered memory for this performance.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_successor_foreign_performance",
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "revision": 2,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    successor = store.create_or_get(session(2, "2026-12-20T00:00:00+00:00"))

    assert successor["archive_from_revision"] == 2
    assert successor["include_opening"] is False
    assert store._read(store._session_path(session_id))["archived_through_revision"] == 1


def test_numeric_successor_receipt_aborts_when_the_published_version_cannot_be_scanned(tmp_path, monkeypatch):
    """A transient listing failure must not be read as "nothing was published" and reset the watermark."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_scan_failure",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_scan_failure",
            session_id="successor_scan_failure_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store.root.mkdir(parents=True, exist_ok=True)
    real_scandir = os.scandir

    def guarded_scandir(path="."):
        if Path(path) == store.root:
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr("services.theater.numeric_v2_archive.os.scandir", guarded_scandir)

    with pytest.raises(NumericV2ArchiveError) as excinfo:
        store.create_or_get(session(2))

    assert str(excinfo.value) == "numeric_end_receipt_read_failed"
    # Aborting must leave no pointer behind: a persisted -1 would make the next save claim the
    # already archived range again.
    assert store._session_path("successor_scan_failure_session").exists() is False


def test_numeric_successor_receipt_aborts_when_the_cold_archive_cannot_be_read(tmp_path, monkeypatch):
    """An unreadable cold archive is not "no archive": only corrupt content may be skipped."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_cold_failure",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_cold_failure",
            session_id="successor_cold_failure_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store._write(store._public_archive_path("successor_cold_failure_session"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_successor_cold_failure",
        "session_id": "successor_cold_failure_session",
        "character_id": binding["character_id"],
        "catgirl_name": "小葵",
        "revision": 1,
        "opening": {"performed_at": ""},
        "turns": [],
    })
    original_read = NumericV2ArchiveStore._read

    def flaky_read(path):
        if Path(path).name == store._public_archive_path("successor_cold_failure_session").name:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("locked")
        return original_read(path)

    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(flaky_read))

    with pytest.raises(NumericV2ArchiveError) as excinfo:
        store.create_or_get(session(1))

    assert str(excinfo.value) == "numeric_end_receipt_read_failed"
    assert store._session_path("successor_cold_failure_session").exists() is False


def test_start_refuses_a_session_id_that_already_owns_a_cold_archive(tmp_path, monkeypatch):
    """A reused Session id must not open a new performance on another performance's archived range."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    reused = "reused_cold_archive_session"
    store._write(store._public_archive_path(reused), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "numeric_v2_contract",
        "session_id": reused,
        "character_id": "character_" + "1" * 32,
        "catgirl_name": "小葵",
        "revision": 1,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    with _client(tmp_path, monkeypatch) as client:
        started = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract",
            "session_id": reused,
        })

        assert started.status_code == 409, started.text
        assert started.json()["reason"] == "numeric_session_id_already_archived"
        # Nothing of this opening may land: the id still names the archived performance.
        assert store.has_public_archive(reused) is True
        assert list((tmp_path / "theater" / "numeric_v2").glob("sessions/*.json")) == []


def test_start_still_resumes_a_session_that_already_owns_a_cold_archive(tmp_path, monkeypatch):
    """Resuming the stored performance wins over the reused-id guard: a paused or ended Session keeps its id."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "resume_with_cold_archive"}

    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        assert client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).status_code == 200
        # A pause backfill leaves a cold archive behind while its Session is still the stored one.
        store._write(store._public_archive_path(scope["session_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": "character_" + "3" * 32,
            "catgirl_name": "小葵",
            "revision": 0,
            "opening": {"performed_at": "2026-12-20T00:00:00+00:00"},
            "turns": [],
        })

        resumed = client.post("/api/theater-numeric/session/start", json=scope)

        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["resumed"] is True


def test_session_end_reports_a_retryable_status_when_the_receipt_store_cannot_be_read(tmp_path, monkeypatch):
    """The ending is durable; an unreadable receipt store answers 503 so the page can retry."""

    scope = {"story_id": "numeric_v2_contract", "session_id": "end_receipt_read_failure"}

    def failing_create_or_get(self, session):
        raise NumericV2ArchiveError("numeric_end_receipt_read_failed")

    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        monkeypatch.setattr(NumericV2ArchiveStore, "create_or_get", failing_create_or_get)
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })

        assert ended.status_code == 503, ended.text
        assert ended.json()["reason"] == "numeric_end_receipt_read_failed"


def test_retention_prune_keeps_the_backlog_when_one_archive_cannot_be_deleted(tmp_path, monkeypatch):
    """One undeletable archive must keep a retry marker instead of aborting the whole pruning pass."""

    store = NumericV2ArchiveStore(tmp_path)
    character_id = "character_" + "2" * 32
    story_id = "story_retention_locked_archive"
    for index in range(6):
        store._write(store._public_archive_path("retention_locked_%d" % index), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": story_id,
            "session_id": "retention_locked_%d" % index,
            "character_id": character_id,
            "catgirl_name": "小葵",
            "revision": 1,
            "episode_status": "paused",
            "updated_at": "2026-12-20T00:00:0%d+00:00" % index,
            "turns": [],
        })
    locked = store._public_archive_path("retention_locked_0")
    original_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self == locked:
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    removed = store._prune_public_archives_with_retry(story_id=story_id, character_id=character_id)

    assert removed.scan_complete is False
    assert locked.exists() is True
    assert store.retention_pending_paths_for_character(character_id) != []

    monkeypatch.undo()
    retried = store._prune_public_archives_with_retry(story_id=story_id, character_id=character_id)

    assert retried.scan_complete is True
    assert locked.exists() is False
    assert store.retention_pending_paths_for_character(character_id) == []


def test_numeric_successor_receipt_restores_the_watermark_before_consuming_the_staged_copy(tmp_path, monkeypatch):
    """If writing the successor receipt fails, the retry must not re-archive the version just published."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_write_failure",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_write_failure",
            session_id="successor_write_failure_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    store.commit_staged_public_archive(first)

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    # The publication failed and the pointer was lost on its own.
    next(store.root.glob("session-*.json")).unlink()

    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    original_write = NumericV2ArchiveStore._write
    state = {"published": 0, "armed": False, "failed": False}

    def counting_commit(self, receipt, **kwargs):
        result = original_commit(self, receipt, **kwargs)
        if state["armed"]:
            state["published"] += 1
        return result

    def failing_write(path, value):
        payload = value if isinstance(value, dict) else {}
        if (
            state["armed"] and state["published"] and not state["failed"]
            and "archive_from_revision" in payload
        ):
            # The staged copy is already published; only the successor receipt cannot be written.
            state["failed"] = True
            raise OSError("disk full")
        return original_write(path, value)

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", counting_commit)
    monkeypatch.setattr(NumericV2ArchiveStore, "_write", staticmethod(failing_write))

    state["armed"] = True
    with pytest.raises(OSError):
        store.create_or_get(session(3))

    # The recovered watermark is durable before the staged copy is consumed: the retry starts after it.
    pointer = store._read(store._session_path("successor_write_failure_session"))
    assert pointer["archived_through_revision"] == 2
    state["armed"] = False
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", original_commit)
    monkeypatch.setattr(NumericV2ArchiveStore, "_write", staticmethod(original_write))

    third = store.create_or_get(session(3))

    assert third["archive_from_revision"] == 3
    assert third["include_opening"] is False
    # The staged copy really was consumed by the failed attempt, so only the watermark protects it.
    assert store.has_staged_public_archive(str(second["receipt_id"])) is False
    published = store._read(store._public_archive_path("successor_write_failure_session"))
    assert published["revision"] == 2


def test_numeric_receipt_gc_keeps_a_staged_written_version_newer_than_the_public_archive(
    tmp_path, monkeypatch,
):
    """When publishing before successor takeover fails, cleanup must keep the only copy of that version."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_successor_chain_retry",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_chain_retry",
            session_id="successor_chain_retry_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    store.commit_staged_public_archive(first)

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    second_id = str(second["receipt_id"])
    next(store.root.glob("session-*.json")).unlink()

    original_commit = NumericV2ArchiveStore.commit_staged_public_archive

    def failing_commit(self, receipt, **kwargs):
        if str(receipt.get("receipt_id") or "") == second_id:
            raise NumericV2ArchiveError("numeric_public_archive_stage_missing")
        return original_commit(self, receipt, **kwargs)

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", failing_commit)

    third = store.create_or_get(session(3))

    # The successor may not take the pointer: handing it over would strand the only cold copy of
    # version 2 behind a non-owner retry that can only report `superseded`.
    assert third["receipt_id"] == second_id
    assert third["status"] == "written"
    assert store.has_staged_public_archive(second_id) is True
    assert store.has_pending_public_archive(second) is True
    assert store._read(store._session_path("successor_chain_retry_session"))["receipt_id"] == second_id
    # Cold-start cleanup sees a visible archive, but it is older than this receipt's version.
    assert store.cleanup_receipts({"successor_chain_retry_session"}) == {
        "receipts_removed": 0,
        "pointers_removed": 0,
    }
    assert store.load(second_id) is not None
    assert store.has_staged_public_archive(second_id) is True

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", original_commit)
    # Once publication works again, the successor publishes the older confirmed version and only
    # then takes the pointer; a retry of version 2 alone is enough to restore the cold archive.
    third = store.create_or_get(session(3))
    assert store._read(store._public_archive_path("successor_chain_retry_session"))["revision"] == 2
    assert store._read(store._session_path("successor_chain_retry_session"))["receipt_id"] == third["receipt_id"]
    assert not store.has_staged_public_archive(second_id)
    assert store.load(second_id) is None


def test_numeric_pointer_recovery_keeps_a_staged_version_while_a_forget_is_pending(tmp_path):
    """Publishing past an interrupted forget would leave a cold archive the forget never deletes."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_pending_forget",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_pending_forget",
            session_id="pending_forget_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    first_id = str(first["receipt_id"])
    next(store.root.glob("session-*.json")).unlink()
    store.prepare_forget(
        story_id="story_pending_forget",
        character_id=binding["character_id"],
        legacy_catgirl_name="小葵",
    )

    store.create_or_get(session(2))

    assert not store._public_archive_path("pending_forget_session").exists()
    assert store.has_staged_public_archive(first_id) is True
    assert store.load(first_id) is not None


def test_numeric_pointer_recovery_skips_a_receipt_with_an_unparseable_version(tmp_path):
    """A corrupt revision must keep its files and not abort pointer recovery."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_corrupt_revision",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_corrupt_revision",
            session_id="corrupt_revision_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    first_id = str(first["receipt_id"])
    corrupted = dict(store.load(first_id))
    corrupted["archive_through_revision"] = "abc"
    store._write(store._receipt_path(first_id), corrupted)
    next(store.root.glob("session-*.json")).unlink()

    successor = store.create_or_get(session(2))

    assert successor["status"] == "pending"
    assert store.has_staged_public_archive(first_id) is True
    assert store.load(first_id)["archive_through_revision"] == "abc"
    assert not store._public_archive_path("corrupt_revision_session").exists()


def test_numeric_pointer_takeover_keeps_the_staged_version_while_a_forget_is_pending(tmp_path):
    """Taking the pointer over a still-staged written receipt must also respect a pending forget."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_takeover_forget",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_takeover_forget",
            session_id="takeover_forget_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    first_id = str(first["receipt_id"])
    store.prepare_forget(
        story_id="story_takeover_forget",
        character_id=binding["character_id"],
        legacy_catgirl_name="小葵",
    )

    successor = store.create_or_get(session(2))

    assert successor["status"] == "pending"
    assert not store._public_archive_path("takeover_forget_session").exists()
    assert store.has_staged_public_archive(first_id) is True
    assert store.load(first_id) is not None


def test_numeric_non_pointed_publish_reports_not_pointed_until_the_archive_covers_it(tmp_path):
    """A pointer owned elsewhere does not prove the visible archive holds the older version."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_not_pointed",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_not_pointed",
            session_id="not_pointed_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    first_id = str(first["receipt_id"])
    # A resumed Session already produced a newer receipt and took the pointer, while this written
    # receipt kept its staged copy for compatibility.
    store._write(store._session_path("not_pointed_session"), {
        "receipt_id": "theater_end_newer_receipt",
        "archived_through_revision": -1,
    })
    assert store.has_staged_public_archive(first_id) is True

    # The pointer belongs to the newer receipt and the visible archive is older: this is not the
    # `superseded` case, and the staged copy has to stay publishable.
    assert store.commit_staged_public_archive(first).status == "not_pointed"
    assert store.has_staged_public_archive(first_id) is True
    assert not store._public_archive_path("not_pointed_session").exists()

    # Once the receipt is explicitly allowed to publish, its version reaches the visible archive.
    assert store.commit_staged_public_archive(first, allow_non_pointed=True).status == "complete"
    assert store._read(store._public_archive_path("not_pointed_session"))["revision"] == 1

    # With the version covered, a later non-pointed retry is only redundant.
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    assert store.commit_staged_public_archive(first).status == "superseded"


def test_numeric_late_retry_of_an_older_version_does_not_rewrite_the_public_archive(
    tmp_path, monkeypatch,
):
    """A stale written receipt must never roll the visible cold archive back to its older version."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": "character_stale_retry",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_stale_retry",
            session_id="stale_retry_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    store.commit_staged_public_archive(first)

    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    second_id = str(second["receipt_id"])
    # The second version's publication fails and its pointer is lost on its own: the staged copy
    # is the only cold copy of that version, and nothing publishes it yet.
    next(store.root.glob("session-*.json")).unlink()

    original_commit = NumericV2ArchiveStore.commit_staged_public_archive

    def failing_commit(self, receipt, **kwargs):
        if str(receipt.get("receipt_id") or "") == second_id:
            raise NumericV2ArchiveError("numeric_public_archive_stage_missing")
        return original_commit(self, receipt, **kwargs)

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", failing_commit)
    retained = store.create_or_get(session(3))
    # A failed publication may not hand the pointer to a successor: the retained receipt keeps
    # the only cold copy of version 2 reachable through its own retry.
    assert retained["receipt_id"] == second_id
    assert store.has_staged_public_archive(second_id) is True
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", original_commit)

    third = store.create_or_get(session(3))
    third_staged = store.update(third, status="writing")
    store.stage_public_archive(receipt=third_staged, title="第三版", session=session(3), ending=None)
    third_staged = store.update(third_staged, status="written")
    assert store.commit_staged_public_archive(third_staged).status == "complete"
    public_path = store._public_archive_path("stale_retry_session")
    assert store._read(public_path)["revision"] == 3
    # The pointer is lost again while a duplicate staged copy of version 2 resurfaces.
    next(store.root.glob("session-*.json")).unlink()
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)

    # The visible archive already contains every turn of version 2, so the late retry only
    # discards the redundant staged copy instead of republishing the older version over it.
    assert store.has_pending_public_archive(second) is False
    assert store.commit_staged_public_archive(second).status == "superseded"
    published = store._read(public_path)
    assert published["revision"] == 3
    assert any("第3幕内容" in turn["performance"] for turn in published["turns"])
    assert not store.has_staged_public_archive(second_id)


def test_numeric_session_survives_current_catgirl_rename(tmp_path, monkeypatch):
    """Character renaming changes display names only, preserving progress for the same character_id."""  # noqa: DOCSTRING_CJK

    class _RenamableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "改名前"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    self.current_name: {
                        "昵称": self.current_name,
                        "人格": "安静而认真。",
                        "_reserved": {"character_id": "character_" + "1" * 32},
                    },
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _RenamableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, manager)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "rename_session"},
        )
        assert started.status_code == 200

        manager.current_name = "改名后"
        restored = client.get(
            "/api/theater-numeric/session/active",
            params={"story_id": "numeric_v2_contract"},
        )
        resumed = client.post(
            "/api/theater-numeric/session/start",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "rename_session_duplicate_start",
            },
        )

    assert restored.status_code == 200
    assert restored.json()["session"]["session_id"] == "rename_session"
    assert resumed.status_code == 200
    assert resumed.json()["resumed"] is True
    assert resumed.json()["session"]["session_id"] == "rename_session"


def test_numeric_turn_preserves_catgirl_rename_during_model_wait(tmp_path, monkeypatch):
    """Same-character renaming during model waits survives this turn's commit, never overwritten by stale candidates."""  # noqa: DOCSTRING_CJK

    class _RenamableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.current_name = "改名前"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": self.current_name,
                "猫娘": {
                    self.current_name: {
                        "昵称": self.current_name,
                        "人格": "安静而认真。",
                        "_reserved": {"character_id": "character_" + "1" * 32},
                    },
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _RenamableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, manager)
    commit_lock_states = []
    original_commit = numeric_theater_router.NumericV2Runtime.commit_turn

    async def rename_during_actor(*args, **kwargs):
        manager.current_name = "改名后"
        return _performance("我在听。")

    async def record_commit_lock(self, *args, **kwargs):
        commit_lock_states.append(
            numeric_theater_router.character_config_mutation_lock.locked()
        )
        return await original_commit(self, *args, **kwargs)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_turn",
        rename_during_actor,
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2Runtime,
        "commit_turn",
        record_commit_lock,
    )
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "rename_mid_turn"},
        )
        assert started.status_code == 200

        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "rename_mid_turn",
                "client_turn_id": "rename_mid_turn_1",
                "base_revision": 0,
                "message": "继续说吧。",
            },
        )

    assert submitted.status_code == 200
    session_path = (
        tmp_path
        / "theater"
        / "numeric_v2"
        / "sessions"
        / "rename_mid_turn.json"
    )
    persisted = json.loads(session_path.read_text(encoding="utf-8"))
    assert persisted["session"]["catgirl_binding"]["catgirl_name"] == "改名后"
    assert commit_lock_states == [True]


def test_numeric_turn_rejects_profile_edit_during_actor_wait(tmp_path, monkeypatch):
    """Actor generation with an old persona cannot mislabel newer same-name character data as this turn's version."""  # noqa: DOCSTRING_CJK

    class _EditableConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.personality = "安静而认真。"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": "测试猫娘",
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", self.personality),
                },
                "主人": {"昵称": "哥哥"},
            }

    manager = _EditableConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, manager)
    captured = {}

    async def edit_during_actor(*args, **kwargs):
        captured["character_profile"] = kwargs.get("character_profile")
        manager.personality = "编辑后变得活泼而坦率。"
        return _performance("这句旧人格输出不能提交。")

    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "profile_mid_turn"},
        )
        assert started.status_code == 200
        monkeypatch.setattr(
            numeric_theater_router.NumericV2Actor,
            "generate_turn",
            edit_during_actor,
        )
        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "profile_mid_turn",
                "client_turn_id": "profile_mid_turn_1",
                "base_revision": 0,
                "message": "继续说吧。",
            },
        )
        restored = client.get(
            "/api/theater-numeric/session/profile_mid_turn",
            params={"story_id": "numeric_v2_contract"},
        )

    assert "character_profile" in captured
    assert submitted.status_code == 409
    assert submitted.json()["reason"] == "catgirl_profile_changed_requires_retry"
    assert restored.status_code == 200
    assert restored.json()["session"]["revision"] == 0


def test_numeric_turn_preserves_player_address_fact_during_model_wait(
    tmp_path,
    monkeypatch,
):
    """This turn's address facts freeze after generation; concurrent config changes cannot break Ledger replay."""  # noqa: DOCSTRING_CJK

    class _MutableAddressConfigManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.player_address = "你"

        def load_characters(self, *, require_authoritative=False) -> dict:
            return {
                "当前猫娘": "测试猫娘",
                "猫娘": {
                    "测试猫娘": _catgirl_profile("测试猫娘", "安静而认真。"),
                },
                "主人": {"昵称": self.player_address},
            }

    manager = _MutableAddressConfigManager(tmp_path)
    client = _client(
        tmp_path,
        monkeypatch,
        manager,
        player_address_known=False,
    )

    async def change_address_during_actor(*args, **kwargs):
        manager.player_address = "哥哥"
        return _performance("我在听。")

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_turn",
        change_address_during_actor,
    )
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "address_mid_turn"},
        )
        assert started.status_code == 200

        submitted = client.post(
            "/api/theater-numeric/session/input",
            json={
                "story_id": "numeric_v2_contract",
                "session_id": "address_mid_turn",
                "client_turn_id": "address_mid_turn_1",
                "base_revision": 0,
                "message": "哥哥，我们继续吧。",
            },
        )
        restored = client.get(
            "/api/theater-numeric/session/address_mid_turn",
            params={"story_id": "numeric_v2_contract"},
        )

    assert submitted.status_code == 200
    assert restored.status_code == 200
    assert restored.json()["session"]["player_address_known"] is False
    session_path = (
        tmp_path
        / "theater"
        / "numeric_v2"
        / "sessions"
        / "address_mid_turn.json"
    )
    persisted = json.loads(session_path.read_text(encoding="utf-8"))
    assert persisted["session"]["catgirl_binding"]["player_address"] == "你"


def test_numeric_v2_review_fallback_replay_and_next_turn_keep_same_history(tmp_path, monkeypatch):
    """Commit fallback prose through HTTP; retries neither rescore nor recall the model, and next-turn Actor and evaluator see the final draft."""
    client = _client(tmp_path, monkeypatch)
    calls = {"actor": 0, "review": 0, "evaluator": 0}
    last_reply = "（指向窗外）雨已经停了，我们可以继续聊天。"

    async def evaluate(*args, **kwargs):
        calls["evaluator"] += 1
        if kwargs["session"].revision == 1:
            assert kwargs["session"].performance_history[-1]["performance"] == last_reply
        return NumericV2EvaluationResult(
            (MetricChangeV2("trust", 2, "玩家兑现承诺", "我把毛巾递给你。"),), False)

    async def generate(*args, **kwargs):
        calls["actor"] += 1
        if kwargs["session"].revision == 1:
            assert kwargs["session"].performance_history[-1]["performance"] == last_reply
            return {"performance": "（望着窗外）对，刚才雨停了。", "suggested_inputs": []}
        return {"performance": last_reply if calls["actor"] == 2 else "这一版会被改写。", "suggested_inputs": []}

    async def review(*args, **kwargs):
        calls["review"] += 1
        # Precisely simulate persistent false rejection in turn one and normal turn two, never substituting random samples for flow coverage.
        bad = kwargs["message"] == "我把毛巾递给你。"
        return NumericV2TransitionOfferReview(False, False, ("author_boundary",) if bad else (), (),
                                             "待修正的语义问题。" if bad else "")

    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "evaluate", evaluate)
    monkeypatch.setattr(numeric_theater_router.NumericV2MetricEvaluator, "validate_transition_offer", review)
    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", generate)
    body = dict(story_id="numeric_v2_contract", session_id="fallback_replay", client_turn_id="first",
                base_revision=0, message="我把毛巾递给你。")
    path = tmp_path / "theater/numeric_v2/sessions/fallback_replay.json"
    with client:
        assert client.post("/api/theater-numeric/session/start", json={
            "story_id": body["story_id"], "session_id": body["session_id"]}).status_code == 200
        initial = json.loads(path.read_text(encoding="utf-8"))
        submitted = client.post("/api/theater-numeric/session/input", json=body)
        assert submitted.status_code == 200
        assert submitted.json()["performance"]["performance"] == last_reply
        committed = path.read_bytes()
        stored = json.loads(committed)
        assert stored["session"]["metrics"]["trust"] == initial["session"]["metrics"]["trust"] + 2
        assert len(stored["ledger_events"]) == 1
        assert calls == {"actor": 2, "review": 3, "evaluator": 1}
        replay = client.post("/api/theater-numeric/session/input", json=body)
        assert replay.status_code == 200 and replay.json()["idempotent_replay"]
        assert replay.json()["session"] == submitted.json()["session"]
        # Background ledger settlement may update derived narrative fields while
        # an idempotent HTTP replay must not advance or change delivered history.
        replayed_store = json.loads(path.read_bytes())
        assert [
            {key: value for key, value in event.items() if key not in {"narrative_record", "narrative_pending"}}
            for event in replayed_store["ledger_events"]
        ] == [
            {key: value for key, value in event.items() if key not in {"narrative_record", "narrative_pending"}}
            for event in stored["ledger_events"]
        ]
        assert {
            key: value for key, value in replayed_store["session"].items()
            if key not in {"narrative_state", "performance_history"}
        } == {
            key: value for key, value in stored["session"].items()
            if key not in {"narrative_state", "performance_history"}
        }
        assert [
            {key: value for key, value in item.items() if key != "narrative_record"}
            for item in replayed_store["session"]["performance_history"]
        ] == [
            {key: value for key, value in item.items() if key != "narrative_record"}
            for item in stored["session"]["performance_history"]
        ]
        assert calls == {"actor": 2, "review": 3, "evaluator": 1}
        resumed = client.get("/api/theater-numeric/session/fallback_replay", params={"story_id": body["story_id"]})
        assert resumed.json()["session"] == submitted.json()["session"]
        following = client.post("/api/theater-numeric/session/input", json={
            **body, "client_turn_id": "second", "base_revision": 1, "message": "你刚才说雨停了？"})
        assert following.status_code == 200
        assert following.json()["session"]["revision"] == 2
        assert calls == {"actor": 3, "review": 4, "evaluator": 2}


@pytest.mark.asyncio
async def test_final_storage_mutation_rejects_changed_root(tmp_path):
    from services.theater.numeric_v2_storage_transaction import run_storage_mutation
    manager = _ConfigManager(tmp_path / "old")
    transaction = numeric_theater_router._numeric_write_transaction(manager, manager.app_docs_dir / "theater")
    manager.app_docs_dir = tmp_path / "new"
    target = tmp_path / "old" / "theater" / "late.json"
    with pytest.raises(numeric_theater_router.NumericV2StoreRevisionConflictError, match="numeric_storage_root_changed"):
        await run_storage_mutation(transaction, target.write_text, "must not be saved")
    assert not target.exists()


@pytest.mark.asyncio
async def test_final_storage_mutation_holds_cloud_lock_and_waits_on_cancel(tmp_path):
    from contextlib import contextmanager
    import threading
    from services.theater.numeric_v2_storage_transaction import run_storage_mutation
    from utils.cloudsave_runtime import fence

    manager = _ConfigManager(tmp_path)
    transaction = numeric_theater_router._numeric_write_transaction(manager, tmp_path / "theater")
    entered, release = threading.Event(), threading.Event()
    events = []

    @contextmanager
    def tracked_transaction():
        with transaction():
            assert fence._process_holds_cloud_apply_lock()
            events.append("locked")
            try:
                yield
            finally:
                events.append("finished")

    def save():
        entered.set()
        assert release.wait(5)
        (tmp_path / "saved.txt").write_text("complete", encoding="utf-8")

    task = asyncio.create_task(run_storage_mutation(tracked_transaction, save))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert events == ["locked"]
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["locked", "finished"]
    assert (tmp_path / "saved.txt").read_text(encoding="utf-8") == "complete"
    assert not fence._process_holds_cloud_apply_lock()


def test_memory_summary_respects_forget_and_requested_revision_range(tmp_path):
    session = SimpleNamespace(story_package_id='story', session_id='session', revision=2,
        forgotten_through_revision=2, catgirl_binding={'character_id': 'character', 'catgirl_name': 'Lan'},
        opening_performance={'performance': 'Forgotten opening'}, performance_history=(
            {'revision': 1, 'performance': 'First turn'}, {'revision': 2, 'performance': 'Forgotten last turn'},))
    receipt = NumericV2ArchiveStore(tmp_path).create_or_get(session)
    assert receipt['status'] == 'skipped'
    assert build_numeric_v2_memory_messages(title='Story', session=session, ending=None, include_opening=False) == []
    session.forgotten_through_revision = 0
    messages = build_numeric_v2_memory_messages(title='Story', session=session, ending={'summary': 'Later ending'},
        archive_from_revision=1, archive_through_revision=1, include_opening=False)
    assert messages[0]['content'][0]['text'] == 'First turn'


@pytest.mark.parametrize('memory_available', [True, False])
def test_deleted_package_keeps_pending_forget_discoverable_and_retryable(tmp_path, monkeypatch, memory_available):
    class MemoryClient:
        async def get(self, url, **kwargs):
            if not memory_available:
                raise OSError('memory offline')
            return SimpleNamespace(is_success=True, json=lambda: {'ok': True, 'stories': []})

        async def post(self, url, **kwargs):
            return SimpleNamespace(is_success=True, content=b'{}', json=lambda: {'ok': True, 'forget_marker': 'marker_1'})

    monkeypatch.setattr('utils.internal_http_client.get_internal_http_client', lambda: MemoryClient())
    client = _client(tmp_path, monkeypatch)
    scope = {'story_id': 'numeric_v2_contract', 'character_id': 'character_' + '1' * 32}
    store = NumericV2ArchiveStore(tmp_path / 'theater')
    with client:
        assert client.post('/api/theater-numeric/session/start', json={'story_id': scope['story_id'], 'session_id': 'forget_deleted'}).status_code == 200
        store.prepare_forget(**scope, legacy_catgirl_name='测试猫娘', session=SimpleNamespace(session_id='forget_deleted', revision=0))
        store.prepare_forget(story_id='other_story', character_id='other_character', legacy_catgirl_name='Other')
        assert client.delete('/api/theater-numeric/packages/' + scope['story_id']).status_code == 200
        pending = store.pending_forget(**scope)
        listed = client.get('/api/theater-numeric/memory/stories').json()
        assert listed == {'ok': True, 'character_id': scope['character_id'], 'memory_available': memory_available,
            'stories': [{'story_id': scope['story_id'], 'title': scope['story_id'], 'memory_summaries': [], 'forget_pending': True, 'memory_only': True}]}
        assert store.pending_forget(**scope) == pending
        assert client.post('/api/theater-numeric/memory/forget', json=scope).status_code == 200
        assert store.pending_forget(**scope) is None
        assert client.get('/api/theater-numeric/memory/stories').json()['stories'] == []
        assert client.post('/api/theater-numeric/packages/import', json=numeric_v2_story()).status_code == 200
        assert client.post('/api/theater-numeric/session/start', json={'story_id': scope['story_id'], 'session_id': 'after_retry'}).status_code == 200
    assert store.pending_forget('other_story', 'other_character') is not None


def test_deleted_story_summary_list_excludes_installed_packages(tmp_path, monkeypatch):
    rows = [dict(story_id=key, title='Title', memory_summaries=['公开摘要']) for key in ['numeric_v2_contract', 'deleted_story']]

    class MemoryClient:
        async def get(self, url, **kwargs):
            assert not numeric_theater_router.character_config_mutation_lock.locked()
            return SimpleNamespace(is_success=True, json=lambda: {'ok': True, 'stories': rows})

    monkeypatch.setattr('utils.internal_http_client.get_internal_http_client', lambda: MemoryClient())
    with _client(tmp_path, monkeypatch) as client:
        listed = client.get('/api/theater-numeric/memory/stories').json()
    assert listed['stories'] == [{**rows[1], 'memory_only': True}]


def test_forget_erases_story_and_unattributable_quarantined_public_archives(tmp_path, monkeypatch):
    """Forget covers quarantined archives of the story/character and those whose owner is unknown."""
    import hashlib

    class MemoryClient:
        async def post(self, url, **kwargs):
            return SimpleNamespace(is_success=True, content=b'{}', json=lambda: {'ok': True, 'forget_marker': 'marker_1'})

    monkeypatch.setattr('utils.internal_http_client.get_internal_http_client', lambda: MemoryClient())
    scope = {'story_id': 'numeric_v2_contract', 'character_id': 'character_' + '1' * 32}
    store = NumericV2ArchiveStore(tmp_path / 'theater')
    quarantine_root = store.public_archive_quarantine_root

    def quarantined(session_id, content):
        quarantine_root.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(session_id.encode('utf-8')).hexdigest()
        path = quarantine_root / quarantined_file_name('invalid', f'{key}.json')
        path.write_text(content, encoding='utf-8')
        return path

    with _client(tmp_path, monkeypatch) as client:
        assert client.post('/api/theater-numeric/session/start', json={
            'story_id': scope['story_id'], 'session_id': 'forget_quarantine'}).status_code == 200
        erased = [
            quarantined('own', json.dumps({'story_id': scope['story_id'], 'character_id': scope['character_id']})),
            # The unparseable copy of the current session's archive is found by its basename.
            quarantined('forget_quarantine', '{broken'),
            quarantined('unknown', '[]'),
        ]
        kept = [
            quarantined('other_story', json.dumps({'story_id': 'other_story', 'character_id': scope['character_id']})),
            quarantined('other_character', json.dumps({'story_id': scope['story_id'], 'character_id': 'character_' + '2' * 32})),
        ]
        kept_bytes = [path.read_bytes() for path in kept]
        assert client.post('/api/theater-numeric/memory/forget', json=scope).status_code == 200
    assert not any(path.exists() for path in erased)
    assert [path.read_bytes() for path in kept] == kept_bytes
    assert store.pending_forget(**scope) is None


def test_forget_then_exit_without_new_turn_cannot_archive_old_content(tmp_path, monkeypatch):
    memory_calls = []

    class MemoryClient:
        async def post(self, url, **kwargs):
            memory_calls.append(url)
            return SimpleNamespace(is_success=True, content=b'{}', json=lambda: {'ok': True, 'forget_marker': 'marker_1'})

    monkeypatch.setattr('utils.internal_http_client.get_internal_http_client', lambda: MemoryClient())
    scope = {'story_id': 'numeric_v2_contract', 'session_id': 'forget_exit'}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post('/api/theater-numeric/session/start', json=scope).status_code == 200
        assert client.post('/api/theater-numeric/memory/forget', json={'story_id': scope['story_id'], 'character_id': 'character_' + '1' * 32}).status_code == 200
        ended = client.post('/api/theater-numeric/session/end', json={**scope, 'base_revision': 0, 'base_lifecycle_revision': 0}).json()
        assert ended['archive_status'] == 'skipped'
        response = client.post('/api/theater-numeric/session/archive', json={**scope, 'revision': 0,
            'end_receipt_id': ended['end_receipt_id'], 'archive_request_id': ended['archive_request_id']})
        assert response.status_code == 409
        assert response.json()['reason'] == 'numeric_archive_already_skipped'
    assert len(memory_calls) == 1 and memory_calls[0].endswith('/theater/forget')


@pytest.mark.parametrize(('status', 'reason', 'expected'), [
    ('active', None, 'paused'),
    ('ended', None, 'completed'),
    ('ended', 'natural_ending', 'completed'),
    ('ended', 'user_exit', 'paused'),
    ('ended', 'other_reason', 'paused'),
])
def test_archive_status_uses_session_when_ending_unavailable(status, reason, expected):
    session = SimpleNamespace(
        story_package_id='numeric_v2_contract', session_id='archive_status', revision=1,
        status=status, ended_reason=reason, catgirl_binding={}, opening_performance={},
        performance_history=({'revision': 1, 'performance': '这段旅程仍被记得。'},),
    )
    archive = build_numeric_v2_public_archive(title='Story', session=session, ending=None)
    messages = build_numeric_v2_memory_messages(title='Story', session=session, ending=None)
    assert archive['episode_status'] == expected
    assert messages[0]['metadata']['episode_status'] == expected
    assert archive['ending'] == {'title': '', 'summary': ''}
    assert messages[0]['metadata']['ending_summary'] == ''


@pytest.mark.parametrize('completed', [False, True])
@pytest.mark.parametrize('package_change', ['none', 'revision', 'hash'])
def test_archiving_after_package_upgrade_preserves_completion(tmp_path, monkeypatch, completed, package_change):
    from tests.unit.test_theater_numeric_v2_runtime import _transition_performance
    captured = []
    async def cache(*args, **kwargs):
        captured.append(json.loads(kwargs['json']['input_history']))
        return SimpleNamespace(content=b'{}', is_success=True, json=lambda: {'status': 'cached'})
    monkeypatch.setattr('utils.internal_http_client.get_internal_http_client', lambda: SimpleNamespace(post=cache))
    client = _client(tmp_path, monkeypatch)
    scope = {'story_id': 'numeric_v2_contract', 'session_id': 'ending_before_upgrade'}
    async def reach_ending():
        runtime = await numeric_theater_router._runtime_for_story(_ConfigManager(tmp_path), scope['story_id'])
        current = await runtime.restore_session(scope['session_id'])
        outcome = runtime.prepare_turn(current, numeric_theater_router.TurnRequestV2('finish', 0, '谢谢你。'), (),
                                       scene_complete=True, natural_ending_ready=True)
        assert outcome.session.status == 'ended'
        # Runtime marks natural completion without a lifecycle exit reason.
        assert outcome.session.ended_reason is None
        return await runtime.commit_turn(outcome, _transition_performance(outcome.session.current_node_id))
    with client:
        assert client.post('/api/theater-numeric/session/start', json=scope).status_code == 200
        if completed:
            client.portal.call(reach_ending)
        else:
            assert client.post('/api/theater-numeric/session/end', json={**scope,
                'base_revision': 0, 'base_lifecycle_revision': 0}).status_code == 200
        before = client.get('/api/theater-numeric/session/' + scope['session_id'], params={'story_id': scope['story_id']}).json()
        original_ending = (before['scene'] or {}).get('ending')
        if package_change != 'none':
            package_path = tmp_path / 'theater/numeric_v2/packages/numeric_v2_contract.json'
            story = json.loads(package_path.read_text(encoding='utf-8'))
            if package_change == 'revision':
                story['meta']['revision'] = 'upgraded'
            for ending in story['endings']:
                ending.update(title='新版结局标题', summary='新版结局摘要，不能替代旧演绎。')
            package_path.write_text(json.dumps(story), encoding='utf-8')
        response = client.get('/api/theater-numeric/session/active', params={'story_id': scope['story_id']})
        assert response.status_code == 200, response.text
        restored = response.json()
        if package_change != 'none':
            assert restored['scene'] is None
            assert restored['session']['continuation_allowed'] is False
        payload = {**scope, 'revision': before['session']['revision'],
                   'end_receipt_id': before['end_receipt_id'], 'archive_request_id': before['archive_request_id']}
        archived = client.post('/api/theater-numeric/session/archive', json=payload)
        assert archived.status_code == 200, archived.text
        assert archived.json()['status'] == 'written'
        detail = client.get('/api/theater-numeric/memory/archive', params=scope)
        assert detail.status_code == 200, detail.text
        public = detail.json()['archive']
        expected_status = 'completed' if completed else 'paused'
        assert public['episode_status'] == expected_status
        assert captured[0][0]['metadata']['episode_status'] == expected_status
        if completed and package_change == 'none':
            assert public['ending']['title'] == original_ending['title']
            assert captured[0][0]['metadata']['ending_summary'] == original_ending['summary']
        else:
            assert public['ending'] == {'title': '', 'summary': ''}
            assert captured[0][0]['metadata']['ending_title'] == ''
        assert '新版结局' not in json.dumps([public, captured], ensure_ascii=False)
        assert captured[0][0]['metadata']['episode_summary']
        retry = client.post('/api/theater-numeric/session/archive', json=payload)
        assert retry.json()['status'] == 'already_written'
        assert len(captured) == 1


def _ended_archive_payload(client):
    scope = {"story_id": "numeric_v2_contract", "session_id": "gap_session"}
    assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
    ended = client.post("/api/theater-numeric/session/end", json={
        **scope, "base_revision": 0, "base_lifecycle_revision": 0,
    }).json()
    return {**scope, "revision": 0, "end_receipt_id": ended["end_receipt_id"],
            "archive_request_id": ended["archive_request_id"]}


@pytest.fixture
def archive_memory_calls(monkeypatch):
    calls = []

    async def post(url, **kwargs):
        calls.append(url)
        body = ({"ok": True, "forget_marker": "marker_1"} if url.endswith("/theater/forget")
                else {"status": "cached", "count": 1})
        return SimpleNamespace(status_code=200, is_success=True, content=b"{}", json=lambda: body)

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    return calls


@pytest.mark.parametrize("suffix", ["", "/skip"])
def test_archive_receipt_lock_key(tmp_path, monkeypatch, archive_memory_calls, suffix):
    keys = []
    original = numeric_theater_router._request_lock

    def record(locks, request_id):
        if locks is numeric_theater_router._archive_request_locks:
            keys.append(request_id)
        return original(locks, request_id)

    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        monkeypatch.setattr(numeric_theater_router, "_request_lock", record)
        receipt_id = payload["end_receipt_id"]
        response = client.post("/api/theater-numeric/session/archive" + suffix, json={
            **payload, "end_receipt_id": f" {receipt_id} ",
        })
    assert response.status_code == 200, response.text
    assert keys == [receipt_id]


@contextmanager
def _pause_first_archive(monkeypatch, pool, client, payload):
    at_gate, release = Event(), Event()
    original = numeric_theater_router._runtime_for_story

    async def gated(*args, **kwargs):
        if not at_gate.is_set():
            at_gate.set()
            assert await asyncio.to_thread(release.wait, 10)
        return await original(*args, **kwargs)

    monkeypatch.setattr(numeric_theater_router, "_runtime_for_story", gated)
    saving = pool.submit(client.post, "/api/theater-numeric/session/archive", json=payload)
    try:
        assert at_gate.wait(10)
        yield saving
    finally:
        release.set()


def test_archive_receipt_padded_skip_waits(tmp_path, monkeypatch, archive_memory_calls):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    with _client(tmp_path, monkeypatch) as client, ThreadPoolExecutor(max_workers=2) as pool:
        payload = _ended_archive_payload(client)
        receipt_id = payload["end_receipt_id"]
        with _pause_first_archive(monkeypatch, pool, client, payload) as saving:
            skipping = pool.submit(client.post, "/api/theater-numeric/session/archive/skip", json={
                **payload, "end_receipt_id": f" {receipt_id} ",
            })
            wait([skipping], timeout=1)
        saved, skipped = saving.result(timeout=10), skipping.result(timeout=10)
    assert saved.status_code == 200 and saved.json()["status"] == "written"
    assert skipped.status_code == 409 and skipped.json()["reason"] == "numeric_archive_already_written"
    assert len(archive_memory_calls) == 1
    assert store.load(receipt_id)["status"] == "written"


def test_archive_receipt_forgotten_while_waiting(tmp_path, monkeypatch, archive_memory_calls):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    with _client(tmp_path, monkeypatch) as client, ThreadPoolExecutor(max_workers=1) as pool:
        payload = _ended_archive_payload(client)
        with _pause_first_archive(monkeypatch, pool, client, payload) as saving:
            forgotten = client.post("/api/theater-numeric/memory/forget", json={
                "story_id": payload["story_id"], "character_id": "character_" + "1" * 32,
            })
            assert forgotten.status_code == 200, forgotten.text
        response = saving.result(timeout=10)
    assert response.status_code == 409, response.text
    assert response.json()["reason"] == "numeric_archive_already_skipped"
    assert not any("/cache/" in url for url in archive_memory_calls)
    assert store.load(payload["end_receipt_id"])["status"] == "skipped"


@pytest.mark.parametrize(("change", "reason"), [
    ("skipped", "numeric_archive_already_skipped"),
    ("written", "numeric_archive_state_changed"),
    ("deleted", "numeric_end_receipt_not_found"),
    ("reassigned", "numeric_archive_request_mismatch"),
    ("writing", None),
])
def test_archive_receipt_rechecked_under_lock(tmp_path, monkeypatch, archive_memory_calls, change, reason):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    original = numeric_theater_router._memory_operation_lock

    @asynccontextmanager
    async def changed(*args, **kwargs):
        async with original(*args, **kwargs):
            receipt = store.load(receipt_id)
            if change == "deleted":
                store._receipt_path(receipt_id).unlink()
            elif change == "reassigned":
                store.update(receipt, status="writing", archive_request_id="another_request")
            else:
                store.update(receipt, status=change)
            yield

    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        receipt_id = payload["end_receipt_id"]
        monkeypatch.setattr(numeric_theater_router, "_memory_operation_lock", changed)
        response = client.post("/api/theater-numeric/session/archive", json=payload)
    if change == "writing":
        assert response.status_code == 200 and response.json()["status"] == "written"
        assert len(archive_memory_calls) == 1
        assert store.load(receipt_id)["status"] == "written"
        return
    assert response.status_code == 409, response.text
    assert response.json()["reason"] == reason
    if change == "written":
        assert response.json()["archive_status"] == "written"
    assert archive_memory_calls == []
    assert not store._staged_archive_path(receipt_id).exists()
    if change == "deleted":
        assert not store._receipt_path(receipt_id).exists()
    elif change == "reassigned":
        assert store.load(receipt_id)["archive_request_id"] == "another_request"
    else:
        assert store.load(receipt_id)["status"] == change


@pytest.mark.parametrize(
    ("failure_kind", "expected_pending"),
    [
        ("stage_missing", False),
        ("unexpected", True),
    ],
)
def test_archive_publish_failure_after_written_reports_written_status(
    tmp_path, monkeypatch, failure_kind, expected_pending
):
    """Every failure after the written receipt update must still identify the summary as written."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def fail_commit(self, receipt):
        if failure_kind == "stage_missing":
            staged = store._staged_archive_path(receipt["receipt_id"])
            await asyncio.to_thread(staged.unlink, missing_ok=True)
            raise NumericV2ArchiveError("numeric_public_archive_stage_missing")
        raise RuntimeError("unexpected cold archive failure")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2ArchiveStore,
        "acommit_staged_public_archive",
        fail_commit,
    )
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        response = client.post("/api/theater-numeric/session/archive", json=payload)

    assert response.status_code == 502, response.text
    body = response.json()
    assert body["reason"] == "numeric_archive_memory_failed"
    assert body["archive_status"] == "written"
    assert body["archive_public_pending"] is expected_pending


def test_archive_retry_does_not_publish_a_staged_revision_it_cannot_order(tmp_path, monkeypatch):
    """A written receipt whose version fields are both damaged must answer the client's own version.

    The retry sends the revision the page already holds: with nothing readable on the receipt it
    still gets idempotent success and a pending flag, and the unorderable staged copy is kept.
    """

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        staged_path = store._staged_archive_path(receipt_id)
        staged = json.loads(staged_path.read_text(encoding="utf-8"))
        staged["revision"] = 999
        staged_path.write_text(json.dumps(staged), encoding="utf-8")
        damaged = store.load(receipt_id)
        damaged["revision"] = "?"
        damaged["archive_through_revision"] = "?"
        store._write(store._receipt_path(receipt_id), damaged)

        fail_commit["value"] = False
        retried = client.post(
            "/api/theater-numeric/session/archive",
            json=payload,
        )

    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["status"] == "already_written"
    assert body["archive_status"] == "written"
    assert body["archive_public_pending"] is True
    assert store.has_staged_public_archive(receipt_id), "refusal consumed the staged copy"
    assert store._read(store._public_archive_path(payload["session_id"])) is None
    assert json.loads(staged_path.read_text(encoding="utf-8"))["revision"] == 999


def test_archive_retry_refuses_a_staged_revision_beyond_the_orderable_receipt(tmp_path, monkeypatch):
    """An orderable revision with an unorderable range must not authorize a staged version past it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        staged_path = store._staged_archive_path(receipt_id)
        staged = json.loads(staged_path.read_text(encoding="utf-8"))
        staged["revision"] = 999
        staged_path.write_text(json.dumps(staged), encoding="utf-8")
        damaged = store.load(receipt_id)
        assert damaged["revision"] == 0
        damaged["archive_through_revision"] = "?"
        store._write(store._receipt_path(receipt_id), damaged)

        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["status"] == "already_written"
    assert body["archive_public_pending"] is True
    assert store.has_staged_public_archive(receipt_id), "refusal consumed the staged copy"
    assert store._read(store._public_archive_path(payload["session_id"])) is None
    assert json.loads(staged_path.read_text(encoding="utf-8"))["revision"] == 999


def test_archive_retry_does_not_publish_a_staged_copy_below_the_confirmed_revision(tmp_path, monkeypatch):
    """A copy shorter than the confirmed range would credit turns whose dialogue it no longer holds."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "below_confirmed_revision"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        turn = client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "below_confirmed_turn",
            "base_revision": 0,
            "message": "先说一句，再看这一版能不能存。",
        })
        assert turn.status_code == 200, turn.text
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 1, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        ended_body = ended.json()
        payload = {
            **scope,
            "revision": 1,
            "end_receipt_id": ended_body["end_receipt_id"],
            "archive_request_id": ended_body["archive_request_id"],
        }
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        staged_path = store._staged_archive_path(receipt_id)
        staged = json.loads(staged_path.read_text(encoding="utf-8"))
        assert staged["revision"] == 1
        staged["revision"] = 0
        staged_path.write_text(json.dumps(staged), encoding="utf-8")
        receipt = store.load(receipt_id)
        assert receipt["archive_through_revision"] == 1

        assert store.staged_archive_verdict(receipt, session_revision=1) == "unverifiable"

        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["status"] == "already_written"
    assert body["archive_public_pending"] is True
    assert store.has_staged_public_archive(receipt_id), "refusal consumed the staged copy"
    assert store._read(store._public_archive_path(scope["session_id"])) is None
    assert json.loads(staged_path.read_text(encoding="utf-8"))["revision"] == 0


def test_resumed_end_returns_previous_written_receipt_when_cold_archive_publish_fails(tmp_path, monkeypatch):
    """A cold-archive retry failure must not hide the real ended Session or its old retryable receipt."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = True

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "resumed_publish_failure"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        first_payload = {
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        }
        archived = client.post("/api/theater-numeric/session/archive", json=first_payload)
        assert archived.status_code == 502, archived.text
        assert archived.json()["archive_status"] == "written"
        assert archived.json()["archive_public_pending"] is True
        assert store.load(first_payload["end_receipt_id"])["status"] == "written"
        assert store.has_staged_public_archive(first_payload["end_receipt_id"])

        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert store.has_staged_public_archive(first_payload["end_receipt_id"]), "resume removed staged"
        turn = client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "continued_after_failed_cold_archive",
            "base_revision": 0,
            "message": "我们接着刚才的话说。",
        })
        assert turn.status_code == 200, turn.text
        assert store.has_staged_public_archive(first_payload["end_receipt_id"]), "turn removed staged"
        assert store._read(store._session_path(scope["session_id"]))["receipt_id"] == first_payload["end_receipt_id"], "turn moved pointer"
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text
        body = second_end.json()
        assert body["session"]["status"] == "ended"
        assert body["session"]["revision"] == 1
        assert body["end_receipt_id"] == first_end["end_receipt_id"]
        assert body["end_receipt_revision"] == 0
        assert body["archive_status"] == "written"
        assert body["archive_public_pending"] is True
        assert body["archive_request_id"] == first_end["archive_request_id"]

        active = client.get("/api/theater-numeric/session/active", params={"story_id": scope["story_id"]})
        assert active.status_code == 200, active.text
        active_body = active.json()
        assert active_body["session"]["status"] == "ended"
        assert active_body["session"]["revision"] == 1
        assert active_body["end_receipt_id"] == first_end["end_receipt_id"]
        assert active_body["end_receipt_revision"] == 0
        assert active_body["archive_public_pending"] is True

        fail_commit = False
        retried = client.get("/api/theater-numeric/session/active", params={"story_id": scope["story_id"]})
        assert retried.status_code == 200, retried.text
        retried_body = retried.json()
        assert retried_body["end_receipt_id"] != first_end["end_receipt_id"]
        assert retried_body["end_receipt_revision"] == 1
        assert retried_body["archive_status"] == "pending"
        assert store._read(store._public_archive_path(scope["session_id"]))["revision"] == 0


def test_restart_publishes_pending_written_staged_archive_without_overwriting_it(tmp_path, monkeypatch):
    """Restart must publish a written receipt's staged cold archive before replacing the Session."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "staged_restart_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        first_payload = {
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        }
        archived = client.post("/api/theater-numeric/session/archive", json=first_payload)
        assert archived.status_code == 502, archived.text
        assert store.has_pending_public_archive(store.load(first_payload["end_receipt_id"]))
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "continued_before_restart",
            "base_revision": 0,
            "message": "这段续演内容只存在于更新修订的会话里。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text
        assert second_end.json()["end_receipt_id"] == first_payload["end_receipt_id"]

        failed_restart = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "staged_restart_failed", "replace_existing": True,
        })
        assert failed_restart.status_code == 400, failed_restart.text
        assert failed_restart.json()["reason"] == "numeric_end_receipt_write_failed"
        assert store.load(first_payload["end_receipt_id"])["status"] == "written"
        assert store.has_staged_public_archive(first_payload["end_receipt_id"])
        assert not store._public_archive_path(scope["session_id"]).exists()
        active_after_failure = client.get(
            "/api/theater-numeric/session/active", params={"story_id": scope["story_id"]},
        )
        assert active_after_failure.status_code == 200, active_after_failure.text
        assert active_after_failure.json()["session"]["session_id"] == scope["session_id"]
        assert active_after_failure.json()["session"]["status"] == "ended"

        fail_commit["value"] = False
        original_replace = numeric_theater_router.NumericV2Runtime.replace_active_session
        fail_replace = {"value": True}

        async def flaky_replace(self, *args, **kwargs):
            if fail_replace["value"]:
                fail_replace["value"] = False
                raise numeric_theater_router.NumericV2SessionExistsError("numeric_session_exists")
            return await original_replace(self, *args, **kwargs)

        monkeypatch.setattr(
            numeric_theater_router.NumericV2Runtime,
            "replace_active_session",
            flaky_replace,
        )
        conflict_restart = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "staged_restart_target", "replace_existing": True,
        })
        assert conflict_restart.status_code == 409, conflict_restart.text
        assert conflict_restart.json()["reason"] == "numeric_session_exists"
        # The failed replacement already published the staged revision; retry must not treat the
        # now-unstaged written receipt as a legacy Session missing a cold archive.
        published_after_conflict = store._read(store._public_archive_path(scope["session_id"]))
        assert published_after_conflict["revision"] == 0
        assert "这段续演内容只存在于更新修订的会话里。" not in json.dumps(
            published_after_conflict,
            ensure_ascii=False,
        )
        assert not store.has_staged_public_archive(first_payload["end_receipt_id"])
        assert store.load(first_payload["end_receipt_id"])["status"] == "written"

        public_path = store._public_archive_path(scope["session_id"])
        # The visible archive already covers the only confirmed version, while the ended Session
        # sits at a newer revision whose turns the player never confirmed for archiving. A restart
        # must not rewrite the cold archive from that snapshot (review 6429177309, finding 2).
        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "staged_restart_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        assert restarted.json()["session"]["session_id"] == "staged_restart_target"
        # The published cold archive must be the staged revision, not a snapshot of the newer Session.
        public_archive = store._read(public_path)
        assert public_archive["revision"] == 0
        assert "这段续演内容只存在于更新修订的会话里。" not in json.dumps(public_archive, ensure_ascii=False)
        assert not store.has_staged_public_archive(first_payload["end_receipt_id"])
        assert store.load(first_payload["end_receipt_id"]) is None


def test_restart_backfills_a_legacy_written_receipt_at_its_own_revision(tmp_path, monkeypatch):
    """A pre-upgrade receipt is backfilled from its own revision, not dropped with the old Session."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_backfill_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 200, archived.text
        receipt = store.load(first_end["end_receipt_id"])
        assert receipt["status"] == "written"
        # Pre-upgrade data: the confirmed receipt exists, but neither a staged nor a public copy.
        try:
            store._staged_archive_path(receipt["receipt_id"]).unlink()
        except FileNotFoundError:
            pass
        store._public_archive_path(scope["session_id"]).unlink()
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "continued_after_legacy_archive",
            "base_revision": 0,
            "message": "这段续演内容玩家没有确认归档。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text
        # The unconfirmed later revision has its own pending receipt; the confirmed one stays written.
        assert store.load(receipt["receipt_id"])["status"] == "written"

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_backfill_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 0
        assert "这段续演内容玩家没有确认归档。" not in json.dumps(published, ensure_ascii=False)
        assert store.load(receipt["receipt_id"]) is None


def test_restart_backfills_a_legacy_receipt_by_its_readable_range(tmp_path, monkeypatch):
    """A damaged revision must not widen the backfill to the newer Session snapshot."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_range_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 200, archived.text
        receipt = store.load(first_end["end_receipt_id"])
        assert receipt["status"] == "written"
        assert receipt["archive_through_revision"] == 0
        try:
            store._staged_archive_path(receipt["receipt_id"]).unlink()
        except FileNotFoundError:
            pass
        store._public_archive_path(scope["session_id"]).unlink()
        # The only damaged field is the version; the confirmed range survives.
        receipt["revision"] = "?"
        store._write(store._receipt_path(receipt["receipt_id"]), receipt)
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "continued_beside_damaged_revision",
            "base_revision": 0,
            "message": "这段续演内容玩家没有确认归档。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_range_target", "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 0
        assert "这段续演内容玩家没有确认归档。" not in json.dumps(published, ensure_ascii=False)


def test_restart_backfills_by_the_version_a_damaged_range_hides_behind_its_revision(tmp_path, monkeypatch):
    """Two written receipts with no staged copy: ordering by the readable revision keeps the saved turn."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_negative_range_source"}
    saved_line = "这段第 1 版已经保存的对白。"
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        first_archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert first_archived.status_code == 200, first_archived.text
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "saved_before_damaged_range",
            "base_revision": 0,
            "message": saved_line,
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        }).json()
        second_archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 1,
            "end_receipt_id": second_end["end_receipt_id"],
            "archive_request_id": second_end["archive_request_id"],
        })
        assert second_archived.status_code == 200, second_archived.text
        second_receipt = store.load(second_end["end_receipt_id"])
        assert second_receipt["status"] == "written"
        assert second_receipt["archive_through_revision"] == 1
        # Pre-upgrade data: both confirmed receipts exist, neither has a staged copy, and the
        # readable range of the newer one is damaged while its ``revision`` survives.
        for receipt_id in (first_end["end_receipt_id"], second_end["end_receipt_id"]):
            try:
                store._staged_archive_path(receipt_id).unlink()
            except FileNotFoundError:
                pass
        store._public_archive_path(scope["session_id"]).unlink()
        second_receipt["archive_through_revision"] = -1
        store._write(store._receipt_path(second_receipt["receipt_id"]), second_receipt)

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_negative_range_target", "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        # Ordering picks the revision-1 receipt, so the backfill must archive revision 1: reading the
        # damaged range as the confirmation would truncate this copy to its opening, and the old
        # Session is deleted right after, dropping the turn this receipt had already saved.
        assert published["revision"] == 1
        assert saved_line in json.dumps(published, ensure_ascii=False)


def test_restart_backfills_the_newest_confirmation_a_published_pointer_does_not_cover(tmp_path, monkeypatch):
    """Publishing the pointer's copy must not stand in for covering the newest confirmed version."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "pointer_publish_newer_confirmation"}
    saved_line = "这段第 1 版已经保存的对白。"
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        first_archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert first_archived.status_code == 200, first_archived.text
        # A crash between the memory write and its staged copy's publication leaves the written
        # receipt still holding the copy it staged: restore that state from the published body.
        staged_copy = store._read(store._public_archive_path(scope["session_id"]))
        store._write(store._staged_archive_path(first_end["end_receipt_id"]), staged_copy)
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "saved_beside_a_published_pointer",
            "base_revision": 0,
            "message": saved_line,
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        }).json()
        second_archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 1,
            "end_receipt_id": second_end["end_receipt_id"],
            "archive_request_id": second_end["archive_request_id"],
        })
        assert second_archived.status_code == 200, second_archived.text
        second_receipt = store.load(second_end["end_receipt_id"])
        assert second_receipt["status"] == "written"
        assert second_receipt["archive_through_revision"] == 1
        # The pointer still names the revision-0 receipt, which kept the copy it staged after its
        # memory write landed; the revision-1 receipt has neither a staged copy nor a visible copy.
        # The restart therefore publishes revision 0 and leaves ``pending_written_archive`` at True;
        # skipping the backfill for that reason deletes the revision-1 receipt along with the old
        # Session, and the turn it had already saved with it.
        pointer_receipt_id = "theater_end_" + hashlib.sha1(b"pointer_publish_revision_zero").hexdigest()
        store._write(store._receipt_path(pointer_receipt_id), {
            "schema": "neko.theater.numeric.v2.receipt",
            "receipt_id": pointer_receipt_id,
            "session_id": scope["session_id"],
            "story_id": second_receipt["story_id"],
            "character_id": second_receipt["character_id"],
            "catgirl_name": second_receipt["catgirl_name"],
            "revision": 0,
            "archive_through_revision": 0,
            "status": "written",
            "opening_performed_at": str(second_receipt.get("opening_performed_at") or ""),
        })
        store._write(store._staged_archive_path(pointer_receipt_id), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": second_receipt["story_id"],
            "session_id": scope["session_id"],
            "character_id": second_receipt["character_id"],
            "catgirl_name": second_receipt["catgirl_name"],
            "revision": 0,
            "opening": {"performed_at": str(second_receipt.get("opening_performed_at") or "")},
            "turns": [],
        })
        store.discard_staged_public_archive(second_receipt["receipt_id"])
        store._public_archive_path(scope["session_id"]).unlink()
        store._write(store._session_path(scope["session_id"]), {
            "receipt_id": pointer_receipt_id,
            "archived_through_revision": 0,
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "pointer_publish_target", "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 1
        assert saved_line in json.dumps(published, ensure_ascii=False)


def test_written_receipt_retry_publishes_its_staged_copy_after_its_pointer_moved(tmp_path, monkeypatch):
    """A non-pointed written receipt finishes its own publication instead of answering "already written" forever."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    character_id = "character_" + "1" * 32
    session_id = "non_pointed_retry"
    store.root.mkdir(parents=True, exist_ok=True)

    def session_at(revision):
        return SimpleNamespace(
            story_package_id="numeric_v2_contract",
            session_id=session_id,
            revision=revision,
            status="ended",
            ended_reason="user_exit",
            catgirl_binding={
                "character_id": character_id,
                "catgirl_name": "测试猫娘",
                "player_address": "你",
            },
            opening_performance={},
            performance_history=(),
        )

    old_id = "theater_end_" + "a" * 40
    new_id = "theater_end_" + "b" * 40
    old_receipt = {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": old_id,
        "story_id": "numeric_v2_contract",
        "session_id": session_id,
        "revision": 1,
        "character_id": character_id,
        "catgirl_name": "测试猫娘",
        "status": "written",
        "archive_request_id": "theater_archive_" + "a" * 40,
        "archive_from_revision": 1,
        "archive_through_revision": 1,
        "include_opening": False,
    }
    store._write(store._receipt_path(old_id), old_receipt)
    store._write(store._receipt_path(new_id), {
        **old_receipt,
        "receipt_id": new_id,
        "revision": 2,
        "status": "pending",
        "archive_request_id": "theater_archive_" + "b" * 40,
        "archive_from_revision": 2,
        "archive_through_revision": 2,
    })
    # The successor owns the pointer and has not published; this written version kept only its staged copy.
    store._write(store._session_path(session_id), {"receipt_id": new_id, "archived_through_revision": 0})
    store._write(
        store._staged_archive_path(old_id),
        build_numeric_v2_public_archive(title="Story", session=session_at(1), ending=None),
    )
    store._write(
        store._public_archive_path(session_id),
        build_numeric_v2_public_archive(title="Story", session=session_at(0), ending=None),
    )

    with _client(tmp_path, monkeypatch) as client:
        response = client.post("/api/theater-numeric/session/archive", json={
            "story_id": "numeric_v2_contract",
            "session_id": session_id,
            "revision": 1,
            "end_receipt_id": old_id,
            "archive_request_id": old_receipt["archive_request_id"],
        })
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "already_written"
        assert response.json()["archive_public_pending"] is False

    published = store._read(store._public_archive_path(session_id))
    assert published["revision"] == 1
    assert store.has_staged_public_archive(old_id) is False
    # Publishing must not move the pointer back to the older receipt.
    assert store._read(store._session_path(session_id))["receipt_id"] == new_id


def test_restart_backfills_a_legacy_receipt_as_the_pause_it_was(tmp_path, monkeypatch):
    """An earlier confirmed version was resumed away from a player exit, so it is a pause, not an ending."""

    from tests.unit.test_theater_numeric_v2_runtime import _transition_performance

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_pause_backfill"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 200, archived.text
        receipt = store.load(first_end["end_receipt_id"])
        assert receipt["status"] == "written"
        # Pre-upgrade data: the confirmed receipt exists, but neither a staged nor a public copy.
        try:
            store._staged_archive_path(receipt["receipt_id"]).unlink()
        except FileNotFoundError:
            pass
        store._public_archive_path(scope["session_id"]).unlink()
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text

        async def reach_natural_ending():
            runtime = await numeric_theater_router._runtime_for_story(
                _ConfigManager(tmp_path), scope["story_id"],
            )
            current = await runtime.restore_session(scope["session_id"])
            outcome = runtime.prepare_turn(
                current,
                numeric_theater_router.TurnRequestV2("legacy_pause_finish", 0, "谢谢你。"),
                (),
                scene_complete=True,
                natural_ending_ready=True,
            )
            # The later, unconfirmed run ended naturally; the confirmed earlier version did not.
            assert outcome.session.status == "ended"
            assert outcome.session.ended_reason is None
            return await runtime.commit_turn(
                outcome, _transition_performance(outcome.session.current_node_id),
            )

        client.portal.call(reach_natural_ending)

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_pause_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 0
        # A resumed-away version can only have paused: natural endings are not resumable.
        assert published["episode_status"] == "paused"
        assert published["ending"] == {"title": "", "summary": ""}


def test_receipt_scans_abort_on_io_errors_but_skip_corrupt_receipts(tmp_path, monkeypatch):
    """Only IO failures must abort a scan; corrupt receipts stay skipped because cleanup keeps them."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    written = {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": "theater_end_" + "1" * 40,
        "story_id": "numeric_v2_contract",
        "session_id": "scan_policy",
        "revision": 3,
        "character_id": "character_" + "1" * 32,
        "status": "written",
        "archive_through_revision": 3,
    }
    store.root.mkdir(parents=True, exist_ok=True)
    store._write(store._receipt_path(written["receipt_id"]), written)
    corrupt = store.root / ("theater_end_" + "2" * 40 + ".json")
    corrupt.write_text("{broken", encoding="utf-8")

    assert store.newest_written_receipt_for_session("scan_policy", raise_on_io_error=True)["revision"] == 3
    assert store.list_unpublished_written_receipts(
        "scan_policy", written["character_id"], raise_on_io_error=True,
    ) == []

    original_read = NumericV2ArchiveStore._read

    def flaky_read(path):
        if Path(path).name == corrupt.name:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("locked")
        return original_read(path)

    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(flaky_read))
    assert store.newest_written_receipt_for_session("scan_policy")["revision"] == 3
    assert store.list_unpublished_written_receipts("scan_policy", written["character_id"]) == []
    with pytest.raises(NumericV2ArchiveError):
        store.newest_written_receipt_for_session("scan_policy", raise_on_io_error=True)
    with pytest.raises(NumericV2ArchiveError):
        store.list_unpublished_written_receipts(
            "scan_policy", written["character_id"], raise_on_io_error=True,
        )


def test_receipt_scans_abort_when_the_receipt_directory_cannot_be_listed(tmp_path, monkeypatch):
    """A strict scan must report a listing failure instead of reading it as "no receipts"."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    written = {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": "theater_end_" + "3" * 40,
        "story_id": "numeric_v2_contract",
        "session_id": "dir_scan",
        "revision": 2,
        "character_id": "character_" + "1" * 32,
        "status": "written",
        "archive_through_revision": 2,
    }
    store.root.mkdir(parents=True, exist_ok=True)
    store._write(store._receipt_path(written["receipt_id"]), written)
    real_scandir = os.scandir

    def guarded_scandir(path="."):
        if Path(path) == store.root:
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr("services.theater.numeric_v2_archive.os.scandir", guarded_scandir)

    # Path.glob would answer "nothing here" for this directory; strict scans must not.
    assert store.newest_written_receipt_for_session("dir_scan") is None
    assert store.list_unpublished_written_receipts("dir_scan", written["character_id"]) == []
    assert store.receipt_paths_for_scope(character_id=written["character_id"]) == []
    for strict_scan in (
        lambda: store.newest_written_receipt_for_session("dir_scan", raise_on_io_error=True),
        lambda: store.list_unpublished_written_receipts(
            "dir_scan", written["character_id"], raise_on_io_error=True,
        ),
        lambda: store.receipt_paths_for_scope(
            character_id=written["character_id"], raise_on_io_error=True,
        ),
    ):
        with pytest.raises(NumericV2ArchiveError) as excinfo:
            strict_scan()
        assert str(excinfo.value) == "numeric_end_receipt_read_failed"


def test_restart_publishes_a_staged_receipt_beyond_the_pointer_receipt(tmp_path, monkeypatch):
    """A still-staged confirmed version must be published even when the pointer receipt publishes too."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "beyond_pointer_source"}
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive

    def failing_commit(self, receipt, **kwargs):
        raise NumericV2ArchiveError("numeric_end_receipt_write_failed")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", failing_commit)
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": ended["end_receipt_id"],
            "archive_request_id": ended["archive_request_id"],
        })
        assert archived.status_code == 502, archived.text
        pointer_receipt = store.load(ended["end_receipt_id"])
        assert pointer_receipt["status"] == "written"
        assert store.has_staged_public_archive(pointer_receipt["receipt_id"])
        staged_pointer = json.loads(
            store._staged_archive_path(pointer_receipt["receipt_id"]).read_text(encoding="utf-8"),
        )
        # The Session reaches the newer revision by being resumed, so a copy staged at that
        # revision is credible; a staged copy past the Session revision is refused elsewhere.
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": ended["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "beyond_pointer_continued",
            "base_revision": 0,
            "message": "这一段续演只存在于更新修订的会话里。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text
        assert second_end.json()["end_receipt_id"] == ended["end_receipt_id"]
        # A newer confirmed version stayed staged while the older receipt kept the pointer.
        newer_id = "theater_end_" + "7" * 40
        newer = {**pointer_receipt, "receipt_id": newer_id, "revision": 1, "archive_through_revision": 1}
        store._write(store._receipt_path(newer_id), newer)
        store._write(store._staged_archive_path(newer_id), {**staged_pointer, "revision": 1})
        monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", original_commit)

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "beyond_pointer_target", "replace_existing": True,
        })
        # The replacement deletes this Session's receipts with their staged copies, so skipping the
        # scan after publishing the pointer receipt would drop the newer version's only cold copy.
        assert restarted.status_code == 200, restarted.text
        published = json.loads(store._public_archive_path(scope["session_id"]).read_text(encoding="utf-8"))
        assert published["revision"] == 1
        assert store.has_staged_public_archive(newer_id) is False


def test_restart_aborts_when_a_receipt_scan_hits_an_unreadable_file(tmp_path, monkeypatch):
    """A transiently unreadable receipt must keep the old Session and its receipts instead of restarting."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "unreadable_receipt_source"}
    locked_name = "theater_end_" + "f" * 40 + ".json"
    original_read = NumericV2ArchiveStore._read

    def flaky_read(path):
        if Path(path).name == locked_name:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("locked")
        return original_read(path)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": ended["end_receipt_id"],
            "archive_request_id": ended["archive_request_id"],
        })
        assert archived.status_code == 200, archived.text
        receipt = store.load(ended["end_receipt_id"])
        assert receipt["status"] == "written"
        locked = store.root / locked_name
        locked.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(flaky_read))

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "unreadable_receipt_target", "replace_existing": True,
        })
        assert restarted.status_code == 503, restarted.text
        assert restarted.json()["reason"] == "numeric_end_receipt_read_failed"
        restored = client.get(
            "/api/theater-numeric/session/" + scope["session_id"],
            params={"story_id": scope["story_id"]},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["session"]["session_id"] == scope["session_id"]
        assert store.load(receipt["receipt_id"])["status"] == "written"
        assert locked.exists()
        assert store._public_archive_path(scope["session_id"]).exists()


def test_restart_does_not_publish_a_staged_archive_while_a_forget_is_pending(tmp_path, monkeypatch):
    """An interrupted forget froze its delete list; a restart must not resurrect the staged copy."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive

    def failing_commit(self, receipt, **kwargs):
        raise NumericV2ArchiveError("numeric_end_receipt_write_failed")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", failing_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "pending_forget_restart"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": ended["end_receipt_id"],
            "archive_request_id": ended["archive_request_id"],
        })
        assert archived.status_code == 502, archived.text
        receipt = store.load(ended["end_receipt_id"])
        assert store.has_staged_public_archive(receipt["receipt_id"])
        store.prepare_forget(
            story_id=scope["story_id"],
            character_id=str(receipt["character_id"]),
            legacy_catgirl_name="",
        )
        monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", original_commit)

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "pending_forget_target", "replace_existing": True,
        })
        # The route refuses the reopen outright, and the store guard keeps the staged copy from being
        # published even if a reopen reached it through another path.
        assert restarted.status_code == 400, restarted.text
        assert restarted.json()["reason"] == "numeric_theater_memory_forget_pending"
        assert not store._public_archive_path(scope["session_id"]).exists()
        assert store.has_staged_public_archive(receipt["receipt_id"]) is True


def test_restart_backfills_legacy_written_receipt_without_cold_archive(tmp_path, monkeypatch):
    """Pre-upgrade written receipts without a cold archive still get one before replacement."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_restart_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        receipt = store.load(ended.json()["end_receipt_id"])
        store.update(receipt, status="written")
        assert not store.has_staged_public_archive(receipt["receipt_id"])
        assert not store._public_archive_path(scope["session_id"]).exists()

        public_path = store._public_archive_path(scope["session_id"])
        original_read = NumericV2ArchiveStore._read
        read_failures = {"remaining": 1}

        def transient_read_failure(path):
            if path == public_path and read_failures["remaining"] > 0:
                read_failures["remaining"] -= 1
                raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("temporarily locked")
            return original_read(path)

        monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(transient_read_failure))
        failed_read_restart = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_restart_aborted", "replace_existing": True,
        })
        assert failed_read_restart.status_code == 400, failed_read_restart.text
        assert failed_read_restart.json()["reason"] == "numeric_end_receipt_read_failed"
        # A transient read failure must abort replacement instead of treating an existing cold
        # archive as missing and overwriting it once the next read succeeds.
        assert not public_path.exists()
        still_ended = client.get(
            "/api/theater-numeric/session/active", params={"story_id": scope["story_id"]},
        )
        assert still_ended.status_code == 200, still_ended.text
        assert still_ended.json()["session"]["session_id"] == scope["session_id"]
        monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(original_read))

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_restart_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        public_archive = store._read(store._public_archive_path(scope["session_id"]))
        assert public_archive["schema"] == "neko.theater.numeric.v2.public-archive"
        assert public_archive["session_id"] == scope["session_id"]
        assert public_archive["revision"] == 0


def test_restart_backfills_legacy_written_receipt_over_corrupt_cold_archive(tmp_path, monkeypatch):
    """An unparseable existing cold archive still counts as invalid and is quarantined before backfill."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_corrupt_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        receipt = store.load(ended.json()["end_receipt_id"])
        store.update(receipt, status="written")
        public_path = store._public_archive_path(scope["session_id"])
        public_path.parent.mkdir(parents=True, exist_ok=True)
        public_path.write_text("{broken", encoding="utf-8")

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_corrupt_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        public_archive = store._read(public_path)
        assert public_archive["schema"] == "neko.theater.numeric.v2.public-archive"
        assert public_archive["session_id"] == scope["session_id"]
        assert public_archive["revision"] == 0
        quarantined = list(store.public_archive_quarantine_root.iterdir())
        assert any(path.read_text(encoding="utf-8") == "{broken" for path in quarantined)


def test_archive_retry_confirmed_missing_receipt_returns_conflict_instead_of_stale_written(tmp_path, monkeypatch):
    """A concurrent forget that removed a written receipt must not let error handling report it as written."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_commit(self, receipt, **kwargs)

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        assert first.json()["archive_status"] == "written"
        assert store.has_staged_public_archive(payload["end_receipt_id"])

        fail_commit["value"] = False
        original_has_pending = NumericV2ArchiveStore.has_pending_public_archive
        removed = {"done": False}

        def remove_after_initial_check(self, receipt):
            pending = original_has_pending(self, receipt)
            if not removed["done"]:
                self._receipt_path(receipt["receipt_id"]).unlink()
                removed["done"] = True
            return pending

        monkeypatch.setattr(NumericV2ArchiveStore, "has_pending_public_archive", remove_after_initial_check)
        retried = client.post("/api/theater-numeric/session/archive", json=payload)
    assert retried.status_code == 409, retried.text
    assert retried.json() == {"ok": False, "reason": "numeric_end_receipt_not_found"}


def test_archive_memory_call_releases_character_lock_and_keeps_concurrent_rename(tmp_path, monkeypatch):
    """A rename that lands during the memory round trip must survive the final receipt write."""
    store = NumericV2ArchiveStore(tmp_path / "theater")
    observed = {}

    async def post(url, **kwargs):
        observed["character_lock"] = numeric_theater_router.character_config_mutation_lock.locked()
        observed["memory_operation_lock"] = numeric_theater_router._memory_operation_lock(
            numeric_theater_router.get_config_manager(), "numeric_v2_contract",
        ).locked()
        # With the global lock free, a character rename can rewrite the display name now.
        async with numeric_theater_router.character_config_mutation_lock:
            receipt = store.load(observed["receipt_id"])
            store._write(store._receipt_path(observed["receipt_id"]), {**receipt, "catgirl_name": "改名猫娘"})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        observed["receipt_id"] = payload["end_receipt_id"]
        response = client.post("/api/theater-numeric/session/archive", json=payload)
    assert response.status_code == 200 and response.json()["status"] == "written"
    assert observed["character_lock"] is False
    assert observed["memory_operation_lock"] is True
    receipt = store.load(payload["end_receipt_id"])
    assert receipt["status"] == "written"
    assert receipt["catgirl_name"] == "改名猫娘"


def test_archive_aborts_when_character_deletion_removes_receipt_during_memory_call(tmp_path, monkeypatch):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    observed = {}

    async def post(url, **kwargs):
        store._receipt_path(observed["receipt_id"]).unlink()
        store.discard_staged_public_archive(observed["receipt_id"])
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        observed["receipt_id"] = payload["end_receipt_id"]
        response = client.post("/api/theater-numeric/session/archive", json=payload)
    assert response.status_code == 409
    assert response.json()["reason"] == "numeric_archive_state_changed"
    assert store.load(payload["end_receipt_id"]) is None
    assert store.list_public_archives(story_id="numeric_v2_contract") == []


def test_skip_after_archive_timeout_retracts_possibly_committed_summary(tmp_path, monkeypatch):
    """The memory service may commit an archive the theater timed out on; skip takes it back."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []
    retract_ok = {"value": False}

    async def post(url, **kwargs):
        calls.append((url, kwargs.get("json")))
        if url.endswith("/cache/%E6%B5%8B%E8%AF%95%E7%8C%AB%E5%A8%98"):
            # The memory service keeps running and commits after the client gave up.
            raise TimeoutError("memory service slow")
        if url.endswith("/theater/retract"):
            observed_lock["character"] = numeric_theater_router.character_config_mutation_lock.locked()
            if not retract_ok["value"]:
                return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {})
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        raise AssertionError(url)

    observed_lock = {}
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        timed_out = client.post("/api/theater-numeric/session/archive", json=payload)
        assert timed_out.status_code == 502
        assert store.load(payload["end_receipt_id"])["status"] == "pending"
        assert store.has_staged_public_archive(payload["end_receipt_id"])

        skip_payload = {key: payload[key] for key in ("story_id", "session_id", "revision", "end_receipt_id")}
        failed_skip = client.post("/api/theater-numeric/session/archive/skip", json=skip_payload)
        # Retract failed: nothing local changes, so the player can retry or remember instead.
        assert failed_skip.status_code == 502
        assert store.load(payload["end_receipt_id"])["status"] == "pending"
        assert store.has_staged_public_archive(payload["end_receipt_id"])

        retract_ok["value"] = True
        skipped = client.post("/api/theater-numeric/session/archive/skip", json=skip_payload)

    assert skipped.status_code == 200, skipped.text
    assert skipped.json() == {"ok": True, "status": "skipped"}
    assert store.load(payload["end_receipt_id"])["status"] == "skipped"
    assert not store.has_staged_public_archive(payload["end_receipt_id"])
    retracts = [body for url, body in calls if url.endswith("/theater/retract")]
    caches = [body for url, body in calls if "/cache/" in url]
    # The timed-out write was attempt 1; the retract fences it by request id and
    # attempt number so a late landing of that write is dropped by the memory server.
    assert caches[-1]["idempotency_key"] == payload["archive_request_id"]
    assert caches[-1]["theater_archive_attempt"] == 1
    assert retracts[-1] == {
        "story_id": "numeric_v2_contract",
        "session_id": "gap_session",
        "archive_through_revision": 0,
        "archive_request_id": payload["archive_request_id"],
        "archive_attempt": 1,
    }
    # The memory round trip runs without the global character lock.
    assert observed_lock["character"] is False


def test_archive_attempts_are_numbered_and_retracted_memory_reply_is_a_failure(tmp_path, monkeypatch):
    """Each memory request gets a new attempt number; a "retracted" reply never commits."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    replies = [
        {"status": "retracted", "count": 0},
        {"status": "cached", "count": 1},
    ]
    attempts = []

    async def post(url, **kwargs):
        attempts.append(kwargs["json"]["theater_archive_attempt"])
        reply = replies.pop(0)
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: reply)

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        refused = client.post("/api/theater-numeric/session/archive", json=payload)
        assert refused.status_code == 502
        receipt = store.load(payload["end_receipt_id"])
        assert receipt["status"] == "pending" and receipt["archive_attempt"] == 1
        written = client.post("/api/theater-numeric/session/archive", json=payload)
    assert written.status_code == 200 and written.json()["status"] == "written"
    assert attempts == [1, 2]
    assert store.load(payload["end_receipt_id"])["archive_attempt"] == 2


def test_skip_without_archive_attempt_does_not_call_memory_service(tmp_path, monkeypatch):
    """A plain skip never needs the memory service (it may be offline)."""

    async def post(url, **kwargs):
        raise AssertionError(f"unexpected memory call: {url}")

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        skipped = client.post("/api/theater-numeric/session/archive/skip", json={
            key: payload[key] for key in ("story_id", "session_id", "revision", "end_receipt_id")
        })

    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "skipped"


def test_forget_memory_call_releases_character_lock_and_stops_after_character_deletion(tmp_path, monkeypatch):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "character_id": "character_" + "1" * 32}
    observed = {}

    async def post(url, **kwargs):
        if url.endswith("/theater/forget"):
            observed["character_lock"] = numeric_theater_router.character_config_mutation_lock.locked()
            # Character deletion removes the scoped forget intent with its files.
            store.complete_forget(scope["story_id"], scope["character_id"])
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        response = client.post("/api/theater-numeric/memory/forget", json=scope)
    assert observed["character_lock"] is False
    assert response.status_code == 409
    assert response.json()["reason"] == "catgirl_changed_requires_refresh"
    assert store.pending_forget(**scope) is None
    # Local cleanup stopped: the frozen receipt was neither deleted nor re-created as skipped.
    assert store.load(payload["end_receipt_id"])["status"] == "pending"


@pytest.mark.parametrize(("added_fact", "expected_status"), [
    # Background reflection promotion adds free-text relationship notes the Actor never sees.
    ("主人最近常在晚上来找她聊天。", 200),
    # A style field is part of the Actor prompt, so a turn generated without it must retry.
    ("口癖: 喵呜", 409),
])
def test_numeric_turn_only_retries_for_actor_visible_persona_changes(
    tmp_path, monkeypatch, added_fact, expected_status,
):
    persona_path = tmp_path / "memory" / "测试猫娘" / "persona.json"
    persona_path.parent.mkdir(parents=True)

    def write_persona(relationship_facts):
        persona_path.write_text(json.dumps({
            "neko": {"facts": [{"text": "性格: 安静而认真"}, {"text": "自称: 本喵"}]},
            "relationship": {"facts": [{"text": text} for text in relationship_facts]},
        }, ensure_ascii=False), encoding="utf-8")

    write_persona(["主人会给她带点心。"])
    client = _client(tmp_path, monkeypatch)
    captured = {}

    async def persona_update_during_actor(*args, **kwargs):
        captured["character_profile"] = kwargs.get("character_profile")
        write_persona(["主人会给她带点心。", added_fact])
        return _performance("我在听。")

    with client:
        assert client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "persona_mid_turn"},
        ).status_code == 200
        monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_turn", persona_update_during_actor)
        submitted = client.post("/api/theater-numeric/session/input", json={
            "story_id": "numeric_v2_contract", "session_id": "persona_mid_turn",
            "client_turn_id": "persona_mid_turn_1", "base_revision": 0, "message": "继续说吧。",
        })

    # Real relationship history is excluded at reading time, not merely hidden
    # by the later prompt projection; eligible style supplements still invalidate.
    assert "主人会给她带点心。" not in captured["character_profile"]
    assert "性格: 安静而认真" in captured["character_profile"]
    assert submitted.status_code == expected_status
    if expected_status == 409:
        assert submitted.json()["reason"] == "catgirl_profile_changed_requires_retry"
    else:
        assert submitted.json()["session"]["revision"] == 1


def _resume_play_and_end(client, scope, *, revision, lifecycle_revision, turn_id):
    resumed = client.post("/api/theater-numeric/session/resume", json={
        **scope, "base_revision": revision, "base_lifecycle_revision": lifecycle_revision,
    })
    assert resumed.status_code == 200, resumed.text
    played = client.post("/api/theater-numeric/session/input", json={
        **scope, "client_turn_id": turn_id, "base_revision": revision, "message": "我们接着说。",
    })
    assert played.status_code == 200, played.text
    ended = client.post("/api/theater-numeric/session/end", json={
        **scope, "base_revision": revision + 1, "base_lifecycle_revision": lifecycle_revision + 1,
    })
    assert ended.status_code == 200, ended.text
    return ended.json()


@pytest.mark.parametrize("final_choice", ["skip", "archive"])
def test_timed_out_archive_retraction_survives_resume_and_new_end_receipt(
    tmp_path, monkeypatch, final_choice,
):
    """A replaced receipt's possibly committed write is retracted by the next skip or archive."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []
    cache_replies = [None]  # the first /cache call times out; later ones succeed

    async def post(url, **kwargs):
        calls.append((url, kwargs.get("json")))
        if "/cache/" in url:
            if cache_replies:
                cache_replies.pop(0)
                raise TimeoutError("memory service slow")
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1})
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        raise AssertionError(url)

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        first = _ended_archive_payload(client)
        scope = {"story_id": first["story_id"], "session_id": first["session_id"]}
        assert client.post("/api/theater-numeric/session/archive", json=first).status_code == 502
        assert store.has_staged_public_archive(first["end_receipt_id"])

        second = _resume_play_and_end(client, scope, revision=0, lifecycle_revision=1, turn_id="after_timeout")
        assert second["end_receipt_id"] != first["end_receipt_id"]
        # The old receipt and its staged copy are gone, but the obligation moved on.
        assert store.load(first["end_receipt_id"]) is None
        assert not store.has_staged_public_archive(first["end_receipt_id"])
        second_payload = {**scope, "revision": 1, "end_receipt_id": second["end_receipt_id"]}
        if final_choice == "skip":
            response = client.post("/api/theater-numeric/session/archive/skip", json=second_payload)
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "skipped"
        else:
            response = client.post("/api/theater-numeric/session/archive", json={
                **second_payload, "archive_request_id": second["archive_request_id"],
            })
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "written"

    retracts = [body for url, body in calls if url.endswith("/theater/retract")]
    assert retracts == [{
        "story_id": "numeric_v2_contract",
        "session_id": "gap_session",
        "archive_through_revision": 0,
        "archive_request_id": first["archive_request_id"],
        "archive_attempt": 1,
    }]
    if final_choice == "archive":
        # The replaced range is taken back before the wider range is written.
        order = ["retract" if url.endswith("/theater/retract") else "cache" for url, _ in calls]
        assert order == ["cache", "retract", "cache"]


def test_archive_does_not_write_when_carried_retraction_fails(tmp_path, monkeypatch):
    """The wider range is never written while the replaced prefix might still be stored."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []

    async def post(url, **kwargs):
        calls.append(url)
        if "/cache/" in url:
            raise TimeoutError("memory service slow")
        return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        first = _ended_archive_payload(client)
        scope = {"story_id": first["story_id"], "session_id": first["session_id"]}
        assert client.post("/api/theater-numeric/session/archive", json=first).status_code == 502
        second = _resume_play_and_end(client, scope, revision=0, lifecycle_revision=1, turn_id="after_timeout")
        response = client.post("/api/theater-numeric/session/archive", json={
            **scope, "revision": 1, "end_receipt_id": second["end_receipt_id"],
            "archive_request_id": second["archive_request_id"],
        })

    assert response.status_code == 502
    assert [url.endswith("/theater/retract") for url in calls] == [False, True]
    receipt = store.load(second["end_receipt_id"])
    assert receipt["status"] == "pending"
    assert receipt["pending_retractions"][0]["archive_request_id"] == first["archive_request_id"]


def test_resume_chain_carries_every_unretracted_attempt(tmp_path):
    """Two resume/end cycles keep both older possibly committed attempts on the newest receipt."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    session = SimpleNamespace(
        session_id="chain_session",
        story_package_id="numeric_v2_contract",
        revision=1,
        catgirl_binding={"character_id": "character_" + "1" * 32, "catgirl_name": "测试猫娘"},
        forgotten_through_revision=-1,
    )
    first = store.create_or_get(session)
    first = store.update(first, status="pending", archive_attempt=2)
    store._write(store._staged_archive_path(first["receipt_id"]), {"session_id": "chain_session"})
    session.revision = 3
    second = store.create_or_get(session)
    # Attempted but never staged (crash before staging): still fenced, harmless if nothing landed.
    second = store.update(second, status="pending", archive_attempt=1)
    session.revision = 5
    third = store.create_or_get(session)

    assert third["pending_retractions"] == [
        {"archive_request_id": first["archive_request_id"], "archive_attempt": 2, "archive_through_revision": 1},
        {"archive_request_id": second["archive_request_id"], "archive_attempt": 1, "archive_through_revision": 3},
    ]
    # A skipped or written predecessor carries nothing: it was retracted or is wanted memory.
    third = store.update(third, status="skipped")
    session.revision = 7
    assert "pending_retractions" not in store.create_or_get(session)


def _unresolved_receipt(store, session_id, *, revision=1, attempt=1, status="pending", staged=True):
    session = SimpleNamespace(
        session_id=session_id,
        story_package_id="numeric_v2_contract",
        revision=revision,
        catgirl_binding={"character_id": "character_" + "1" * 32, "catgirl_name": "测试猫娘"},
        forgotten_through_revision=-1,
    )
    receipt = store.create_or_get(session)
    receipt = store.update(receipt, status=status, archive_attempt=attempt)
    if staged:
        store._write(store._staged_archive_path(receipt["receipt_id"]), {"session_id": session_id})
    return receipt


def test_restart_queues_the_retraction_of_a_timed_out_archive_and_skip_drains_it(tmp_path, monkeypatch):
    """Restart deletes the old receipt; its possibly landed write is retracted by the next skip."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []
    cache_replies = [None]

    async def post(url, **kwargs):
        calls.append((url, kwargs.get("json")))
        if "/cache/" in url and cache_replies:
            cache_replies.pop(0)
            raise TimeoutError("memory service slow")
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        raise AssertionError(url)

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        first = _ended_archive_payload(client)
        assert client.post("/api/theater-numeric/session/archive", json=first).status_code == 502
        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract", "session_id": "after_restart", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        assert store.load(first["end_receipt_id"]) is None
        assert not store.has_staged_public_archive(first["end_receipt_id"])
        # Restart never talks to the memory service; the obligation is queued on disk.
        assert not any(url.endswith("/theater/retract") for url, _ in calls)
        assert [intent["archive_request_id"] for intent in store.pending_retract_intents(
            character_id="character_" + "1" * 32,
        )] == [first["archive_request_id"]]

        ended = client.post("/api/theater-numeric/session/end", json={
            "story_id": "numeric_v2_contract", "session_id": "after_restart",
            "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        skipped = client.post("/api/theater-numeric/session/archive/skip", json={
            "story_id": "numeric_v2_contract", "session_id": "after_restart", "revision": 0,
            "end_receipt_id": ended.json()["end_receipt_id"],
        })
        assert skipped.status_code == 200, skipped.text

    retracts = [body for url, body in calls if url.endswith("/theater/retract")]
    assert retracts == [{
        "story_id": "numeric_v2_contract",
        "session_id": "gap_session",
        "archive_through_revision": 0,
        "archive_request_id": first["archive_request_id"],
        "archive_attempt": 1,
    }]
    assert store.pending_retract_intents(character_id="character_" + "1" * 32) == []


def test_failed_queued_retraction_stays_queued_without_blocking_the_request(tmp_path, monkeypatch):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []

    async def post(url, **kwargs):
        calls.append(url)
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        store.queue_retractions(_unresolved_receipt(store, "old_session"))
        archived = client.post("/api/theater-numeric/session/archive", json=payload)
        assert archived.status_code == 200, archived.text

    assert [url.endswith("/theater/retract") for url in calls] == [True, False]
    assert len(store.pending_retract_intents(character_id="character_" + "1" * 32)) == 1


def test_startup_cleanup_queues_unresolved_receipts_but_not_decided_or_inherited_ones(tmp_path):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    gone = _unresolved_receipt(store, "quarantined_session", attempt=2)
    writing = _unresolved_receipt(store, "crashed_session", attempt=1, status="writing", staged=False)
    written = _unresolved_receipt(store, "written_session", status="written")
    skipped = _unresolved_receipt(store, "skipped_session", status="skipped", staged=False)
    # A live session whose older receipt was replaced: the successor inherits it.
    superseded = _unresolved_receipt(store, "live_session", revision=1)
    live_session = SimpleNamespace(
        session_id="live_session", story_package_id="numeric_v2_contract", revision=3,
        catgirl_binding={"character_id": "character_" + "1" * 32, "catgirl_name": "测试猫娘"},
        forgotten_through_revision=-1,
    )
    successor = store.create_or_get(live_session)
    assert successor["pending_retractions"][0]["archive_request_id"] == superseded["archive_request_id"]
    # Crash before the superseded files were removed: the orphan is still on disk.
    store._write(store._receipt_path(superseded["receipt_id"]), superseded)
    # A live session whose pointer is corrupt leaves its receipt unreferenced.
    orphaned = _unresolved_receipt(store, "corrupt_pointer_session")
    store._session_path("corrupt_pointer_session").write_text("{", encoding="utf-8")

    store.cleanup_receipts({"live_session", "corrupt_pointer_session"})

    queued = {
        intent["archive_request_id"]: intent
        for intent in store.pending_retract_intents(character_id="character_" + "1" * 32)
    }
    assert set(queued) == {
        gone["archive_request_id"], writing["archive_request_id"], orphaned["archive_request_id"],
    }
    assert queued[gone["archive_request_id"]]["archive_attempt"] == 2
    assert queued[gone["archive_request_id"]]["session_id"] == "quarantined_session"
    assert written["archive_request_id"] not in queued and skipped["archive_request_id"] not in queued
    assert store.load(gone["receipt_id"]) is None
    assert not store.has_staged_public_archive(gone["receipt_id"])


def test_queued_retraction_keeps_the_highest_attempt_and_survives_a_stale_completion(tmp_path):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt = _unresolved_receipt(store, "requeued", attempt=1)
    store.queue_retractions(receipt)
    stale = store.pending_retract_intents(character_id="character_" + "1" * 32)[0]
    store.queue_retractions({**receipt, "archive_attempt": 3})
    store.queue_retractions(receipt)

    assert store.complete_retract_intent(stale) is False
    [current] = store.pending_retract_intents(character_id="character_" + "1" * 32)
    assert current["archive_attempt"] == 3
    assert store.complete_retract_intent(current) is True
    assert store.pending_retract_intents(character_id="character_" + "1" * 32) == []
    assert store.pending_retract_intents(character_id="character_" + "2" * 32) == []


def test_carried_retraction_still_orders_by_a_readable_revision(tmp_path):
    """A damaged range must not drop the obligation while ``revision`` still bounds the attempt."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt = _unresolved_receipt(store, "carried_range_session", attempt=2)

    assert store._carried_retractions({**receipt, "archive_through_revision": "?"}) == [{
        "archive_request_id": receipt["archive_request_id"],
        "archive_attempt": 2,
        "archive_through_revision": 1,
    }]
    # A negative number names no version and the retract endpoint refuses it: the obligation is
    # dropped instead of carried into a queue entry that can never be delivered.
    assert store._carried_retractions({**receipt, "archive_through_revision": "?", "revision": -1}) == []
    # Nothing names the version any more: the obligation is dropped instead of guessed.
    assert store._carried_retractions({**receipt, "archive_through_revision": "?", "revision": "?"}) == []
    # An inherited entry is filtered by the same rule: a negative version it already carries would
    # be re-sent by every drain and refused by the endpoint without ever being delivered.
    inherited = store._carried_retractions({
        **receipt,
        "pending_retractions": [
            {"archive_request_id": "inherited_negative", "archive_attempt": 1, "archive_through_revision": -1},
            {"archive_request_id": "inherited_valid", "archive_attempt": 1, "archive_through_revision": 2},
        ],
    })
    assert [item["archive_request_id"] for item in inherited] == [
        "inherited_valid",
        receipt["archive_request_id"],
    ]


def test_story_forget_drains_queued_retractions(tmp_path, monkeypatch):
    store = NumericV2ArchiveStore(tmp_path / "theater")
    calls = []

    async def post(url, **kwargs):
        calls.append(url.rsplit("/", 1)[-1])
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with _client(tmp_path, monkeypatch) as client:
        _ended_archive_payload(client)
        store.queue_retractions(_unresolved_receipt(store, "old_session"))
        forgot = client.post("/api/theater-numeric/memory/forget", json={
            "story_id": "numeric_v2_contract", "character_id": "character_" + "1" * 32,
        })
        assert forgot.status_code == 200, forgot.text

    # The queued intent is drained first; the synthetic receipt it came from is
    # still on disk and unresolved, so forget fences it once more (idempotent).
    assert calls == ["retract", "retract", "forget"]
    assert store.pending_retract_intents(character_id="character_" + "1" * 32) == []


@pytest.mark.asyncio
async def test_queued_retraction_rechecks_cast_identity_before_each_send(monkeypatch):
    binding = {"character_id": "character_" + "1" * 32, "catgirl_name": "小葵"}
    intents = [
        {"archive_request_id": "queued_1", "archive_attempt": 1},
        {"archive_request_id": "queued_2", "archive_attempt": 1},
    ]
    seen = []
    admitted = iter([False, True])

    class _Store:
        def pending_retract_intents(self, **kwargs):
            return list(intents)

        def complete_retract_intent(self, intent):
            return True

        async def mutate(self, operation, intent):
            operation(intent)

    async def noop(*args, **kwargs):
        return None

    async def fake_retract(current, receipt, *, cast_authorized):
        seen.append(cast_authorized)
        return "ok"

    monkeypatch.setattr(numeric_theater_router, "_assert_numeric_writable", noop)
    monkeypatch.setattr(numeric_theater_router, "_refreshed_retraction_binding", lambda _cm, value: dict(value))
    monkeypatch.setattr(
        numeric_theater_router,
        "_resolved_retraction_binding",
        lambda _cm, value: {**binding, **value},
    )
    monkeypatch.setattr(numeric_theater_router, "_admitted_through_casting", lambda _cm, _binding: next(admitted))
    monkeypatch.setattr(numeric_theater_router, "_retract_archived_episode", fake_retract)

    drained = await numeric_theater_router._drain_queued_retractions(
        None, _Store(), binding, cast_authorized=False,
    )
    assert drained == binding
    assert seen == [False, True]


@pytest.mark.asyncio
async def test_forgotten_attempt_retraction_rechecks_cast_identity_before_each_send(monkeypatch):
    binding = {"character_id": "character_" + "2" * 32, "catgirl_name": "小葵"}
    obligations = [
        {"archive_request_id": "forgotten_1", "archive_attempt": 1},
        {"archive_request_id": "forgotten_2", "archive_attempt": 2},
    ]
    seen = []
    admitted = iter([False, True])

    async def fake_retract(current, receipt, *, cast_authorized):
        seen.append(cast_authorized)
        return "ok"

    monkeypatch.setattr(numeric_theater_router, "_refreshed_retraction_binding", lambda _cm, value: dict(value))
    monkeypatch.setattr(
        numeric_theater_router,
        "_resolved_retraction_binding",
        lambda _cm, value: {**binding, **value},
    )
    monkeypatch.setattr(numeric_theater_router, "_admitted_through_casting", lambda _cm, _binding: next(admitted))
    monkeypatch.setattr(numeric_theater_router, "_retract_archived_episode", fake_retract)

    await numeric_theater_router._retract_forgotten_attempts(
        None, binding, obligations, cast_authorized=False,
    )
    assert seen == [False, True]


def test_session_reads_report_a_retryable_status_when_the_receipt_store_cannot_be_read(tmp_path, monkeypatch):
    """An unreadable receipt store is unknown, not empty: answering without the receipt clears the prompt."""

    scope = {"story_id": "numeric_v2_contract", "session_id": "read_receipt_unknown"}

    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        assert client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).status_code == 200
        original_pending_forget = NumericV2ArchiveStore.pending_forget

        def failing_pending_forget(self, *args, **kwargs):
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed")

        # A failure before the snapshot exists must not fall through to a response built from unbound
        # locals (that raised UnboundLocalError, i.e. a 500, instead of the domain status).
        monkeypatch.setattr(NumericV2ArchiveStore, "pending_forget", failing_pending_forget)
        blocked = client.get(f"/api/theater-numeric/session/active?story_id={scope['story_id']}")
        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["reason"] == "numeric_end_receipt_read_failed"

        # The same for a failure while repairing the ending receipt of a readable snapshot.
        monkeypatch.setattr(NumericV2ArchiveStore, "pending_forget", original_pending_forget)

        async def failing_pending(config_manager, receipt):
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed")

        monkeypatch.setattr(numeric_theater_router, "_archive_public_pending", failing_pending)
        blocked = client.get(f"/api/theater-numeric/session/active?story_id={scope['story_id']}")
        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["reason"] == "numeric_end_receipt_read_failed"
        blocked = client.get(
            f"/api/theater-numeric/session/{scope['session_id']}?story_id={scope['story_id']}"
        )
        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["reason"] == "numeric_end_receipt_read_failed"


def test_start_rechecks_the_cold_archive_inside_the_commit_lock(tmp_path, monkeypatch):
    """Another window can archive and replace this id while the opening generates; the commit must notice."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    raced = "raced_during_opening_session"

    with _client(tmp_path, monkeypatch) as client:
        previous_opening = numeric_theater_router.NumericV2Actor.generate_opening

        async def opening_after_another_window_archived(*args, **kwargs):
            # Another window finished this same id and archived it while this opening was generating.
            store._write(store._public_archive_path(raced), {
                "schema": "neko.theater.numeric.v2.public-archive",
                "story_id": "numeric_v2_contract",
                "session_id": raced,
                "character_id": "character_" + "4" * 32,
                "catgirl_name": "小葵",
                "revision": 1,
                "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
                "turns": [],
            })
            return await previous_opening(*args, **kwargs)

        monkeypatch.setattr(
            numeric_theater_router.NumericV2Actor, "generate_opening",
            opening_after_another_window_archived,
        )
        started = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract",
            "session_id": raced,
        })

        assert started.status_code == 409, started.text
        assert started.json()["reason"] == "numeric_session_id_already_archived"
        assert list((tmp_path / "theater" / "numeric_v2").glob(f"sessions/{raced}.json")) == []
        assert store.has_public_archive(raced) is True


def test_numeric_successor_receipt_keeps_a_backfilled_cold_archive_behind_the_confirmed_revision(tmp_path):
    """A legacy backfill can hold turns memory never confirmed; the cold archive may not credit them."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "successor_backfilled_beyond_confirmed"
    character_id = "character_successor_backfilled_beyond_confirmed"
    binding = {"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"}
    opening_performed_at = "2026-12-20T00:00:00+00:00"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_backfilled_beyond_confirmed",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store._write(store._receipt_path("theater_end_" + "6" * 40), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": "theater_end_" + "6" * 40,
        "story_id": "story_successor_backfilled_beyond_confirmed",
        "session_id": session_id,
        "revision": 1,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "status": "written",
        "archive_through_revision": 1,
    })
    # A pre-upgrade reopen backfilled this archive from the whole revision-2 Session before its
    # replacement, so it holds revision 2 while memory only confirmed revision 1.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_successor_backfilled_beyond_confirmed",
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    successor = store.create_or_get(session(2))

    # Revision 2 stays unarchived, so the player can still save it instead of losing it as skipped.
    assert successor["archive_from_revision"] == 2
    assert successor["include_opening"] is False
    assert successor["status"] == "pending"
    assert store._read(store._session_path(session_id))["archived_through_revision"] == 1


def test_numeric_public_archive_commit_does_not_reuse_another_performances_version(tmp_path):
    """The same id, story and revision from another performance must not consume this staged copy."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "commit_reused_id_other_performance"
    binding = {"character_id": "character_commit_reused_id", "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(opening_performed_at: str):
        return SimpleNamespace(
            story_package_id="story_commit_reused_id",
            session_id=session_id,
            revision=1,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "新的开场。"},
            performance_history=(
                {
                    "revision": 1,
                    "performed_at": "2026-12-21T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "本场第一幕"}]},
                },
            ),
        )

    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_commit_reused_id",
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小葵",
        "revision": 1,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    receipt = store.create_or_get(session("2026-12-21T00:00:00+00:00"))
    store.stage_public_archive(
        receipt=receipt, title="本场", session=session("2026-12-21T00:00:00+00:00"), ending=None,
    )
    receipt = store.update(receipt, status="written")

    assert store.commit_staged_public_archive(receipt).status == "not_pointed"
    # Nothing here was saved: the other performance keeps the slot and this staged copy is the only
    # cold copy of these turns, so reporting the commit as done would lose it.
    assert store._staged_archive_path(str(receipt["receipt_id"])).exists() is True
    published = store._read(store._public_archive_path(session_id))
    assert published["opening"]["performed_at"] == "2026-12-19T00:00:00+00:00"
    assert published["turns"] == []


def test_numeric_public_archive_commit_keeps_a_staged_copy_under_a_foreign_characters_copy(tmp_path):
    """A legacy copy carries no opening clock, so its character alone decides whether it covers this one."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "commit_foreign_character_session"
    story_id = "story_commit_foreign_character"

    def session(character_id: str, revision: int):
        return SimpleNamespace(
            story_package_id=story_id,
            session_id=session_id,
            revision=revision,
            catgirl_binding={"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"},
            opening_performed_at="2026-12-21T00:00:00+00:00",
            opening_performance={"performance": "新的开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-21T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    def write_foreign(revision: int):
        store._write(store._public_archive_path(session_id), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": story_id,
            "session_id": session_id,
            "character_id": "character_foreign_a",
            "catgirl_name": "小葵",
            "revision": revision,
            "turns": [{"revision": 1, "performance": {"parts": [{"type": "text", "text": "旧场"}]}}],
        })

    for foreign_revision in (2, 1):
        write_foreign(foreign_revision)
        binding = {"character_id": "character_foreign_b", "catgirl_name": "小葵", "player_address": "哥哥"}
        staged_session = session("character_foreign_b", 1)
        receipt = store.create_or_get(staged_session)
        store.stage_public_archive(receipt=receipt, title="本场", session=staged_session, ending=None)

        assert store.commit_staged_public_archive(receipt).status == "not_pointed"
        assert store._staged_archive_path(str(receipt["receipt_id"])).exists() is True
        published = store._read(store._public_archive_path(session_id))
        assert published["character_id"] == "character_foreign_a"
        assert "旧场" in json.dumps(published["turns"], ensure_ascii=False)
        assert published["revision"] == foreign_revision
        store._session_path(session_id).unlink(missing_ok=True)
        store._public_archive_path(session_id).unlink(missing_ok=True)
        for leftover in store.root.glob("theater_end_*.json"):
            leftover.unlink(missing_ok=True)


def test_numeric_public_archive_commit_records_its_confirmation_on_a_backfilled_copy(tmp_path):
    """A copy written by a legacy backfill carries no confirmation; publishing over it must add one."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "commit_backfilled_copy_session"
    story_id = "story_commit_backfilled_copy"
    binding = {"character_id": "character_backfilled", "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(revision: int):
        return SimpleNamespace(
            story_package_id=story_id,
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at="2026-12-21T00:00:00+00:00",
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-21T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    receipt = store.create_or_get(session(2))
    store.write_public_archive(title="已回填", session=session(2), ending=None)
    public_path = store._public_archive_path(session_id)
    backfilled = store._read(public_path)
    backfilled.pop("confirmed_revision", None)
    store._write(public_path, backfilled)
    store.stage_public_archive(receipt=receipt, title="本场", session=session(2), ending=None)

    assert store.commit_staged_public_archive(receipt).status == "complete"
    published = store._read(public_path)
    # The confirmation is durable on the copy itself: an older surviving receipt cannot pull the
    # watermark back once the pointer is lost.
    assert published["confirmed_revision"] == 2
    assert [turn["revision"] for turn in published["turns"]] == [1, 2]

    store.cleanup_receipts({session_id})
    store._session_path(session_id).unlink(missing_ok=True)
    rebuilt = store.create_or_get(session(2))
    assert rebuilt["archive_from_revision"] == 3
    assert rebuilt["status"] == "skipped"
    assert rebuilt.get("include_opening") is False


def test_newest_written_receipt_for_session_ignores_another_characters_newer_receipt(tmp_path):
    """A higher revision of another character on the reused id must not shadow this character's watermark."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "newest_receipt_character_scope"

    def write_receipt(character_id: str, revision: int):
        receipt_id = "theater_end_" + hashlib.sha256(
            (session_id + character_id + str(revision)).encode("utf-8")
        ).hexdigest()[:40]
        store._write(store._receipt_path(receipt_id), {
            "schema": "neko.theater.numeric.v2.end-receipt",
            "receipt_id": receipt_id,
            "story_id": "story_newest_receipt_scope",
            "session_id": session_id,
            "revision": revision,
            "character_id": character_id,
            "catgirl_name": "小葵",
            "status": "written",
            "archive_through_revision": revision,
            "include_opening": False,
        })

    write_receipt("character_scope_a", 3)
    write_receipt("character_scope_b", 1)

    assert store.newest_written_receipt_for_session(session_id)["revision"] == 3
    scoped = store.newest_written_receipt_for_session(session_id, character_id="character_scope_b")
    assert scoped["revision"] == 1
    assert scoped["character_id"] == "character_scope_b"


def test_receipt_adoption_refuses_a_reused_id_of_another_performance(tmp_path):
    """The receipt name omits the opening clock, so another performance maps here and must not be overwritten."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "receipt_adoption_other_performance"
    binding = {"character_id": "character_adoption", "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(opening_performed_at: str):
        return SimpleNamespace(
            story_package_id="story_receipt_adoption",
            session_id=session_id,
            revision=1,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=(),
        )

    first = store.create_or_get(session("2026-12-19T00:00:00+00:00"))
    store.update(first, status="written")
    store._session_path(session_id).unlink(missing_ok=True)

    with pytest.raises(NumericV2ArchiveError) as refused:
        store.create_or_get(session("2026-12-21T00:00:00+00:00"))

    assert "numeric_end_receipt_identity_conflict" in str(refused.value)
    stored = store.load(str(first["receipt_id"]))
    assert stored["opening_performed_at"] == "2026-12-19T00:00:00+00:00"


def test_no_pointer_recovery_reads_every_receipt_before_restoring_the_pointer(tmp_path, monkeypatch):
    """One unreadable staged receipt must abort before a lower one is published over the lost pointer."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "recovery_strict_scan_session"
    binding = {"character_id": "character_strict_scan", "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_recovery_strict_scan",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at="2026-12-21T00:00:00+00:00",
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-21T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    second = dict(first)
    second["receipt_id"] = "theater_end_" + "c" * 40
    second["revision"] = 2
    second["archive_through_revision"] = 2
    store._write(store._receipt_path(second["receipt_id"]), second)
    store.stage_public_archive(receipt=second, title="第二版", session=session(2), ending=None)
    second = store.update(second, status="written")
    store._session_path(session_id).unlink(missing_ok=True)

    unreadable_path = store._receipt_path(second["receipt_id"])
    original_read = store._read

    def flaky_read(path):
        if path == unreadable_path:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("locked")
        return original_read(path)

    monkeypatch.setattr(store, "_read", flaky_read)

    with pytest.raises(NumericV2ArchiveError):
        store.create_or_get(session(3))

    # Nothing may have been published or re-pointed: the retry has to publish both versions in order.
    assert store._session_path(session_id).exists() is False
    assert store.has_public_archive(session_id) is False
    assert store._receipt_path(first["receipt_id"]).exists() is True
    assert store._staged_archive_path(first["receipt_id"]).exists() is True


def test_session_id_is_claimed_by_a_pointer_receipt_staged_copy_or_archive(tmp_path):
    """Reuse is refused while any record of the previous performance still owns the id."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "claimed_session_id"
    receipt_id = "theater_end_" + "b" * 40

    assert store.session_id_is_claimed(session_id) is False
    store._write(store._session_path(session_id), {"receipt_id": receipt_id, "archived_through_revision": 1})
    assert store.session_id_is_claimed(session_id) is True
    store._session_path(session_id).unlink()
    store._write(store._staged_archive_path(receipt_id), {
        "session_id": session_id,
        "revision": 1,
        "turns": [],
    })
    assert store.session_id_is_claimed(session_id) is True
    store._staged_archive_path(receipt_id).unlink()
    store._write(store._receipt_path(receipt_id), {
        "receipt_id": receipt_id,
        "session_id": session_id,
        "revision": 1,
        "status": "written",
    })
    assert store.session_id_is_claimed(session_id) is True
    store._receipt_path(receipt_id).unlink()
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_claimed_session",
        "session_id": session_id,
        "character_id": "character_claimed",
        "revision": 1,
        "turns": [],
    })
    assert store.session_id_is_claimed(session_id) is True


def test_start_refuses_a_session_id_whose_receipt_or_staged_copy_survives(tmp_path, monkeypatch):
    """A performance that only reached the receipt or staged stage still owns the id."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    reused = "reused_written_receipt_session"
    receipt_id = "theater_end_" + hashlib.sha256(reused.encode("utf-8")).hexdigest()[:40]
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": receipt_id,
        "story_id": "numeric_v2_contract",
        "session_id": reused,
        "revision": 1,
        "character_id": "character_" + "1" * 32,
        "catgirl_name": "小葵",
        "status": "written",
        "archive_through_revision": 1,
        "include_opening": False,
    })
    # A published copy keeps the receipt: maintenance prunes a receipt that owns nothing.
    store._write(store._staged_archive_path(receipt_id), {
        "session_id": reused,
        "story_id": "numeric_v2_contract",
        "revision": 1,
        "turns": [],
    })

    with _client(tmp_path, monkeypatch) as client:
        started = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract",
            "session_id": reused,
        })
        assert started.status_code == 409, started.text
        assert started.json()["reason"] == "numeric_session_id_already_archived"
        store._receipt_path(receipt_id).unlink()
        store._write(store._staged_archive_path(receipt_id), {
            "session_id": reused,
            "story_id": "numeric_v2_contract",
            "revision": 1,
            "turns": [],
        })

        staged_owner = client.post("/api/theater-numeric/session/start", json={
            "story_id": "numeric_v2_contract",
            "session_id": reused,
        })

        assert staged_owner.status_code == 409, staged_owner.text
        assert staged_owner.json()["reason"] == "numeric_session_id_already_archived"

    assert store.has_public_archive(reused) is False
    assert list((tmp_path / "theater" / "numeric_v2").glob("sessions/*.json")) == []


def test_restart_keeps_the_old_session_when_the_cold_archive_belongs_to_another_performance(tmp_path, monkeypatch):
    """Backfilling the old Session must not overwrite a readable copy another performance owns."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_conflict_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        receipt = store.load(ended.json()["end_receipt_id"])
        store.update(receipt, status="written")
        store._write(store._public_archive_path(scope["session_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": "character_" + "9" * 32,
            "catgirl_name": "小葵",
            "revision": 2,
            "turns": [],
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_conflict_target", "replace_existing": True,
        })

        assert restarted.status_code == 409, restarted.text
        assert restarted.json()["reason"] == "numeric_public_archive_conflict"
        assert store.has_public_archive(scope["session_id"]) is True
        assert store._session_path(scope["session_id"]).is_file() is True
        assert store.load(ended.json()["end_receipt_id"])["status"] == "written"



def test_numeric_public_archive_commit_finishes_when_the_staged_copy_cannot_be_deleted(tmp_path, monkeypatch):
    """An undeletable staged file is leftover storage; it must not block the next ending's receipt."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {"character_id": "character_commit_staged_locked", "catgirl_name": "小葵", "player_address": "哥哥"}

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_commit_staged_locked",
            session_id="commit_staged_locked_session",
            revision=revision,
            catgirl_binding=binding,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="第一版", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    staged = store._staged_archive_path(str(receipt["receipt_id"]))
    original_unlink = Path.unlink

    def locked_unlink(self, *args, **kwargs):
        if self == staged:
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_unlink)

    assert store.commit_staged_public_archive(receipt).status == "complete"
    assert store._read(store._public_archive_path("commit_staged_locked_session"))["revision"] == 1
    assert staged.exists() is True


def test_cleanup_receipts_aborts_when_the_receipt_directory_cannot_be_listed(tmp_path, monkeypatch):
    """``Path.glob`` reports an unlistable directory as empty; cleanup must not delete on that."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {"character_id": "character_cleanup_unlistable", "catgirl_name": "小葵", "player_address": "哥哥"}
    store.root.mkdir(parents=True, exist_ok=True)
    receipt = store.create_or_get(SimpleNamespace(
        story_package_id="story_cleanup_unlistable",
        session_id="cleanup_unlistable_session",
        revision=1,
        catgirl_binding=binding,
        opening_performance={"performance": "开场。"},
        performance_history=(),
    ))
    store.stage_public_archive(receipt=receipt, title="存档", session=SimpleNamespace(
        story_package_id="story_cleanup_unlistable",
        session_id="cleanup_unlistable_session",
        revision=1,
        catgirl_binding=binding,
        opening_performance={"performance": "开场。"},
        performance_history=(),
    ), ending=None)
    receipt = store.update(receipt, status="written")
    pointer_path = store._session_path("cleanup_unlistable_session")
    receipt_path = store._receipt_path(str(receipt["receipt_id"]))
    staged_path = store._staged_archive_path(str(receipt["receipt_id"]))
    real_scandir = os.scandir

    def guarded_scandir(path="."):
        if Path(path) == store.root:
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr("services.theater.numeric_v2_archive.os.scandir", guarded_scandir)

    with pytest.raises(NumericV2ArchiveError) as excinfo:
        store.cleanup_receipts({"another_session"})

    assert str(excinfo.value) == "numeric_end_receipt_read_failed"
    # Nothing may be removed on an enumeration that never happened.
    assert pointer_path.exists() is True
    assert receipt_path.exists() is True
    assert staged_path.exists() is True


def test_numeric_successor_receipt_credits_a_published_archive_beyond_an_older_surviving_receipt(tmp_path):
    """A published version is bounded by its own recorded confirmation, not by an older receipt."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "successor_published_beyond_older_receipt"
    character_id = "character_successor_published_beyond"
    binding = {"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"}
    opening_performed_at = "2026-12-20T00:00:00+00:00"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_published_beyond",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    # Revision 2 was saved normally, so this copy records the version memory confirmed; the receipt
    # that confirmed it is gone and only the revision-1 receipt survived the pointer loss.
    store._write(store._receipt_path("theater_end_" + "7" * 40), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": "theater_end_" + "7" * 40,
        "story_id": "story_successor_published_beyond",
        "session_id": session_id,
        "revision": 1,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "status": "written",
        "archive_through_revision": 1,
    })
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_successor_published_beyond",
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "revision": 2,
        "confirmed_revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    successor = store.create_or_get(session(2))

    assert successor["archive_from_revision"] == 3
    assert successor["include_opening"] is False
    assert successor["status"] == "skipped"
    assert store._read(store._session_path(session_id))["archived_through_revision"] == 2


def test_cleanup_receipts_keeps_the_receipt_bounding_a_backfilled_archive(tmp_path):
    """Deleting that receipt would let the next recovery credit turns memory never confirmed."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "cleanup_bounds_backfilled_archive"
    character_id = "character_cleanup_bounds_backfilled"
    binding = {"character_id": character_id, "catgirl_name": "小葵", "player_address": "哥哥"}
    opening_performed_at = "2026-12-20T00:00:00+00:00"
    receipt_id = "theater_end_" + "8" * 40

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_cleanup_bounds_backfilled",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": "2026-12-20T00:00:00+00:00",
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": receipt_id,
        "story_id": "story_cleanup_bounds_backfilled",
        "session_id": session_id,
        "revision": 1,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "status": "written",
        "archive_through_revision": 1,
    })
    # The pre-upgrade reopen backfilled revision 2 into the cold archive while memory stopped at 1,
    # and that copy carries no confirmation of its own.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_cleanup_bounds_backfilled",
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小葵",
        "revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    assert store.cleanup_receipts(set())["receipts_removed"] == 0
    assert store._receipt_path(receipt_id).is_file() is True

    # Revision 2 therefore stays unarchived, and the player can still save it.
    successor = store.create_or_get(session(2))

    assert successor["archive_from_revision"] == 2
    assert successor["status"] == "pending"
    assert successor["include_opening"] is False


def test_numeric_public_archive_commit_keeps_a_newer_archive_from_another_performance(tmp_path):
    """A newer archive that belongs to another performance must not consume this staged copy."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "commit_reused_id_newer_other_performance"
    binding = {
        "character_id": "character_commit_reused_id_newer",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }
    opening_performed_at = "2026-12-21T00:00:00+00:00"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_commit_reused_id_newer",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "本场开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": opening_performed_at,
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "本场第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_commit_reused_id_newer",
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小葵",
        "revision": 2,
        "confirmed_revision": 2,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    staged = store._staged_archive_path(str(receipt["receipt_id"]))

    assert store.commit_staged_public_archive(receipt).status == "not_pointed"
    # The other performance's archive stays, and this performance's only cold copy is kept.
    published = store._read(store._public_archive_path(session_id))
    assert published["opening"]["performed_at"] == "2026-12-19T00:00:00+00:00"
    assert "本场第1幕" not in json.dumps(published, ensure_ascii=False)
    assert staged.is_file() is True


def test_numeric_successor_handoff_finishes_when_the_stale_receipt_cannot_be_deleted(tmp_path, monkeypatch):
    """The successor and its pointer are already written; a leftover file must not fail the call."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "successor_handoff_locked"
    binding = {"character_id": "character_successor_handoff_locked", "catgirl_name": "小葵", "player_address": "哥哥"}
    opening_performed_at = "2026-12-20T00:00:00+00:00"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_handoff_locked",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": opening_performed_at,
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "第%d幕内容" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="第一版", session=session(1), ending=None)
    first = store.update(first, status="written")
    assert store.commit_staged_public_archive(first).status == "complete"
    stale = store._receipt_path(str(first["receipt_id"]))
    original_unlink = Path.unlink

    def locked_unlink(self, *args, **kwargs):
        if self == stale:
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_unlink)

    successor = store.create_or_get(session(2))

    assert successor["receipt_id"] != first["receipt_id"]
    assert store._read(store._session_path(session_id))["receipt_id"] == successor["receipt_id"]
    assert store.load(str(successor["receipt_id"])) is not None


def test_cleanup_receipts_keeps_an_active_pending_receipt_after_an_enumeration_recovers(tmp_path, monkeypatch):
    """An active pending receipt and its staged copy survive a failed scan that later succeeds."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {"character_id": "character_cleanup_active_pending", "catgirl_name": "小葵", "player_address": "哥哥"}
    store.root.mkdir(parents=True, exist_ok=True)
    session = SimpleNamespace(
        story_package_id="story_cleanup_active_pending",
        session_id="cleanup_active_pending_session",
        revision=1,
        catgirl_binding=binding,
        opening_performance={"performance": "开场。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt_id = str(receipt["receipt_id"])
    pointer_path = store._session_path("cleanup_active_pending_session")
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    real_scandir = os.scandir
    attempts = {"count": 0}

    def failing_once_scandir(path="."):
        if Path(path) == store.root:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr("services.theater.numeric_v2_archive.os.scandir", failing_once_scandir)

    with pytest.raises(NumericV2ArchiveError) as excinfo:
        store.cleanup_receipts({"cleanup_active_pending_session"})

    assert str(excinfo.value) == "numeric_end_receipt_read_failed"
    assert store.cleanup_receipts({"cleanup_active_pending_session"}) == {
        "receipts_removed": 0,
        "pointers_removed": 0,
    }
    assert pointer_path.is_file() is True
    assert receipt_path.is_file() is True
    assert staged_path.is_file() is True


def _boundary_store(tmp_path, session_id: str, character_id: str):
    """A written receipt at revision 1 whose copy was published by an older build."""

    store = NumericV2ArchiveStore(tmp_path)
    binding = {
        "character_id": character_id,
        "catgirl_name": "小禾",
        "player_address": "姐姐",
    }
    opening_performed_at = "2026-12-21T03:00:00+00:00"
    story_id = f"story_{session_id}"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id=story_id,
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            forgotten_through_revision=-1,
            opening_performance={"performance": "本场开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": opening_performed_at,
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "本场第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    return store, session, binding, story_id, opening_performed_at


def test_numeric_successor_keeps_a_staged_receipt_the_visible_archive_does_not_hold(tmp_path):
    """The handoff must not delete a staged copy the visible archive does not contain."""

    store = NumericV2ArchiveStore(tmp_path)
    session_id = "successor_keeps_uncovered_staged"
    binding = {
        "character_id": "character_successor_keeps_uncovered",
        "catgirl_name": "小葵",
        "player_address": "哥哥",
    }
    opening_performed_at = "2026-12-21T00:00:00+00:00"

    def session(revision: int):
        return SimpleNamespace(
            story_package_id="story_successor_keeps_uncovered",
            session_id=session_id,
            revision=revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            opening_performance={"performance": "本场开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": opening_performed_at,
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "本场第%d幕" % index}]},
                }
                for index in range(1, revision + 1)
            ),
        )

    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    staged = store._staged_archive_path(receipt_id)
    # Another performance reused the id and published a newer version that holds none of these turns.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_successor_keeps_uncovered",
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小葵",
        "revision": 2,
        "confirmed_revision": 2,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    successor = store.create_or_get(session(2))

    # The pointer stays on the receipt whose confirmed version is still unpublished.
    assert successor["receipt_id"] == receipt_id
    assert store._read(store._session_path(session_id))["receipt_id"] == receipt_id
    assert store.load(receipt_id) is not None
    assert staged.is_file() is True
    # The other performance's visible archive is untouched.
    published = store._read(store._public_archive_path(session_id))
    assert published["opening"]["performed_at"] == "2026-12-19T00:00:00+00:00"
    assert "本场第1幕" not in json.dumps(published, ensure_ascii=False)


def test_restart_keeps_the_receipt_when_the_staged_archive_cannot_be_published(tmp_path, monkeypatch):
    """A replacement must not delete a staged copy that the visible archive does not hold."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "staged_restart_uncovered_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 502, archived.text
        receipt_id = str(first_end["end_receipt_id"])
        written = store.load(receipt_id)
        assert store.has_pending_public_archive(written)
        # Another performance reused the id and published a newer version that holds none of these turns.
        store._write(store._public_archive_path(scope["session_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": written["character_id"],
            "catgirl_name": written["catgirl_name"],
            "revision": 9,
            "confirmed_revision": 9,
            "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
            "turns": [],
        })
        fail_commit["value"] = False

        blocked = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "staged_restart_uncovered_target",
            "replace_existing": True,
        })

        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["reason"] == "numeric_public_archive_pending"
        assert store.load(receipt_id)["status"] == "written"
        assert store.has_staged_public_archive(receipt_id)
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 9
        active = client.get("/api/theater-numeric/session/active", params={"story_id": scope["story_id"]})
        assert active.status_code == 200, active.text
        assert active.json()["session"]["session_id"] == scope["session_id"]


def test_restart_keeps_an_unpublished_staged_receipt_beyond_the_pointer(tmp_path, monkeypatch):
    """A still-staged receipt that cannot publish must abort the replacement, not be deleted."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "staged_restart_beyond_pointer_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        receipt_id = str(first_end["end_receipt_id"])
        receipt = store.load(receipt_id)
        assert receipt is not None

        monkeypatch.setattr(NumericV2ArchiveStore, "has_pending_public_archive", lambda self, candidate: False)
        monkeypatch.setattr(
            NumericV2ArchiveStore,
            "list_unpublished_written_receipts",
            lambda self, session_id, character_id, session=None, raise_on_io_error=False: [receipt],
        )

        async def not_pointed(self, candidate, **kwargs):
            return SimpleNamespace(removed=0, status="not_pointed")

        monkeypatch.setattr(NumericV2ArchiveStore, "acommit_staged_public_archive", not_pointed)

        blocked = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "staged_restart_beyond_pointer_target",
            "replace_existing": True,
        })

        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["reason"] == "numeric_public_archive_pending"
        assert store.load(receipt_id) is not None


def test_cleanup_receipts_keeps_the_only_confirmation_boundary(tmp_path):
    """Pointer cleanup must keep the receipt that bounds a backfilled archive."""

    session_id = "cleanup_boundary_without_staged"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_cleanup_boundary",
    )
    receipt = store.create_or_get(session(1))
    receipt_id = str(receipt["receipt_id"])
    store.update(receipt, status="written")
    assert store.has_staged_public_archive(receipt_id) is False
    # A pre-upgrade reopen backfilled the visible copy from a Session that reached revision 2.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })
    assert store._bounds_a_backfilled_archive(store.load(receipt_id)) is True

    result = store.cleanup_receipts(set())

    # Deleting it would let the next recovery credit revision 2, which memory never confirmed.
    assert result == {"receipts_removed": 0, "pointers_removed": 0}
    assert store.load(receipt_id) is not None


def test_successor_keeps_the_only_confirmation_boundary(tmp_path):
    """The handoff must not delete that receipt either; the successor still takes the pointer."""

    session_id = "successor_boundary_backfilled"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_successor_boundary",
    )
    receipt = store.create_or_get(session(1))
    receipt_id = str(receipt["receipt_id"])
    store.update(receipt, status="written")
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    successor = store.create_or_get(session(2))

    assert successor["receipt_id"] != receipt_id
    assert store._read(store._session_path(session_id))["receipt_id"] == successor["receipt_id"]
    assert store.load(receipt_id) is not None


def test_has_pending_public_archive_ignores_a_foreign_performances_newer_copy(tmp_path):
    """A newer copy of a reused Session id holds none of these turns, so it covers nothing."""

    session_id = "pending_foreign_performance"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_pending_foreign",
    )
    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 2,
        "confirmed_revision": 2,
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })

    # The version-only rule would call this covered; the staged copy is still the only one.
    assert store.has_valid_public_archive(session_id=session_id, story_id=story_id, revision=1) is True
    assert store.has_pending_public_archive(receipt) is True


def test_confirmation_checks_order_a_negative_range_by_its_revision(tmp_path):
    """A damaged range at -1 must not read as a version the visible copy already covers."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    session_id = "negative_range_confirmation"
    story_id = "story_negative_confirmation"
    character_id = "char_negative_confirmation"
    receipt_id = _damaged_range_receipt(
        store,
        session_id=session_id,
        story_id=story_id,
        character_id=character_id,
        name="negative-range-confirmation",
        revision=2,
        staged_revision=2,
        through=-1,
    )
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": 0,
        "confirmed_revision": 0,
        "opening": {"performed_at": ""},
        "turns": [],
    })

    # Asked with -1 the visible copy looks covered and the staged revision-2 copy would be deleted
    # as redundant; ordering by the revision beside the damaged range keeps it pending.
    assert store.has_valid_public_archive(session_id=session_id, story_id=story_id, revision=-1) is True
    assert store.has_pending_public_archive(store.load(receipt_id)) is True
    # A legacy copy carries no confirmation at all; stopping at revision 0 it still cannot bound
    # the revision this receipt confirmed.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": 0,
        "opening": {"performed_at": ""},
        "turns": [],
    })
    assert store._bounds_a_backfilled_archive(store.load(receipt_id)) is False

    store._staged_archive_path(receipt_id).unlink()
    # Without the staged copy the receipt is the only record that revision 2 reached memory.
    assert store._holds_unverifiable_confirmation(store.load(receipt_id)) is True


def test_cleanup_keeps_the_confirmation_of_a_live_session_its_copy_does_not_cover(tmp_path):
    """A pointer-less confirmation of a live Session stays scannable until the copy proves it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    session_id = "cleanup_negative_range_confirmation"
    story_id = "story_cleanup_negative_confirmation"
    character_id = "char_cleanup_negative_confirmation"
    receipt_id = _damaged_range_receipt(
        store,
        session_id=session_id,
        story_id=story_id,
        character_id=character_id,
        name="cleanup-negative-range-confirmation",
        revision=1,
        staged_revision=1,
        through=-1,
    )
    store._staged_archive_path(receipt_id).unlink()
    # A pre-upgrade copy of this performance that stops at revision 0 and carries no confirmation.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": 0,
        "opening": {"performed_at": ""},
        "turns": [],
    })
    session = SimpleNamespace(
        session_id=session_id,
        story_package_id=story_id,
        opening_performed_at="",
        revision=2,
        catgirl_binding={"character_id": character_id, "catgirl_name": "小禾"},
    )

    store.cleanup_receipts({session_id})

    # The Session still exists, so its confirmation stays in the recovery scans: setting it aside
    # would let the next reopen claim revision 0 and ask again for the turn memory already holds.
    assert store.load(receipt_id) is not None
    assert list(store.root.glob("orphaned-*")) == []
    assert store.newest_written_receipt_for_session(
        session_id, character_id=character_id, session=session,
    ) is not None
    # The kept confirmation must also reach the resume path: reaching it by the version it names
    # keeps the successor at the next revision, while reading the damaged range as a readable
    # boundary would drop it to revision 0 and ask again for turns memory already confirmed.
    successor = store.create_or_get(session)
    assert successor["status"] == "pending"
    assert successor["archive_from_revision"] == 2
    assert successor["include_opening"] is False


def test_restart_backfills_a_confirmation_whose_staged_copy_was_quarantined(tmp_path, monkeypatch):
    """Setting a copy aside must not let the stale pointer flag skip the backfill of its revision."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "quarantined_backfill_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 502, archived.text
        pointer_receipt = store.load(first_end["end_receipt_id"])
        staged_pointer = json.loads(
            store._staged_archive_path(pointer_receipt["receipt_id"]).read_text(encoding="utf-8"),
        )
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "turn_before_quarantine",
            "base_revision": 0,
            "message": "这一轮只存在于更新修订的会话里。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text
        # The pointer receipt still confirms only the version whose staged copy it kept.
        assert store.load(pointer_receipt["receipt_id"])["revision"] == 0

        # A newer confirmation stayed staged and its copy is damaged, so it can only be set aside.
        newer_id = "theater_end_" + hashlib.sha1(b"quarantined-backfill-newer").hexdigest()
        newer = {**pointer_receipt, "receipt_id": newer_id, "revision": 1, "archive_through_revision": 1}
        store._write(store._receipt_path(newer_id), newer)
        store._write(store._staged_archive_path(newer_id), {**staged_pointer, "revision": 1})
        store._staged_archive_path(newer_id).write_text("{broken", encoding="utf-8")

        fail_commit["value"] = False
        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "quarantined_backfill_target", "replace_existing": True,
        })
        assert restarted.status_code == 200, restarted.text
        # Publishing the pointer receipt leaves its own pending flag stale; the backfill still has to
        # run, or the replacement deletes the newer confirmation with no archive covering its turns.
        published = json.loads(store._public_archive_path(scope["session_id"]).read_text(encoding="utf-8"))
        assert published["revision"] == 1
        assert len(published["turns"]) == 1
        assert store.has_staged_public_archive(newer_id) is False
        assert store.load(newer_id) is None


def test_staged_verdict_refuses_a_copy_past_the_session_revision(tmp_path):
    """An unorderable receipt cannot authorize any copy, so no caller may call it publishable."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="verdict_past_session",
        story_id="story_verdict",
        character_id="char_verdict",
        receipt_seed="verdict-past-session",
        staged_revision=999,
    )
    receipt = store.load(receipt_id)

    # The commit refuses to publish under a watermark it cannot order, so reporting the copy as
    # publishable here would only send every restart into the same unanswered retry.
    assert store.staged_archive_verdict(receipt) == "unverifiable"
    assert store.staged_archive_verdict(receipt, session_revision=3) == "unverifiable"


@pytest.mark.parametrize("bad_revision", ["3", True, -1])
def test_staged_verdict_and_commit_refuse_an_invalid_staged_revision(tmp_path, bad_revision):
    """A revision that cannot be ordered must neither be published nor become the watermark."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="invalid_revision_session",
        story_id="story_invalid_revision",
        character_id="char_invalid_revision",
        receipt_seed=f"invalid-revision-{bad_revision}",
        staged_revision=bad_revision,
    )
    receipt = store.load(receipt_id)

    assert store.staged_archive_verdict(receipt, session_revision=3) == "unverifiable"

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert store.has_staged_public_archive(receipt_id)
    assert not store._public_archive_path("invalid_revision_session").exists()


def test_restart_does_not_publish_a_negative_staged_revision(tmp_path, monkeypatch):
    """A pointer receipt whose version was lost must not let a negative staged version overwrite."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "negative_revision_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        receipt = store.load(ended["end_receipt_id"])
        archive_path = store._public_archive_path(scope["session_id"])
        store._write(archive_path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(receipt["character_id"]),
            "revision": 0,
            "confirmed_revision": 0,
            "opening": {"performed_at": str(receipt.get("opening_performed_at") or "")},
            "turns": [],
        })
        receipt["revision"] = "?"
        receipt["archive_through_revision"] = "?"
        receipt["status"] = "written"
        store._write(store._receipt_path(receipt["receipt_id"]), receipt)
        staged_path = store._staged_archive_path(receipt["receipt_id"])
        store._write(staged_path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(receipt["character_id"]),
            "revision": -1,
            "opening": {"performed_at": str(receipt.get("opening_performed_at") or "")},
            "turns": [],
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "negative_revision_target", "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        assert not staged_path.exists()
        quarantined = sorted(store.public_archive_quarantine_root.glob(f"*{staged_path.name}"))
        assert quarantined
        assert '"revision": -1' in quarantined[0].read_text(encoding="utf-8")
        published = store._read(archive_path)
        assert published is not None
        assert published["revision"] == 0
        assert published.get("confirmed_revision") in (None, 0)
        for archive_file in store.public_archive_root.glob("*.json"):
            written = store._read(archive_file) or {}
            assert written.get("revision", 0) >= 0
            assert written.get("confirmed_revision", 0) >= 0


def test_restart_repairs_a_receipt_whose_revision_alone_is_damaged(tmp_path, monkeypatch):
    """The restart path must heal the field and publish, not answer 503 until a manual repair."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "single_field_restart_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        receipt = store.load(ended["end_receipt_id"])
        receipt["revision"] = "?"
        receipt["archive_through_revision"] = 0
        receipt["status"] = "written"
        store._write(store._receipt_path(receipt["receipt_id"]), receipt)
        staged_path = store._staged_archive_path(receipt["receipt_id"])
        store._write(staged_path, {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(receipt["character_id"]),
            "revision": 0,
            "opening": {"performed_at": str(receipt.get("opening_performed_at") or "")},
            "turns": [],
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "single_field_restart_target", "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        assert not staged_path.exists()
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published is not None
        assert published["revision"] == 0
        assert published["confirmed_revision"] == 0
        repaired = store.load(receipt["receipt_id"])
        assert repaired is None or repaired["revision"] == 0


def test_forget_retry_aborts_when_the_quarantine_listing_fails(tmp_path, monkeypatch):
    """A listing failure must not complete a forget that still owns a quarantined copy."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "forget_listing_failure")
    character_id = "character_orphan_forget_listing_failure"
    pending = store.prepare_forget(
        story_id=session.story_package_id,
        character_id=character_id,
        legacy_catgirl_name="小葵",
    )
    store.delete_session_receipts(session.session_id, session=session)
    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    orphan.write_text("{damaged", encoding="utf-8")
    store.cleanup_receipts(set())
    quarantine_root = store.public_archive_quarantine_root
    quarantined = sorted(quarantine_root.glob(f"*{receipt['receipt_id']}.json"))
    assert quarantined

    real_scandir = os.scandir

    def failing_scandir(path):
        if Path(path) == quarantine_root:
            raise PermissionError("listing denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_scandir)
    with pytest.raises(NumericV2ArchiveError):
        store.delete_forget_files(pending)

    # The intent survives, so the retried forget still owns the copy it could not list.
    assert store.pending_forget(session.story_package_id, character_id) is not None
    assert quarantined[0].is_file()


def test_cleanup_removes_staged_copies_before_an_unreadable_set_aside_confirmation(tmp_path, monkeypatch):
    """Aborting on a transient read failure must not leave staged copies claiming their Session id."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"staged-before-orphan-audit").hexdigest()
    staged_path = store._staged_archive_path(receipt_id)
    store._write(staged_path, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_cleanup_order",
        "session_id": "session_cleanup_order",
        "character_id": "character_cleanup_order",
        "revision": 1,
        "turns": [],
    })
    damaged = store.root / f"orphaned-theater_end_{hashlib.sha1(b'damaged-orphan-order').hexdigest()}.json"
    damaged.write_text("{not json", encoding="utf-8")
    original_read = NumericV2ArchiveStore._read

    def flaky_read(path):
        if Path(path).name == damaged.name:
            raise NumericV2ArchiveError("numeric_end_receipt_read_failed") from PermissionError("held")
        return original_read(path)

    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(flaky_read))
    with pytest.raises(NumericV2ArchiveError):
        store.cleanup_receipts(set())

    assert not staged_path.exists()
    assert damaged.is_file()


def test_a_published_copy_with_a_leftover_staged_file_is_not_reported_as_pending(tmp_path):
    """Publication finished; only the undeletable staged file remains, so the save is not pending."""

    session_id = "published_with_leftover_staged"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_published_leftover",
    )
    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 1,
        "confirmed_revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    # The pointer still names this receipt, which used to be enough to report it as pending.
    assert store._read(store._session_path(session_id))["receipt_id"] == receipt_id
    assert store.has_staged_public_archive(receipt_id) is True
    assert store.has_pending_public_archive(receipt) is False


def test_session_id_is_claimed_ignores_a_corrupt_receipt_of_another_performance(tmp_path):
    """A single damaged record must not claim every Session id for the whole theater."""

    store = NumericV2ArchiveStore(tmp_path)
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / ("theater_end_" + "c" * 40 + ".json")).write_bytes(b"{corrupt")
    (store.root / ("staged-theater_end_" + "e" * 40 + ".json")).write_bytes(b"{corrupt")

    assert store.session_id_is_claimed("brand_new_next_to_corrupt_records") is False

    # A readable record that names the id still claims it.
    receipt_id = "theater_end_" + "d" * 40
    store._write(store._receipt_path(receipt_id), {
        "receipt_id": receipt_id,
        "session_id": "brand_new_next_to_corrupt_records",
        "revision": 1,
        "status": "written",
    })

    assert store.session_id_is_claimed("brand_new_next_to_corrupt_records") is True


def test_has_pending_public_archive_keeps_a_copy_whose_confirmation_is_missing(tmp_path):
    """Body coverage is not confirmation: a same-version copy without it is still pending."""

    session_id = "pending_without_confirmation"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_pending_without_confirmation",
    )
    first = store.create_or_get(session(1))
    store.update(first, status="written")
    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="本场", session=session(2), ending=None)
    second = store.update(second, status="written")
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 2,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    # The version-only rule reads this as published and the retry would never persist revision 2.
    assert store.has_valid_public_archive(session_id=session_id, story_id=story_id, revision=2) is True
    assert store.has_pending_public_archive(second) is True

    result = store.commit_staged_public_archive(second)

    assert result.status == "complete"
    published = store._read(store._public_archive_path(session_id))
    assert published["confirmed_revision"] == 2
    assert published["revision"] == 2
    assert store.has_pending_public_archive(store.load(str(second["receipt_id"]))) is False


def test_a_non_pointed_commit_does_not_call_a_copy_without_confirmation_redundant(tmp_path):
    """An older retry must not report itself superseded by a copy that never confirmed it."""

    session_id = "non_pointed_without_confirmation"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_non_pointed_without_confirmation",
    )
    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })
    store._write(store._session_path(session_id), {
        "receipt_id": "theater_end_" + "f" * 40,
        "archived_through_revision": 1,
    })

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    assert store.has_staged_public_archive(str(receipt["receipt_id"])) is True


def test_commit_refuses_a_copy_of_another_story_or_an_older_performance(tmp_path):
    """The single slot is keyed by Session id: another story or performance owns its own copy."""

    story_slot = _boundary_store(tmp_path / "story", "commit_foreign_story_slot", "character_foreign_story")
    store, session, binding, story_id, opening_performed_at = story_slot
    receipt = store.create_or_get(session(1))
    store.stage_public_archive(receipt=receipt, title="本场", session=session(1), ending=None)
    receipt = store.update(receipt, status="written")
    store._write(store._public_archive_path("commit_foreign_story_slot"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_owned_elsewhere",
        "session_id": "commit_foreign_story_slot",
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 5,
        "confirmed_revision": 5,
        "pinned": True,
        "created_at": "2025-01-01T00:00:00+00:00",
        "opening": {"performed_at": opening_performed_at},
        "turns": [],
    })

    result = store.commit_staged_public_archive(receipt)

    assert result.status == "not_pointed"
    published = store._read(store._public_archive_path("commit_foreign_story_slot"))
    assert published["story_id"] == "story_owned_elsewhere"
    assert published["revision"] == 5
    assert published["pinned"] is True
    assert published["created_at"] == "2025-01-01T00:00:00+00:00"
    assert store.has_staged_public_archive(str(receipt["receipt_id"])) is True

    older = _boundary_store(tmp_path / "older", "commit_older_performance_slot", "character_older_performance")
    other_store, other_session, other_binding, other_story_id, other_opening = older
    other_store._write(other_store._public_archive_path("commit_older_performance_slot"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": other_story_id,
        "session_id": "commit_older_performance_slot",
        "character_id": other_binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 1,
        "confirmed_revision": 1,
        "pinned": True,
        "created_at": "2025-01-01T00:00:00+00:00",
        "opening": {"performed_at": "2026-12-19T00:00:00+00:00"},
        "turns": [],
    })
    other_receipt = other_store.create_or_get(other_session(2))
    other_store.stage_public_archive(
        receipt=other_receipt, title="本场", session=other_session(2), ending=None,
    )
    other_receipt = other_store.update(other_receipt, status="written")

    result = other_store.commit_staged_public_archive(other_receipt)

    assert result.status == "not_pointed"
    published = other_store._read(other_store._public_archive_path("commit_older_performance_slot"))
    assert published["revision"] == 1
    assert published["opening"]["performed_at"] == "2026-12-19T00:00:00+00:00"
    assert published["pinned"] is True
    assert other_store.has_staged_public_archive(str(other_receipt["receipt_id"])) is True
    assert other_opening != "2026-12-19T00:00:00+00:00"


def test_receipt_adoption_refuses_a_pointer_to_another_performance(tmp_path):
    """A surviving pointer must not hand another story, character or performance this receipt."""

    session_id = "pointer_owner_check"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_pointer_owner",
    )
    receipt = store.create_or_get(session(1))
    store.update(receipt, status="written")
    pointer_before = store._read(store._session_path(session_id))

    def variant(*, story=None, character=None, opening=None, revision=1):
        return SimpleNamespace(
            story_package_id=story or story_id,
            session_id=session_id,
            revision=revision,
            catgirl_binding={"character_id": character or binding["character_id"], "catgirl_name": "小禾"},
            opening_performed_at=opening or opening_performed_at,
            forgotten_through_revision=-1,
            opening_performance={"performance": "本场开场。"},
            performance_history=session(revision).performance_history,
        )

    for candidate in (
        variant(story="story_owned_elsewhere"),
        variant(character="character_someone_else"),
        variant(opening="2026-12-19T00:00:00+00:00", revision=2),
    ):
        with pytest.raises(NumericV2ArchiveError) as error:
            store.create_or_get(candidate)
        assert str(error.value) == "numeric_end_receipt_identity_conflict"

    assert store.load(str(receipt["receipt_id"]))["status"] == "written"
    assert store._read(store._session_path(session_id)) == pointer_before


def test_a_superseded_commit_persists_the_confirmation_it_alone_records(tmp_path):
    """Dropping an older staged copy must first make its confirmation durable."""

    session_id = "superseded_confirmation"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_superseded_confirmation",
    )
    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="本场", session=session(1), ending=None)
    first = store.update(first, status="written")
    assert store.commit_staged_public_archive(first).status == "complete"
    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="本场", session=session(2), ending=None)
    second = store.update(second, status="written")
    # Another build published the whole Session as revision 3 but memory only confirmed revision 1.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 3,
        "confirmed_revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [{"revision": 3, "text": "本场第3幕"}],
    })

    result = store.commit_staged_public_archive(second)

    assert result.status == "superseded"
    published = store._read(store._public_archive_path(session_id))
    # The newer body stays, and revision 2 is now the durable confirmation boundary.
    assert published["revision"] == 3
    assert published["turns"] == [{"revision": 3, "text": "本场第3幕"}]
    assert published["confirmed_revision"] == 2
    assert store.has_staged_public_archive(str(second["receipt_id"])) is False


def test_restart_conflicts_when_the_cold_archive_belongs_to_another_story(tmp_path, monkeypatch):
    """A slot held by another story's readable copy must block the backfill that would overwrite it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_foreign_story_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        receipt = store.load(ended.json()["end_receipt_id"])
        store.update(receipt, status="written")
        store._write(store._public_archive_path(scope["session_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": "story_owned_elsewhere",
            "session_id": scope["session_id"],
            "character_id": "character_" + "9" * 32,
            "catgirl_name": "小葵",
            "revision": 2,
            "confirmed_revision": 2,
            "turns": [],
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "legacy_foreign_story_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 409, restarted.text
        assert restarted.json()["reason"] == "numeric_public_archive_conflict"
        assert store._read(store._public_archive_path(scope["session_id"]))["story_id"] == "story_owned_elsewhere"
        assert store._session_path(scope["session_id"]).is_file() is True
        assert store.load(ended.json()["end_receipt_id"])["status"] == "written"


def _performance_session(
    session_id: str,
    binding: dict,
    story_id: str,
    revision: int,
    opening_performed_at: str,
):
    """A Session of one story that reuses an id a different story already used."""

    def session(target_revision: int):
        return SimpleNamespace(
            story_package_id=story_id,
            session_id=session_id,
            revision=target_revision,
            catgirl_binding=binding,
            opening_performed_at=opening_performed_at,
            forgotten_through_revision=-1,
            opening_performance={"performance": "本场开场。"},
            performance_history=tuple(
                {
                    "revision": index,
                    "performed_at": opening_performed_at,
                    "input_text": "继续",
                    "performance": {"parts": [{"type": "text", "text": "本场第%d幕" % index}]},
                }
                for index in range(1, target_revision + 1)
            ),
        )

    return session(revision)


def test_a_legacy_copy_keeps_the_receipt_that_confirms_its_own_version(tmp_path):
    """An equal-revision legacy copy still leaves its written receipt as the only confirmation."""

    session_id = "legacy_copy_same_revision"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_legacy_same_revision",
    )
    first = store.create_or_get(session(1))
    first_id = str(first["receipt_id"])
    store.update(first, status="written")
    # A pre-upgrade publish wrote the whole performance but never recorded a confirmation.
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [{"revision": 1, "text": "本场第1幕"}],
    })
    assert store._bounds_a_backfilled_archive(store.load(first_id)) is True

    second = store.create_or_get(session(2))

    # The successor takes the pointer, but the version-1 confirmation must survive.
    assert str(second["receipt_id"]) != first_id
    assert store.load(first_id) is not None
    store._session_path(session_id).unlink()

    rebuilt = store.create_or_get(session(2))

    assert rebuilt["status"] == "pending"
    assert rebuilt["archive_from_revision"] == 2
    assert rebuilt["include_opening"] is False


def test_cleanup_keeps_the_receipt_that_confirms_an_equal_revision_copy(tmp_path):
    """Cold-start cleanup must not delete the receipt when the legacy copy holds the same revision."""

    session_id = "legacy_copy_cleanup_same_revision"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_legacy_cleanup_same_revision",
    )
    receipt = store.create_or_get(session(1))
    receipt_id = str(receipt["receipt_id"])
    store.update(receipt, status="written")
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [{"revision": 1, "text": "本场第1幕"}],
    })
    store._session_path(session_id).unlink()

    result = store.cleanup_receipts({session_id})

    assert result == {"receipts_removed": 0, "pointers_removed": 0}
    assert store.load(receipt_id) is not None

    reopened = store.create_or_get(session(1))

    # The surviving written receipt is adopted again, so the saved performance is not re-offered.
    assert reopened["status"] == "written"
    assert reopened["receipt_id"] == receipt_id
    assert store._read(store._session_path(session_id))["receipt_id"] == receipt_id


def test_a_superseded_commit_finishes_when_the_staged_copy_cannot_be_deleted(tmp_path, monkeypatch):
    """The confirmation is durable before the unlink, so a locked leftover must not block the handoff."""

    session_id = "superseded_locked_staged"
    store, session, binding, story_id, opening_performed_at = _boundary_store(
        tmp_path, session_id, "character_superseded_locked",
    )
    first = store.create_or_get(session(1))
    store.stage_public_archive(receipt=first, title="本场", session=session(1), ending=None)
    first = store.update(first, status="written")
    assert store.commit_staged_public_archive(first).status == "complete"
    second = store.create_or_get(session(2))
    store.stage_public_archive(receipt=second, title="本场", session=session(2), ending=None)
    second = store.update(second, status="written")
    second_id = str(second["receipt_id"])
    staged_path = store._staged_archive_path(second_id)
    store._write(store._public_archive_path(session_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": binding["character_id"],
        "catgirl_name": "小禾",
        "revision": 3,
        "confirmed_revision": 1,
        "opening": {"performed_at": opening_performed_at},
        "turns": [{"revision": 3, "text": "本场第3幕"}],
    })
    original_unlink = Path.unlink

    def locked_unlink(self, *args, **kwargs):
        if self == staged_path:
            raise PermissionError("staged copy is locked")
        return original_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked_unlink)
        result = store.commit_staged_public_archive(second)

    assert result.status == "superseded"
    published = store._read(store._public_archive_path(session_id))
    assert published["revision"] == 3
    assert published["confirmed_revision"] == 2

    successor = store.create_or_get(session(4))

    assert str(successor["receipt_id"]) != second_id
    assert successor["revision"] == 4


def test_a_reused_session_id_does_not_inherit_the_previous_storys_watermark(tmp_path):
    """A leftover receipt of another story must not make this story's first revision look saved."""

    session_id = "reused_id_other_story"
    binding = {
        "character_id": "character_reused_id_other_story",
        "catgirl_name": "小禾",
        "player_address": "姐姐",
    }
    store = NumericV2ArchiveStore(tmp_path)
    old = store.create_or_get(_performance_session(
        session_id, binding, "story_reused_old", 2, "2026-12-20T10:00:00+00:00",
    ))
    store.stage_public_archive(
        receipt=old,
        title="旧剧本",
        session=_performance_session(session_id, binding, "story_reused_old", 2, "2026-12-20T10:00:00+00:00"),
        ending=None,
    )
    old = store.update(old, status="written")
    assert store.commit_staged_public_archive(old).status == "complete"
    store._session_path(session_id).unlink()

    fresh = store.create_or_get(_performance_session(
        session_id, binding, "story_reused_new", 1, "2026-12-21T09:00:00+00:00",
    ))

    # The watermark of the old story describes a performance this Session never recorded.
    assert fresh["status"] == "pending"
    assert fresh["story_id"] == "story_reused_new"
    assert fresh["archive_from_revision"] == 1
    assert fresh["include_opening"] is True


def test_a_reused_session_id_does_not_publish_another_storys_staged_copy(tmp_path):
    """A staged copy of another story must stay staged when this Session id is reused."""

    session_id = "reused_id_other_story_staged"
    binding = {
        "character_id": "character_reused_id_other_story_staged",
        "catgirl_name": "小禾",
        "player_address": "姐姐",
    }
    store = NumericV2ArchiveStore(tmp_path)
    old = store.create_or_get(_performance_session(
        session_id, binding, "story_reused_staged_old", 2, "2026-12-20T10:00:00+00:00",
    ))
    store.stage_public_archive(
        receipt=old,
        title="旧剧本",
        session=_performance_session(
            session_id, binding, "story_reused_staged_old", 2, "2026-12-20T10:00:00+00:00",
        ),
        ending=None,
    )
    old = store.update(old, status="written")
    old_id = str(old["receipt_id"])
    store._session_path(session_id).unlink()

    fresh = store.create_or_get(_performance_session(
        session_id, binding, "story_reused_staged_new", 1, "2026-12-21T09:00:00+00:00",
    ))

    # Publishing it would put the old story's performance into this story's cold archive.
    assert fresh["status"] == "pending"
    assert fresh["archive_from_revision"] == 1
    assert store.has_staged_public_archive(old_id) is True
    assert store.load(old_id) is not None
    assert not store._public_archive_path(session_id).is_file()


def test_a_higher_revision_of_another_story_cannot_shadow_the_watermark(tmp_path):
    """Only this performance's own receipt may confirm the range it already saved."""

    session_id = "shadowed_watermark"
    binding = {
        "character_id": "character_shadowed_watermark",
        "catgirl_name": "小禾",
        "player_address": "姐姐",
    }
    store = NumericV2ArchiveStore(tmp_path)
    foreign = store.create_or_get(_performance_session(
        session_id, binding, "story_shadow_old", 5, "2026-12-20T10:00:00+00:00",
    ))
    store.update(foreign, status="written")
    store._session_path(session_id).unlink()

    first = store.create_or_get(_performance_session(
        session_id, binding, "story_shadow_new", 1, "2026-12-21T09:00:00+00:00",
    ))
    assert first["status"] == "pending"
    store.update(first, status="written")
    store._session_path(session_id).unlink()

    resumed = store.create_or_get(_performance_session(
        session_id, binding, "story_shadow_new", 2, "2026-12-21T09:00:00+00:00",
    ))

    # The other story's revision 5 never confirmed anything here; this one saved revision 1.
    assert resumed["status"] == "pending"
    assert resumed["archive_from_revision"] == 2
    assert resumed["include_opening"] is False


def _write_foreign_receipt(store, session_id, character_id, *, story_id, revision, staged=False):
    """A written receipt of another performance under this Session id, and its staged copy."""

    receipt_id = "theater_end_" + hashlib.sha1(
        f"{session_id}|{story_id}|{revision}".encode()
    ).hexdigest()
    opening_performed_at = "2026-12-20T10:00:00+00:00"
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": session_id,
        "story_id": story_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": revision,
        "archive_through_revision": revision,
        "status": "written",
        "opening_performed_at": opening_performed_at,
    })
    if staged:
        store._write(store._staged_archive_path(receipt_id), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": story_id,
            "session_id": session_id,
            "character_id": character_id,
            "catgirl_name": "小禾",
            "revision": revision,
            "confirmed_revision": revision,
            "opening": {"performed_at": opening_performed_at},
            "turns": [{"revision": revision, "text": "异场第%d幕" % revision}],
        })
    return store.load(receipt_id)


def test_restart_ignores_another_storys_receipt_when_the_session_was_not_saved(tmp_path, monkeypatch):
    """A leftover receipt of another story must not archive a performance the player never saved."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "foreign_legacy_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        # The player leaves without saving, so this performance has no confirmation at all.
        assert own["status"] != "written"
        foreign = _write_foreign_receipt(
            store,
            scope["session_id"],
            str(own["character_id"]),
            story_id="story_elsewhere",
            revision=5,
        )

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "foreign_legacy_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        # Backfilling the whole unsaved snapshot would publish turns the player never recorded.
        assert store._public_archive_path(scope["session_id"]).is_file() is False
        # The other story's receipt is not invalidated by this replacement.
        assert store.load(foreign["receipt_id"]) is not None


def test_restart_ignores_another_storys_staged_receipt(tmp_path, monkeypatch):
    """A staged copy of another story must neither be published nor deleted by this restart."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "foreign_staged_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        foreign = _write_foreign_receipt(
            store,
            scope["session_id"],
            str(own["character_id"]),
            story_id="story_elsewhere",
            revision=5,
            staged=True,
        )
        staged_id = str(foreign["receipt_id"])
        assert store.has_staged_public_archive(staged_id) is True

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "foreign_staged_target",
            "replace_existing": True,
        })

        # Publishing it here would put another story's performance into this slot, and reporting
        # `pending` for it would block this restart for good.
        assert restarted.status_code == 200, restarted.text
        assert store.has_staged_public_archive(staged_id) is True
        assert store.load(staged_id) is not None
        assert store._public_archive_path(scope["session_id"]).is_file() is False


def test_restart_ignores_a_pointer_to_another_storys_receipt(tmp_path, monkeypatch):
    """A pointer left on another story's receipt must not publish that copy into this slot."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "foreign_pointer_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        foreign = _write_foreign_receipt(
            store,
            scope["session_id"],
            str(own["character_id"]),
            story_id="story_elsewhere",
            revision=5,
            staged=True,
        )
        store._write(store._session_path(scope["session_id"]), {
            "receipt_id": str(foreign["receipt_id"]),
            "archived_through_revision": 5,
        })

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "foreign_pointer_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        assert store.has_staged_public_archive(str(foreign["receipt_id"])) is True
        assert store._public_archive_path(scope["session_id"]).is_file() is False


def test_restart_keeps_a_confirmed_staged_copy_whose_version_cannot_be_ordered(tmp_path, monkeypatch):
    """A written receipt with an unusable version must not lose its only cold copy on restart."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "corrupt_version_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        assert own["status"] != "written"
        # A second receipt of this performance already confirmed, but with version fields that
        # neither the publishing order nor the legacy backfill can use.
        corrupt = dict(own)
        corrupt["receipt_id"] = "theater_end_" + hashlib.sha1(b"corrupt-version").hexdigest()
        corrupt["status"] = "written"
        corrupt["revision"] = "?"
        corrupt["archive_through_revision"] = None
        store._write(store._receipt_path(corrupt["receipt_id"]), corrupt)
        store._write(store._staged_archive_path(corrupt["receipt_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(own["character_id"]),
            "revision": "?",
            "turns": [],
        })
        assert store.has_staged_public_archive(corrupt["receipt_id"]) is True

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "corrupt_version_target",
            "replace_existing": True,
        })

        # The replacement published every orderable receipt first; this one has no orderable
        # version, and a written receipt queues no retraction, so its staged copy is the only cold
        # copy of a performance the player was already told was saved.
        assert restarted.status_code == 200, restarted.text
        assert store.load(corrupt["receipt_id"]) is not None
        assert store.has_staged_public_archive(corrupt["receipt_id"]) is True
        # The replaced Session's own pointer receipt still has no consumers.
        assert store.load(own["receipt_id"]) is None


def test_active_session_survives_a_receipt_with_an_unorderable_revision(tmp_path, monkeypatch):
    """The takeover keeps a damaged receipt pointed, so reads must not raise on its version."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "unorderable_receipt_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        receipt = store.load(ended["end_receipt_id"])
        receipt["revision"] = "?"
        receipt["archive_through_revision"] = "?"
        receipt["status"] = "written"
        store._write(store._receipt_path(receipt["receipt_id"]), receipt)
        store._write(store._staged_archive_path(receipt["receipt_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(receipt["character_id"]),
            "revision": 999,
            "opening": {"performed_at": str(receipt.get("opening_performed_at") or "")},
            "turns": [],
        })

        active = client.get("/api/theater-numeric/session/active", params={"story_id": scope["story_id"]})

        assert active.status_code == 200, active.text
        payload = active.json()
        assert payload["end_receipt_revision"] == 0
        assert payload["archive_status"] == "written"


def test_takeover_refuses_a_staged_revision_beyond_the_session(tmp_path):
    """A copy claiming a version the Session never reached must not be published by the takeover."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_takeover_cap",
        session_id="session_takeover_cap",
        revision=3,
        catgirl_binding={
            "character_id": "character_takeover_cap",
            "catgirl_name": "小禾",
            "player_address": "你",
        },
        opening_performance={"performance": "你来了。"},
        opening_performed_at="2026-12-20T10:00:00+00:00",
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="接管上限", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    store._write(store._receipt_path(receipt["receipt_id"]), {
        **receipt,
        "revision": "?",
        "archive_through_revision": "?",
    })
    staged_path = store._staged_archive_path(receipt["receipt_id"])
    staged = store._read(staged_path)
    staged["revision"] = 999
    store._write(staged_path, staged)

    recovered = store.create_or_get(session)

    assert recovered["receipt_id"] == receipt["receipt_id"]
    assert staged_path.is_file()
    assert not store._public_archive_path(session.session_id).exists()


def _write_unordered_receipt(
    store,
    *,
    session_id,
    story_id,
    character_id,
    receipt_seed,
    catgirl_name="小禾",
    opening_performed_at="2026-12-20T10:00:00+00:00",
    staged_revision=3,
):
    """A written receipt whose version fields are corrupted, plus the matching staged copy."""

    receipt_id = "theater_end_" + hashlib.sha1(receipt_seed.encode()).hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": session_id,
        "story_id": story_id,
        "character_id": character_id,
        "catgirl_name": catgirl_name,
        "revision": "?",
        "archive_through_revision": "?",
        "status": "written",
        "opening_performed_at": opening_performed_at,
    })
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "story_title": "合同剧本",
        "character_id": character_id,
        "catgirl_name": catgirl_name,
        "player_name": "你",
        "revision": staged_revision,
        "episode_status": "paused",
        "ending": {},
        "opening": {"performed_at": opening_performed_at, "performance": "", "parts": []},
        "turns": [],
    })
    return receipt_id


def test_repair_unordered_written_receipts_adopts_its_own_staged_version(tmp_path):
    """The lost version of a confirmed receipt is rebuilt from its own staged copy, not guessed."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="repair_source",
        story_id="story_repair",
        character_id="char_repair",
        receipt_seed="repair-own",
    )

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_source")

    assert [item["receipt_id"] for item in repaired] == [receipt_id]
    assert unrepairable == []
    stored = store.load(receipt_id)
    assert stored["revision"] == 3
    assert stored["archive_through_revision"] == 3
    assert stored["status"] == "written"
    # Keeping the staged copy alive is now a recovery path rather than leftover storage.
    assert store.has_staged_public_archive(receipt_id) is True


def test_cleanup_drops_a_pointer_whose_confirmation_is_set_aside(tmp_path):
    """The set-aside receipt keeps its bytes; the pointer must not survive as a dangling receipt id."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "pointer")

    store.cleanup_receipts(set())

    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    assert store.load(receipt["receipt_id"]) is None
    assert not store._session_path(session.session_id).exists()


def test_forgetting_a_story_removes_its_set_aside_confirmations(tmp_path):
    """The orphan record keeps the story id and character name, so explicit deletion must take it along."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "forget")
    store.delete_session_receipts(session.session_id, session=session)
    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()

    store.delete_receipts(story_id=session.story_package_id, character_id="character_orphan_forget")

    assert not orphan.exists()


def test_repair_unordered_written_receipts_propagates_staged_io_errors_in_strict_mode(tmp_path, monkeypatch):
    """A staged copy that is unreadable right now must not be reported as one that is damaged."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="repair_strict_io",
        story_id="story_repair",
        character_id="char_repair",
        receipt_seed="repair-strict-io",
    )
    original = NumericV2ArchiveStore._read

    def failing_read(path):
        if Path(path).name.startswith("staged-"):
            error = NumericV2ArchiveError("numeric_end_receipt_read_failed")
            error.path = str(path)
            raise error from PermissionError("locked")
        return original(path)

    monkeypatch.setattr(NumericV2ArchiveStore, "_read", staticmethod(failing_read))

    with pytest.raises(NumericV2ArchiveError):
        store.repair_unordered_written_receipts("repair_strict_io", raise_on_io_error=True)

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_strict_io")
    assert repaired == []
    assert unrepairable == [receipt_id]
    assert store.load(receipt_id)["revision"] == "?"


def test_repair_unordered_written_receipts_ignores_another_performances_staged_copy(tmp_path):
    """A staged copy of another story must not donate its version to this receipt."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="repair_foreign",
        story_id="story_repair",
        character_id="char_repair",
        receipt_seed="repair-foreign",
    )
    staged = store._read(store._staged_archive_path(receipt_id))
    staged["story_id"] = "story_elsewhere"
    store._write(store._staged_archive_path(receipt_id), staged)

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_foreign")

    assert repaired == []
    assert unrepairable == [receipt_id]
    stored = store.load(receipt_id)
    assert stored["revision"] == "?"
    assert stored["archive_through_revision"] == "?"
    assert store.has_staged_public_archive(receipt_id) is True


def test_repair_unordered_written_receipts_ignores_another_performances_opening(tmp_path):
    """Same story and character but another opening clock: the staged version belongs elsewhere."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="repair_opening",
        story_id="story_repair",
        character_id="char_repair",
        receipt_seed="repair-opening",
        opening_performed_at="2026-12-20T10:00:00+00:00",
    )
    staged = store._read(store._staged_archive_path(receipt_id))
    staged["opening"]["performed_at"] = "2026-12-21T10:00:00+00:00"
    store._write(store._staged_archive_path(receipt_id), staged)

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_opening")

    assert repaired == []
    assert unrepairable == [receipt_id]
    stored = store.load(receipt_id)
    assert stored["revision"] == "?"
    assert stored["archive_through_revision"] == "?"


def test_restart_publishes_a_receipt_whose_version_was_rebuilt_from_its_staged_copy(tmp_path, monkeypatch):
    """A repairable pending copy is published by the restart instead of being kept forever."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    scope = {"story_id": "numeric_v2_contract", "session_id": "repair_restart_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        corrupt_id = _write_unordered_receipt(
            store,
            session_id=scope["session_id"],
            story_id=scope["story_id"],
            character_id=str(own["character_id"]),
            receipt_seed="repair-restart",
            catgirl_name=str(own["catgirl_name"]),
            opening_performed_at=str(own["opening_performed_at"]),
            staged_revision=int(own["revision"]),
        )

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "repair_restart_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        public = store._read(store._public_archive_path(scope["session_id"]))
        assert public is not None
        # The rebuilt boundary is what gets published, so the confirmed version becomes durable.
        assert public["revision"] == int(own["revision"])
        assert public["confirmed_revision"] == int(own["revision"])
        assert store.has_staged_public_archive(corrupt_id) is False


def test_cleanup_quarantines_an_unreadable_set_aside_confirmation(tmp_path):
    """One damaged set-aside record must not fail every strict scan that enumerates it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    store.root.mkdir(parents=True, exist_ok=True)
    damaged = store.root / f"orphaned-theater_end_{hashlib.sha1(b'damaged-orphan').hexdigest()}.json"
    damaged.write_text("{not json", encoding="utf-8")

    store.cleanup_receipts(set())

    assert not damaged.exists()
    quarantined = sorted(store.public_archive_quarantine_root.glob("*orphaned-*.json"))
    assert [path for path in quarantined if "invalid-" in path.name]
    # The bytes are kept, and the scope-wide scans below no longer trip over the file.
    assert "not json" in quarantined[0].read_text(encoding="utf-8")
    assert store.delete_receipts(character_id="character_missing") == 0


def test_restart_quarantines_a_staged_archive_it_can_never_publish(tmp_path, monkeypatch):
    """A staged copy that cannot be published must not make the restart impossible."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return original_commit(self, receipt, **kwargs)

    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    scope = {"story_id": "numeric_v2_contract", "session_id": "unverifiable_staged_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        receipt_id = str(ended.json()["end_receipt_id"])
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": receipt_id,
            "archive_request_id": ended.json()["archive_request_id"],
        })
        assert archived.status_code == 502, archived.text
        assert store.has_staged_public_archive(receipt_id) is True
        store._staged_archive_path(receipt_id).write_text("{broken", encoding="utf-8")
        fail_commit["value"] = False

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "unverifiable_staged_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        assert store.has_staged_public_archive(receipt_id) is False
        quarantined = sorted(store.public_archive_quarantine_root.glob("*staged-*.json"))
        assert [path for path in quarantined if "unverifiable-" in path.name]


def test_restart_quarantines_an_unverifiable_staged_receipt_beyond_the_pointer(tmp_path, monkeypatch):
    """A damaged staged copy that outlives the pointer must not abort the replacement either."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "unverifiable_beyond_pointer_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        ended = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        })
        assert ended.status_code == 200, ended.text
        own = store.load(ended.json()["end_receipt_id"])
        assert own is not None
        broken = dict(own)
        broken["receipt_id"] = "theater_end_" + hashlib.sha1(b"unverifiable-beyond").hexdigest()
        broken["status"] = "written"
        broken["revision"] = 1
        broken["archive_through_revision"] = 1
        store._write(store._receipt_path(broken["receipt_id"]), broken)
        store._write(store._staged_archive_path(broken["receipt_id"]), {
            "schema": "neko.theater.numeric.v2.public-archive",
            "story_id": scope["story_id"],
            "session_id": scope["session_id"],
            "character_id": str(own["character_id"]),
            "revision": 1,
            "turns": [],
        })
        store._staged_archive_path(broken["receipt_id"]).write_text("{broken", encoding="utf-8")

        monkeypatch.setattr(NumericV2ArchiveStore, "has_pending_public_archive", lambda self, candidate: False)
        monkeypatch.setattr(
            NumericV2ArchiveStore,
            "list_unpublished_written_receipts",
            lambda self, session_id, character_id, session=None, raise_on_io_error=False: [broken],
        )

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"],
            "session_id": "unverifiable_beyond_pointer_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        assert store.has_staged_public_archive(broken["receipt_id"]) is False
        quarantined = sorted(store.public_archive_quarantine_root.glob("*staged-*.json"))
        assert [candidate for candidate in quarantined if "unverifiable-" in candidate.name]


def test_deleting_a_session_keeps_its_confirmation_when_setting_it_aside_fails(tmp_path, monkeypatch):
    """A failed set-aside move must not be followed by deleting the only confirmation left."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "rename_fail")

    def failing_replace(source, target):
        raise PermissionError("held by another process")

    monkeypatch.setattr(numeric_v2_archive.os, "replace", failing_replace)

    store.delete_session_receipts(session.session_id, session=session)
    assert store.load(receipt["receipt_id"]) is not None
    assert not (store.root / f"orphaned-{receipt['receipt_id']}.json").exists()


def test_forgetting_a_story_erases_a_set_aside_confirmation_made_after_it_was_frozen(tmp_path):
    """The frozen delete list names the active file; a later restart renames it out of reach."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "forget_retry")
    pending = store.prepare_forget(
        story_id=session.story_package_id,
        character_id="character_orphan_forget_retry",
        legacy_catgirl_name="小葵",
    )
    assert f"{receipt['receipt_id']}.json" in pending["receipt_files"]
    store.delete_session_receipts(session.session_id, session=session)
    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()

    store.delete_forget_files(pending)

    assert not orphan.exists()


def test_set_aside_confirmation_does_not_claim_its_sessions_pointer_or_staged_copy(tmp_path):
    """The record was already shown unverifiable, so its Session id may belong to another performance."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "scope_orphan")
    store.delete_session_receipts(session.session_id, session=session)
    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    store._write(store._session_path(session.session_id), {
        "schema": "neko.theater.numeric.v2.session-pointer",
        "session_id": session.session_id,
        "receipt_id": receipt["receipt_id"],
    })

    paths = store.receipt_paths_for_scope(
        story_id=session.story_package_id,
        character_id="character_orphan_scope_orphan",
        legacy_catgirl_name="小葵",
    )

    assert orphan in paths
    assert store._session_path(session.session_id) not in paths


def test_a_quarantined_archive_of_another_story_survives_an_explicit_forget(tmp_path):
    """A reused Session id alone must not put another performance's quarantined body in this scope."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "quarantine_owner")
    quarantine_root = store.public_archive_quarantine_root
    quarantine_root.mkdir(parents=True, exist_ok=True)
    reused_id = session.session_id
    foreign = quarantine_root / quarantined_file_name(
        "invalid", f"{store._session_key(reused_id)}.json",
    )
    store._write(foreign, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_other_performance",
        "session_id": reused_id,
        "character_id": "character_other_performance",
        "revision": 2,
        "turns": [],
    })
    owned = quarantine_root / quarantined_file_name(
        "invalid", f"{store._session_key('session_owned_by_scope')}.json",
    )
    store._write(owned, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": session.story_package_id,
        "session_id": "session_owned_by_scope",
        "character_id": "character_orphan_quarantine_owner",
        "revision": 2,
        "turns": [],
    })

    paths = store.quarantined_public_archive_paths(
        story_id=session.story_package_id,
        character_id="character_orphan_quarantine_owner",
        legacy_catgirl_name="小葵",
        include_unattributable=True,
    )

    assert owned in paths
    assert foreign not in paths


def test_forgetting_a_story_erases_the_quarantined_copy_of_a_set_aside_confirmation(tmp_path):
    """Startup quarantine renames a damaged set-aside copy, and the frozen forget must still erase it."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "forget_quarantine")
    pending = store.prepare_forget(
        story_id=session.story_package_id,
        character_id="character_orphan_forget_quarantine",
        legacy_catgirl_name="小葵",
    )
    store.delete_session_receipts(session.session_id, session=session)
    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    orphan.write_text("{damaged", encoding="utf-8")
    store.cleanup_receipts(set())
    quarantined = sorted(store.public_archive_quarantine_root.glob(f"*{receipt['receipt_id']}.json"))
    assert quarantined

    store.delete_forget_files(pending)

    assert sorted(store.public_archive_quarantine_root.glob(f"*{receipt['receipt_id']}.json")) == []
    assert not orphan.exists()


def test_renaming_a_character_refreshes_its_set_aside_confirmations(tmp_path):
    """The set-aside record outlives the rename, so a later delete must match its new name."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "binding_orphan")
    store.delete_session_receipts(session.session_id, session=session)

    store.update_character_binding(
        character_id="character_orphan_binding_orphan",
        legacy_catgirl_name="小葵",
        catgirl_name="新名字",
    )

    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert store._read(orphan)["catgirl_name"] == "新名字"


def test_set_aside_confirmation_does_not_attribute_quarantined_archives(tmp_path):
    """Its Session id may already belong to another performance, so the set-aside record must not claim it."""

    store, session, receipt = _unverifiable_confirmation(tmp_path, "scope_ids")
    store.delete_session_receipts(session.session_id, session=session)
    assert (store.root / f"orphaned-{receipt['receipt_id']}.json").is_file()

    assert store._scope_session_ids(
        story_id=session.story_package_id,
        character_id="character_orphan_scope_ids",
        legacy_catgirl_name="小葵",
    ) == set()


def test_repair_does_not_adopt_a_staged_version_past_the_session_revision(tmp_path):
    """A staged copy newer than the Session snapshot belongs to another state, not this confirmation."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _write_unordered_receipt(
        store,
        session_id="repair_past_session",
        story_id="story_repair",
        character_id="char_repair",
        receipt_seed="repair-past-session",
        staged_revision=999,
    )
    session = SimpleNamespace(
        session_id="repair_past_session",
        story_package_id="story_repair",
        revision=3,
        catgirl_binding={"character_id": "char_repair", "catgirl_name": "小禾"},
        opening_performed_at="2026-12-20T10:00:00+00:00",
    )

    repaired, unrepairable = store.repair_unordered_written_receipts(
        "repair_past_session",
        session=session,
    )

    assert repaired == []
    assert unrepairable == [receipt_id]
    assert store.load(receipt_id)["revision"] == "?"


def test_pending_public_archive_ignores_a_staged_body_from_another_performance(tmp_path):
    """The coverage query must use the receipt's owner, not the staged body's own identity."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"foreign-staged-body").hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "reused_session",
        "story_id": "story_own",
        "character_id": "char_own",
        "catgirl_name": "小禾",
        "revision": 0,
        "archive_through_revision": 0,
        "status": "written",
        "opening_performed_at": "",
    })
    receipt = store.load(receipt_id)
    # The staged copy and the visible cold copy belong to a different performance that reused the
    # Session id; this receipt's own version was never published.
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_foreign",
        "session_id": "reused_session",
        "character_id": "char_foreign",
        "catgirl_name": "小禾",
        "revision": 0,
        "confirmed_revision": 0,
        "opening": {},
        "turns": [],
    })
    store._write(store._public_archive_path("reused_session"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_foreign",
        "session_id": "reused_session",
        "character_id": "char_foreign",
        "catgirl_name": "小禾",
        "revision": 0,
        "confirmed_revision": 0,
        "opening": {},
        "turns": [],
    })

    assert store.has_pending_public_archive(receipt) is True


def test_restart_cleanup_keeps_the_receipt_that_bounds_a_backfilled_archive(tmp_path):
    """Deleting it would credit the whole legacy backfill on the next recovery."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"backfill-bound").hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "backfilled_session",
        "story_id": "story_backfill",
        "character_id": "char_backfill",
        "catgirl_name": "小禾",
        "revision": 1,
        "archive_through_revision": 1,
        "status": "written",
        "opening_performed_at": "",
    })
    store._write(store._public_archive_path("backfilled_session"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_backfill",
        "session_id": "backfilled_session",
        "character_id": "char_backfill",
        "catgirl_name": "小禾",
        "revision": 2,
        "opening": {},
        "turns": [],
    })

    removed = store.delete_session_receipts("backfilled_session")

    assert removed == 0
    assert store.load(receipt_id) is not None


def test_orphaned_confirmations_with_the_same_receipt_id_both_survive(tmp_path):
    """A reused Session id maps to the same receipt name; the second save must not overwrite the first."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"reused-orphan").hexdigest()
    path = store._receipt_path(receipt_id)
    store._write(path, {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "reused_orphan_session",
        "revision": 1,
        "status": "written",
        "marker": "first",
    })
    assert store._orphan_confirmation_receipt(path) is True
    store._write(path, {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "reused_orphan_session",
        "revision": 2,
        "status": "written",
        "marker": "second",
    })
    assert store._orphan_confirmation_receipt(path) is True

    names = sorted(
        entry.name
        for entry in store.root.iterdir()
        if entry.name.startswith("orphaned-") and entry.name.endswith(f"{receipt_id}.json")
    )
    assert len(names) == 2
    markers = {store._read(store.root / name)["marker"] for name in names}
    assert markers == {"first", "second"}

    # A frozen forget must still take both set-aside copies with the receipt.
    store.delete_forget_files({"archive_files": [], "receipt_files": [f"{receipt_id}.json"]})
    assert not [
        entry for entry in store.root.iterdir() if entry.name.startswith("orphaned-")
    ]


def _damaged_revision_receipt(store, *, session_id, story_id, character_id, name, staged_revision=1):
    """A written receipt whose ``revision`` alone is damaged beside a readable range."""

    receipt_id = "theater_end_" + hashlib.sha1(name.encode()).hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": session_id,
        "story_id": story_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": "?",
        "archive_through_revision": staged_revision,
        "status": "written",
        "opening_performed_at": "",
    })
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": staged_revision,
        "opening": {},
        "turns": [],
    })
    return receipt_id


def test_commit_publishes_a_receipt_whose_revision_alone_is_damaged(tmp_path):
    """The readable range still orders the staged copy, so a damaged sibling field must not block it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _damaged_revision_receipt(
        store,
        session_id="single_field_session",
        story_id="story_single_field",
        character_id="char_single_field",
        name="single-field",
    )

    result = store.commit_staged_public_archive(store.load(receipt_id), session_revision=1)

    assert result.status == "complete"
    published = store._read(store._public_archive_path("single_field_session"))
    assert published["revision"] == 1
    assert published["confirmed_revision"] == 1
    assert not store.has_staged_public_archive(receipt_id)


def test_repair_rebuilds_a_damaged_revision_from_the_readable_range(tmp_path):
    """A range that survived proves the version, so the repair entry must also restore ``revision``."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _damaged_revision_receipt(
        store,
        session_id="repair_single_field",
        story_id="story_repair_single",
        character_id="char_repair_single",
        name="repair-single-field",
        staged_revision=2,
    )

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_single_field")

    assert [item["receipt_id"] for item in repaired] == [receipt_id]
    assert unrepairable == []
    stored = store.load(receipt_id)
    assert stored["revision"] == 2
    assert stored["archive_through_revision"] == 2


def test_commit_publishes_a_receipt_whose_range_alone_is_damaged(tmp_path):
    """A readable ``revision`` orders the staged copy, so the same save must not be refused."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _damaged_range_receipt(
        store,
        session_id="repair_range_commit",
        story_id="story_range_commit",
        character_id="char_range_commit",
        name="range-commit-damaged",
        revision=1,
        staged_revision=1,
    )
    wider = _damaged_range_receipt(
        store,
        session_id="repair_range_commit",
        story_id="story_range_commit",
        character_id="char_range_commit",
        name="range-commit-wider",
        revision=1,
        staged_revision=2,
    )
    unreadable = _damaged_range_receipt(
        store,
        session_id="repair_range_commit",
        story_id="story_range_commit",
        character_id="char_range_commit",
        name="range-commit-unreadable",
        revision="?",
        staged_revision=1,
    )

    result = store.commit_staged_public_archive(store.load(receipt_id), session_revision=1)

    assert result.status == "complete"
    published = store._read(store._public_archive_path("repair_range_commit"))
    assert published["revision"] == 1
    assert published["confirmed_revision"] == 1
    assert not store.has_staged_public_archive(receipt_id)

    # A copy reaching past the version the surviving ``revision`` proves still must not publish.
    assert store.commit_staged_public_archive(store.load(wider), session_revision=2).status == "not_pointed"
    assert store.has_staged_public_archive(wider)

    # Two damaged fields name no version, so the staged copy stays unpublished for repair.
    assert (
        store.commit_staged_public_archive(store.load(unreadable), session_revision=1).status
        == "not_pointed"
    )
    assert store.has_staged_public_archive(unreadable)


def _damaged_range_receipt(
    store, *, session_id, story_id, character_id, name, revision, staged_revision, through="?"
):
    """A written receipt whose readable ``revision`` sits beside a damaged range."""

    receipt_id = "theater_end_" + hashlib.sha1(name.encode()).hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": session_id,
        "story_id": story_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": revision,
        "archive_through_revision": through,
        "status": "written",
        "opening_performed_at": "",
    })
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": staged_revision,
        "opening": {},
        "turns": [],
    })
    return receipt_id


def test_repair_treats_a_negative_version_field_as_unreadable(tmp_path):
    """A negative number names no version, so it must neither pin nor block the repair."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    negative_revision = _damaged_range_receipt(
        store,
        session_id="repair_negative",
        story_id="story_repair_negative",
        character_id="char_repair_negative",
        name="repair-negative-revision",
        revision=-1,
        staged_revision=1,
    )
    negative_range = _damaged_range_receipt(
        store,
        session_id="repair_negative",
        story_id="story_repair_negative",
        character_id="char_repair_negative",
        name="repair-negative-range",
        revision=2,
        staged_revision=2,
        through=-1,
    )

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_negative")

    assert sorted(item["receipt_id"] for item in repaired) == sorted([negative_revision, negative_range])
    assert unrepairable == []
    restored = store.load(negative_revision)
    assert restored["revision"] == 1
    assert restored["archive_through_revision"] == 1
    pinned = store.load(negative_range)
    assert pinned["revision"] == 2
    assert pinned["archive_through_revision"] == 2


def test_repair_refuses_to_widen_the_boundary_a_readable_revision_proves(tmp_path):
    """A surviving ``revision`` is the confirmed boundary; a later staged copy must not replace it."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    widened = _damaged_range_receipt(
        store,
        session_id="repair_range_widen",
        story_id="story_repair_range",
        character_id="char_repair_range",
        name="repair-range-widen",
        revision=1,
        staged_revision=2,
    )
    restored = _damaged_range_receipt(
        store,
        session_id="repair_range_widen",
        story_id="story_repair_range",
        character_id="char_repair_range",
        name="repair-range-restored",
        revision=1,
        staged_revision=1,
    )

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_range_widen")

    assert [item["receipt_id"] for item in repaired] == [restored]
    assert unrepairable == [widened]
    untouched = store.load(widened)
    assert untouched["revision"] == 1
    assert untouched["archive_through_revision"] == "?"
    assert store.has_staged_public_archive(widened)
    fixed = store.load(restored)
    assert fixed["revision"] == 1
    assert fixed["archive_through_revision"] == 1


def _negative_range_published_receipt(store, *, session_id, story_id, character_id, name, revision=1):
    """A pending receipt whose range is a negative number beside the revision it really holds."""

    receipt_id = "theater_end_" + hashlib.sha1(name.encode()).hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": session_id,
        "story_id": story_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": revision,
        "archive_through_revision": -1,
        "status": "pending",
        "archive_request_id": f"theater_archive_{name}",
        "archive_from_revision": 1,
        "include_opening": True,
        "opening_performed_at": "",
    })
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "character_id": character_id,
        "catgirl_name": "小禾",
        "revision": revision,
        "opening": {},
        "turns": [],
    })
    return receipt_id


def test_successor_does_not_reclaim_a_range_a_negative_field_hid(tmp_path):
    """Publication orders by the readable revision, so the watermark and handover must credit it too."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    session_id = "negative_range_handover"
    receipt_id = _negative_range_published_receipt(
        store,
        session_id=session_id,
        story_id="story_negative_handover",
        character_id="char_negative_handover",
        name="negative-handover",
    )
    store._write(store._session_path(session_id), {
        "receipt_id": receipt_id,
        "archived_through_revision": -1,
    })

    written = store.update(
        store.load(receipt_id),
        status="written",
        archive_request_id="theater_archive_negative-handover",
        archive_attempt=1,
    )

    # Marking the receipt written credits the version the publication gate ordered it by, not the
    # negative range: otherwise the successor inherits `archived_through_revision=-1`.
    assert store._read(store._session_path(session_id))["archived_through_revision"] == 1
    assert store.commit_staged_public_archive(written, session_revision=1).status == "complete"

    # The same credit after an interruption between the receipt write and the watermark pointer.
    store._write(store._session_path(session_id), {
        "receipt_id": receipt_id,
        "archived_through_revision": -1,
    })
    assert store.reconcile_written_receipt(store.load(receipt_id)) is True
    assert store._read(store._session_path(session_id))["archived_through_revision"] == 1

    successor = store.create_or_get(SimpleNamespace(
        story_package_id="story_negative_handover",
        session_id=session_id,
        revision=2,
        catgirl_binding={"character_id": "char_negative_handover", "catgirl_name": "小禾"},
        opening_performance={"performance": "开场。"},
        opening_performed_at="",
        performance_history=(),
    ))

    assert successor["receipt_id"] != receipt_id
    assert successor["archive_from_revision"] == 2
    assert successor["include_opening"] is False


def test_archive_retry_rejects_a_version_the_receipt_never_confirmed(tmp_path, monkeypatch):
    """Ordering by the readable range must still refuse a version the client made up."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        damaged = store.load(receipt_id)
        damaged["revision"] = "?"
        store._write(store._receipt_path(receipt_id), damaged)

        fail_commit["value"] = False
        rejected = client.post("/api/theater-numeric/session/archive", json={**payload, "revision": 5})

    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["reason"] == "numeric_end_receipt_mismatch"
    assert store.has_staged_public_archive(receipt_id)


def test_pending_public_archive_clears_when_a_newer_archive_covers_the_receipt(tmp_path):
    """A stale staged copy must not hide an archive that already holds the confirmed version."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"stale-stage-covered").hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "covered_after_resume",
        "story_id": "story_covered",
        "character_id": "char_covered",
        "catgirl_name": "小禾",
        "revision": 2,
        "archive_through_revision": 2,
        "status": "written",
        "opening_performed_at": "",
    })
    # Leftover of the same performance at an older version.
    store._write(store._staged_archive_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_covered",
        "session_id": "covered_after_resume",
        "character_id": "char_covered",
        "catgirl_name": "小禾",
        "revision": 1,
        "opening": {},
        "turns": [],
    })
    store._write(store._public_archive_path("covered_after_resume"), {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story_covered",
        "session_id": "covered_after_resume",
        "character_id": "char_covered",
        "catgirl_name": "小禾",
        "revision": 2,
        "confirmed_revision": 2,
        "opening": {},
        "turns": [],
    })

    assert store.has_pending_public_archive(store.load(receipt_id)) is False


def test_newest_written_receipt_orders_by_its_readable_range(tmp_path):
    """A damaged ``revision`` beside a readable range must still select the newest receipt."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _damaged_revision_receipt(
        store,
        session_id="newest_range_session",
        story_id="story_newest_range",
        character_id="char_newest_range",
        name="newest-range",
        staged_revision=3,
    )

    newest = store.newest_written_receipt_for_session("newest_range_session")

    assert newest is not None
    assert newest["receipt_id"] == receipt_id


def test_repair_refuses_a_staged_copy_below_the_readable_range(tmp_path):
    """The staged copy must equal the range it would be written into, not merely describe the owner."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = _damaged_revision_receipt(
        store,
        session_id="repair_below_range",
        story_id="story_repair_below",
        character_id="char_repair_below",
        name="repair-below-range",
        staged_revision=1,
    )
    receipt = store.load(receipt_id)
    receipt["archive_through_revision"] = 2
    store._write(store._receipt_path(receipt_id), receipt)

    repaired, unrepairable = store.repair_unordered_written_receipts("repair_below_range")

    assert repaired == []
    assert unrepairable == [receipt_id]
    assert store.load(receipt_id)["revision"] == "?"


def test_archive_retry_publishes_when_only_the_receipt_revision_is_damaged(tmp_path, monkeypatch):
    """The retry path must not answer 503 forever because the repair entry skipped this shape."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        damaged = store.load(receipt_id)
        assert damaged["archive_through_revision"] == 0
        damaged["revision"] = "?"
        store._write(store._receipt_path(receipt_id), damaged)

        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

    assert retried.status_code == 200, retried.text
    body = retried.json()
    assert body["archive_public_pending"] is False
    published = store._read(store._public_archive_path(payload["session_id"]))
    assert published is not None
    assert published["confirmed_revision"] == 0
    assert not store.has_staged_public_archive(receipt_id)


def test_newest_written_receipt_falls_back_to_its_readable_revision(tmp_path):
    """A damaged range beside a readable ``revision`` must stay selectable for the backfill."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    receipt_id = "theater_end_" + hashlib.sha1(b"range-damaged").hexdigest()
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "range_damaged_session",
        "story_id": "story_range_damaged",
        "character_id": "char_range_damaged",
        "catgirl_name": "小禾",
        "revision": 2,
        "archive_through_revision": "?",
        "status": "written",
        "opening_performed_at": "",
    })

    newest = store.newest_written_receipt_for_session("range_damaged_session")

    assert newest is not None
    assert newest["receipt_id"] == receipt_id


def test_cleanup_keeps_a_newer_confirmation_over_an_older_archive(tmp_path):
    """An older cold copy proves nothing about a newer confirmed version, so its receipt survives."""

    store = NumericV2ArchiveStore(tmp_path / "theater")
    session = SimpleNamespace(
        story_package_id="story_older_archive",
        session_id="session_older_archive",
        revision=2,
        catgirl_binding={
            "character_id": "character_older_archive",
            "catgirl_name": "小葵",
            "player_address": "哥哥",
        },
        opening_performance={"performance": "开场。"},
        opening_performed_at="2026-12-21T10:00:00+00:00",
        performance_history=(),
    )
    receipt = store.update(store.create_or_get(session), status="written")
    older = SimpleNamespace(**{**vars(session), "revision": 1})
    store._write(
        store._public_archive_path(session.session_id),
        build_numeric_v2_public_archive(title="旧档", session=older, ending=None),
    )
    store._session_path(session.session_id).unlink()

    store.cleanup_receipts(set())

    orphan = store.root / f"orphaned-{receipt['receipt_id']}.json"
    assert orphan.is_file()
    assert store.load(receipt["receipt_id"]) is None
    assert store._read(store._public_archive_path(session.session_id))["revision"] == 1


def test_restart_backfills_a_legacy_receipt_whose_range_is_damaged(tmp_path, monkeypatch):
    """A damaged range beside a readable revision must backfill that revision, not the Session's."""

    store = NumericV2ArchiveStore(tmp_path / "theater")

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    scope = {"story_id": "numeric_v2_contract", "session_id": "legacy_damaged_range_source"}
    with _client(tmp_path, monkeypatch) as client:
        assert client.post("/api/theater-numeric/session/start", json=scope).status_code == 200
        first_end = client.post("/api/theater-numeric/session/end", json={
            **scope, "base_revision": 0, "base_lifecycle_revision": 0,
        }).json()
        archived = client.post("/api/theater-numeric/session/archive", json={
            **scope,
            "revision": 0,
            "end_receipt_id": first_end["end_receipt_id"],
            "archive_request_id": first_end["archive_request_id"],
        })
        assert archived.status_code == 200, archived.text
        receipt = store.load(first_end["end_receipt_id"])
        assert receipt["status"] == "written"
        try:
            store._staged_archive_path(receipt["receipt_id"]).unlink()
        except FileNotFoundError:
            pass
        store._public_archive_path(scope["session_id"]).unlink()
        receipt["archive_through_revision"] = "?"
        store._write(store._receipt_path(receipt["receipt_id"]), receipt)
        resumed = client.post("/api/theater-numeric/session/resume", json={
            **scope,
            "base_revision": 0,
            "base_lifecycle_revision": first_end["session"]["lifecycle_revision"],
        })
        assert resumed.status_code == 200, resumed.text
        assert client.post("/api/theater-numeric/session/input", json={
            **scope,
            "client_turn_id": "continued_beside_damaged_range",
            "base_revision": 0,
            "message": "这段续演内容玩家没有确认归档。",
        }).status_code == 200
        second_end = client.post("/api/theater-numeric/session/end", json={
            **scope,
            "base_revision": 1,
            "base_lifecycle_revision": resumed.json()["session"]["lifecycle_revision"],
        })
        assert second_end.status_code == 200, second_end.text

        restarted = client.post("/api/theater-numeric/session/start", json={
            "story_id": scope["story_id"], "session_id": "legacy_damaged_range_target",
            "replace_existing": True,
        })

        assert restarted.status_code == 200, restarted.text
        published = store._read(store._public_archive_path(scope["session_id"]))
        assert published["revision"] == 0
        assert "这段续演内容玩家没有确认归档。" not in json.dumps(published, ensure_ascii=False)


def test_end_receipt_revision_reports_the_version_a_retry_accepts():
    """The page must be told the same version the retry validation reads from the range."""

    stored = SimpleNamespace(session=SimpleNamespace(revision=1))

    assert numeric_theater_router._end_receipt_revision(
        {"revision": 1, "archive_through_revision": 0}, stored
    ) == 0
    assert numeric_theater_router._end_receipt_revision({"revision": "?"}, stored) == 1
    # A negative range names no version, so the page must show the readable ``revision`` instead.
    assert numeric_theater_router._end_receipt_revision(
        {"revision": 0, "archive_through_revision": -1}, stored
    ) == 0
    both_negative = SimpleNamespace(session=SimpleNamespace(revision=2))
    assert numeric_theater_router._end_receipt_revision(
        {"revision": -1, "archive_through_revision": -1}, both_negative
    ) == 2

def test_a_negative_range_still_accepts_the_receipt_revision_retry():
    """The receipt's damaged range must not make an honest retry answer 409."""

    receipt = {
        "receipt_id": "theater_end_" + "b" * 40,
        "story_id": "story_negative_range",
        "session_id": "session_negative_range",
        "revision": 0,
        "archive_through_revision": -1,
        "status": "written",
    }

    class _Store:
        async def aload(self, receipt_id: str):
            assert receipt_id == receipt["receipt_id"]
            return dict(receipt)

    payload = {
        "end_receipt_id": receipt["receipt_id"],
        "story_id": receipt["story_id"],
        "session_id": receipt["session_id"],
        "revision": 0,
    }
    assert asyncio.run(numeric_theater_router._validated_receipt(_Store(), payload)) == receipt
    with pytest.raises(numeric_v2_archive.NumericV2ArchiveError) as mismatch:
        asyncio.run(numeric_theater_router._validated_receipt(_Store(), {**payload, "revision": 1}))
    assert str(mismatch.value) == "numeric_end_receipt_mismatch"


def test_numeric_rebuild_credits_the_written_receipt_it_selected(tmp_path):
    """A lost pointer must credit the selected written receipt by its readable version field."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_rebuild_competing_written",
        session_id="rebuild_competing_written_session",
        revision=3,
        catgirl_binding={
            "character_id": "character_rebuild_competing",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    base = dict(store.create_or_get(session))
    base["status"] = "written"
    older = dict(base, receipt_id="theater_end_" + "a" * 40, revision=1, archive_through_revision=1)
    newer = dict(base, receipt_id="theater_end_" + "b" * 40, revision=2, archive_through_revision="?")
    store._write(store._receipt_path(older["receipt_id"]), older)
    store._write(store._receipt_path(newer["receipt_id"]), newer)
    # No staged copies and no cold archive: only the receipts outlive the lost pointer, and the
    # newer one wins selection on its readable ``revision`` while its range is damaged.
    store._receipt_path(str(base["receipt_id"])).unlink()
    next(store.root.glob("session-*.json")).unlink()

    rebuilt = store.create_or_get(session)

    # The readable range of the newer receipt is 2, so only the last turn stays to be saved.
    assert rebuilt["status"] == "pending"
    assert rebuilt["archive_from_revision"] == 3
    assert store._read(store._session_path(session.session_id)) == {
        "receipt_id": rebuilt["receipt_id"],
        "archived_through_revision": 2,
    }

def test_numeric_written_pointer_reconciles_by_a_readable_revision(tmp_path):
    """A crash between the receipt and pointer writes must still repair a damaged range."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_reconcile_damaged_range",
        session_id="reconcile_damaged_range_session",
        revision=1,
        catgirl_binding={
            "character_id": "character_reconcile_damaged",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = dict(store.update(store.create_or_get(session), status="written"))
    receipt_id = str(receipt["receipt_id"])
    receipt["archive_through_revision"] = "?"
    store._write(store._receipt_path(receipt_id), receipt)
    # The pointer never advanced past the crash: only the receipt itself knows the confirmation.
    store._write(store._session_path(session.session_id), {
        "receipt_id": receipt_id,
        "archived_through_revision": 0,
    })

    rebuilt = store.create_or_get(session)

    assert rebuilt["receipt_id"] == receipt_id
    assert store._read(store._session_path(session.session_id)) == {
        "receipt_id": receipt_id,
        "archived_through_revision": 1,
    }


def test_cleanup_preserves_the_staged_body_of_an_unparseable_receipt(tmp_path):
    """A receipt that no longer parses must not be the reason its staged body is deleted."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_damaged_receipt_staged_body",
        session_id="damaged_receipt_staged_body",
        revision=2,
        catgirl_binding={
            "character_id": "character_damaged_staged_body",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    staged_path = store._staged_archive_path(receipt_id)
    assert staged_path.is_file()

    # Crash before publishing, then the receipt itself becomes unreadable: the staged copy is still
    # the only complete body of a save the player was told had landed.
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")

    result = store.cleanup_receipts(set())

    assert result["receipts_removed"] == 1
    assert not staged_path.exists()
    assert store.has_staged_public_archive(receipt_id) is False
    quarantined = sorted(store.public_archive_quarantine_root.glob(f"unverifiable-*staged-theater_end_*.json"))
    assert [path for path in quarantined if receipt_id in path.name], quarantined
    kept = [path for path in quarantined if receipt_id in path.name][0]
    assert "turns" in kept.read_text(encoding="utf-8")


def test_cleanup_keeps_an_unparseable_receipt_and_its_body_until_quarantine_succeeds(tmp_path):
    """A failed quarantine must keep the staged body and the receipt that still names it."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_damaged_receipt_quarantine_retry",
        session_id="damaged_receipt_quarantine_retry",
        revision=2,
        catgirl_binding={
            "character_id": "character_damaged_quarantine_retry",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    assert staged_path.is_file()
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")
    # A regular file where the quarantine directory belongs makes its creation fail while deleting the
    # source still succeeds: nothing but the retry pairing keeps the only complete body of the save.
    blocker = store.public_archive_quarantine_root
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("blocked", encoding="utf-8")

    kept = store.cleanup_receipts(set())

    assert kept["receipts_removed"] == 0
    assert receipt_path.is_file()
    assert staged_path.is_file()
    assert "turns" in staged_path.read_text(encoding="utf-8")

    blocker.unlink()
    retried = store.cleanup_receipts(set())

    assert retried["receipts_removed"] == 1
    assert not receipt_path.exists()
    assert not staged_path.exists()
    quarantined = [
        path
        for path in store.public_archive_quarantine_root.glob("unverifiable-*staged-theater_end_*.json")
        if receipt_id in path.name
    ]
    assert quarantined, sorted(store.public_archive_quarantine_root.iterdir())
    assert "turns" in quarantined[0].read_text(encoding="utf-8")


def test_cleanup_removes_a_damaged_receipt_whose_staged_body_is_already_gone(tmp_path):
    """A damaged receipt with nothing staged holds no body: keeping it only breaks later scope scans."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_damaged_receipt_without_body",
        session_id="damaged_receipt_without_body",
        revision=2,
        catgirl_binding={
            "character_id": "character_damaged_without_body",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    store._staged_archive_path(receipt_id).unlink()
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")
    blocker = store.public_archive_quarantine_root
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("blocked", encoding="utf-8")

    result = store.cleanup_receipts(set())

    # The quarantine directory is unusable, but there is no body to preserve, so the broken receipt
    # still has to go: leaving it behind aborts every later strict scope scan on read failure.
    assert result["receipts_removed"] == 1
    assert not receipt_path.exists()


def test_cleanup_keeps_a_blocked_story_pointer_whose_receipt_no_longer_parses(tmp_path):
    """A blocked story keeps its pointer watermark even when only the staged body names it."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_blocked_pointer_damaged_receipt",
        session_id="blocked_pointer_damaged_receipt",
        revision=2,
        catgirl_binding={
            "character_id": "character_blocked_pointer",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    pointer_path = store._session_path(session.session_id)
    assert pointer_path.is_file()
    pointer_before = pointer_path.read_bytes()
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    # The staged body still names the blocked story, so the receipt and body survive; the pointer is
    # the only record of the watermark that story was confirmed through and has to survive with them.
    assert result["receipts_removed"] == 0
    assert result["pointers_removed"] == 0
    assert receipt_path.is_file()
    assert staged_path.is_file()
    assert pointer_path.is_file()
    assert pointer_path.read_bytes() == pointer_before


def test_cleanup_keeps_a_blocked_story_pointer_whose_receipt_is_not_an_object(tmp_path):
    """A receipt that reads as valid JSON but no object is as unusable as one that fails to parse."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_blocked_pointer_non_object_receipt",
        session_id="blocked_pointer_non_object_receipt",
        revision=2,
        catgirl_binding={
            "character_id": "character_blocked_pointer_non_object",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    pointer_path = store._session_path(session.session_id)
    pointer_before = pointer_path.read_bytes()
    receipt_path.write_text("[]", encoding="utf-8")

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    # Neither the pointer, the receipt, nor the body names the blocked story any more, but the whole
    # recovery state still belongs to it: dropping the watermark while keeping the body breaks it.
    assert result["receipts_removed"] == 0
    assert result["pointers_removed"] == 0
    assert pointer_path.is_file()
    assert pointer_path.read_bytes() == pointer_before
    assert receipt_path.is_file()
    assert staged_path.is_file()


def test_cleanup_drops_a_pointer_whose_receipt_id_is_malformed_while_stories_are_blocked(tmp_path):
    """A malformed receipt id must not abort startup cleanup just because a story is blocked."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_blocked_malformed_pointer",
        session_id="blocked_malformed_pointer",
        revision=2,
        catgirl_binding={
            "character_id": "character_blocked_malformed_pointer",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    store.create_or_get(session)
    pointer_path = store._session_path(session.session_id)
    pointer_path.write_text(
        '{"receipt_id": "bad", "archived_through_revision": 1}',
        encoding="utf-8",
    )

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    # The id cannot name a staged copy, so the ownership check has nothing to read: the pointer is a
    # broken record and has to be dropped, exactly as it was before blocked stories were protected.
    assert result["pointers_removed"] == 1
    assert not pointer_path.exists()


def test_cleanup_keeps_a_staged_body_that_is_not_an_object_for_a_blocked_story(tmp_path):
    """A staged body that is valid JSON but not an object may still belong to a blocked story."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_blocked_non_object_body",
        session_id="blocked_non_object_body",
        revision=2,
        catgirl_binding={
            "character_id": "character_blocked_non_object",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    assert staged_path.is_file()
    # A truncated rewrite can leave valid JSON that is not an object; the story it belonged to can no
    # longer be read, which is exactly why it must not be treated as an unowned leftover.
    staged_path.write_text("[]", encoding="utf-8")
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")
    store._session_path(session.session_id).unlink()

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    assert result["receipts_removed"] == 0
    assert receipt_path.is_file()
    assert staged_path.is_file()
    assert staged_path.read_text(encoding="utf-8") == "[]"


def test_cleanup_keeps_a_non_object_staged_body_without_a_receipt_for_a_blocked_story(tmp_path):
    """An orphan body that cannot name its story may still belong to a blocked one."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_blocked_readable_receipt",
        session_id="blocked_readable_receipt",
        revision=2,
        catgirl_binding={
            "character_id": "character_blocked_readable_receipt",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    staged_path = store._staged_archive_path(receipt_id)
    assert staged_path.is_file()
    staged_path.write_text("[]", encoding="utf-8")
    # Without its receipt nothing but the body can name the story, and it no longer can: a recovery
    # rollback may still be waiting on this story, so the body is not an unowned leftover.
    store._receipt_path(receipt_id).unlink()

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    assert result["receipts_removed"] == 0
    assert staged_path.is_file()
    assert staged_path.read_text(encoding="utf-8") == "[]"


def test_cleanup_keeps_a_damaged_receipt_whose_body_belongs_to_a_blocked_story(tmp_path):
    """A recovery-blocked story keeps its receipt and staged body exactly as they are."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_damaged_receipt_blocked",
        session_id="damaged_receipt_blocked",
        revision=2,
        catgirl_binding={
            "character_id": "character_damaged_blocked",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    store._receipt_path(receipt_id).write_text("{damaged", encoding="utf-8")

    result = store.cleanup_receipts(set(), skip_story_ids={session.story_package_id})

    # The staged body still names the blocked story even though the receipt no longer parses: the pair
    # must survive so a later deletion rollback keeps owning it.
    assert result["receipts_removed"] == 0
    assert receipt_path.is_file()
    assert staged_path.is_file()
    assert "turns" in staged_path.read_text(encoding="utf-8")


def test_quarantine_reports_failure_when_the_staged_copy_survives_a_vanished_target(tmp_path, monkeypatch):
    """A destination directory deleted between mkdir and the move is not a successful quarantine."""

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_quarantine_vanished_target",
        session_id="quarantine_vanished_target",
        revision=1,
        catgirl_binding={
            "character_id": "character_quarantine_vanished",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt_id = str(receipt["receipt_id"])
    staged_path = store._staged_archive_path(receipt_id)
    assert staged_path.is_file()

    def vanish(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(numeric_v2_archive.os, "replace", vanish)
    assert store.quarantine_unverifiable_staged_archive({"receipt_id": receipt_id}) is False
    assert staged_path.is_file()

    monkeypatch.undo()
    assert store.quarantine_unverifiable_staged_archive({"receipt_id": receipt_id}) is True
    assert not staged_path.exists()


def test_cleanup_quarantines_the_body_of_a_receipt_that_reads_as_a_non_object(tmp_path):
    """Valid JSON that is not an object names no story: its staged copy must be set aside, not deleted."""  # noqa: DOCSTRING_CJK

    store = NumericV2ArchiveStore(tmp_path)
    session = SimpleNamespace(
        story_package_id="story_non_object_receipt_body",
        session_id="non_object_receipt_body",
        revision=2,
        catgirl_binding={
            "character_id": "character_non_object_body",
            "catgirl_name": "小葵",
        },
        player_address="哥哥",
        opening_performance={"performance": "你来了。"},
        performance_history=(),
    )
    receipt = store.create_or_get(session)
    store.stage_public_archive(receipt=receipt, title="待发布", session=session, ending=None)
    receipt = store.update(receipt, status="written")
    receipt_id = str(receipt["receipt_id"])
    receipt_path = store._receipt_path(receipt_id)
    staged_path = store._staged_archive_path(receipt_id)
    staged_before = staged_path.read_bytes()
    receipt_path.write_text("[]", encoding="utf-8")

    result = store.cleanup_receipts(set())

    # The staged body is the only copy of a confirmed save: a receipt that cannot name its story must
    # not be the reason it goes, so it takes the same quarantine path as one that fails to parse.
    assert result["receipts_removed"] == 1
    assert not receipt_path.exists()
    assert not staged_path.exists()
    quarantined = [
        path
        for path in store.public_archive_quarantine_root.glob("unverifiable-*staged-theater_end_*.json")
        if receipt_id in path.name
    ]
    assert quarantined, sorted(store.public_archive_quarantine_root.iterdir())
    assert quarantined[0].read_bytes() == staged_before


def test_archive_retry_refuses_to_publish_a_recovery_blocked_story(tmp_path, monkeypatch):
    """A written retry must not publish a cold archive of a story awaiting delete rollback."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        assert store.has_pending_public_archive(store.load(receipt_id))
        key = str((tmp_path / "theater").resolve())
        numeric_v2_maintenance._RECOVERY_BLOCKED_STORIES[key] = frozenset({payload["story_id"]})
        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

    assert retried.status_code == 422, retried.text
    assert retried.json()["reason"] == "numeric_story_recovery_pending"
    # Refused, not answered as written: the receipt and its staged copy stay for recovery.
    assert store.has_staged_public_archive(receipt_id)
    assert store._read(store._public_archive_path(payload["session_id"])) is None


def _prepare_pending_delete_transaction(tmp_path, story_id):
    """Leave a prepared delete transaction on disk, as a restart after an interrupted delete does."""

    from services.theater import numeric_v2_maintenance as maintenance

    transaction = tmp_path / "theater" / "numeric_v2" / "delete_transactions" / "tx_pending_delete"
    transaction.mkdir(parents=True, exist_ok=True)
    (transaction / "manifest.json").write_text(
        json.dumps(
            {
                "schema": maintenance.DELETE_TRANSACTION_SCHEMA,
                "story_id": story_id,
                "state": "prepared",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_written_retry_refuses_a_delete_still_prepared_on_disk(tmp_path, monkeypatch):
    """The first written retry after a restart must see a pending delete without a recovery pass."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        assert store.has_pending_public_archive(store.load(receipt_id))
        # Simulate a restart: nothing was recovered into memory yet, while the interrupted delete of
        # this story is still prepared on disk.
        numeric_v2_maintenance._RECOVERY_BLOCKED_STORIES.clear()
        _prepare_pending_delete_transaction(tmp_path, payload["story_id"])
        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

        assert retried.status_code == 422, retried.text
        assert retried.json()["reason"] == "numeric_story_recovery_pending"
        assert store.has_staged_public_archive(receipt_id)
        assert store._read(store._public_archive_path(payload["session_id"])) is None
        # A transaction that is only waiting for its directory cleanup no longer blocks the publish.
        manifest_path = (
            tmp_path / "theater" / "numeric_v2" / "delete_transactions"
            / "tx_pending_delete" / "manifest.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["state"] = "rolled_back"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        published = client.post("/api/theater-numeric/session/archive", json=payload)

    assert published.status_code == 200, published.text
    assert published.json()["status"] == "already_written"
    assert store.has_staged_public_archive(receipt_id) is False


def test_recovery_barrier_matches_the_replay_startup_recovery_does(tmp_path):
    """Only a transaction recovery replays may hold a later publish back.

    A state this version does not know is kept in place by startup recovery, never replayed and never
    cleared. Blocking a publish on it would lock the story for good: its delete is refused by the same
    answer, so nothing in the app could ever settle the transaction (5028571211).
    """  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance as maintenance

    (tmp_path / "theater").mkdir()
    _prepare_pending_delete_transaction(tmp_path, "story_unknown_state")
    manifest_path = (
        tmp_path / "theater" / "numeric_v2" / "delete_transactions"
        / "tx_pending_delete" / "manifest.json"
    )
    root = tmp_path / "theater"
    assert maintenance.numeric_v2_story_recovery_pending(root, "story_unknown_state")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["state"] = "prepared-but-unsettled"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    assert not maintenance.numeric_v2_story_recovery_pending(root, "story_unknown_state")
    assert not maintenance.numeric_v2_story_recovery_pending(root, "another_story")


def test_written_retry_rechecks_recovery_state_under_the_publish_locks(tmp_path, monkeypatch):
    """A delete prepared while the retry waits for the locks must still stop the publish."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    store = NumericV2ArchiveStore(tmp_path / "theater")
    original_commit = NumericV2ArchiveStore.commit_staged_public_archive
    fail_commit = {"value": True}

    def flaky_commit(self, receipt, **kwargs):
        if fail_commit["value"]:
            raise PermissionError("cold archive storage is busy")
        return original_commit(self, receipt, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    def block_while_waiting(self, receipt):
        # The first read happens before the locks are taken, so preparing the delete here models one
        # that started after the barrier was already consulted once.
        _prepare_pending_delete_transaction(tmp_path, str(receipt.get("story_id") or ""))
        return True

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(NumericV2ArchiveStore, "commit_staged_public_archive", flaky_commit)
    with _client(tmp_path, monkeypatch) as client:
        payload = _ended_archive_payload(client)
        first = client.post("/api/theater-numeric/session/archive", json=payload)
        assert first.status_code == 502, first.text
        receipt_id = payload["end_receipt_id"]
        assert store.has_pending_public_archive(store.load(receipt_id))
        monkeypatch.setattr(NumericV2ArchiveStore, "has_pending_public_archive", block_while_waiting)
        fail_commit["value"] = False
        retried = client.post("/api/theater-numeric/session/archive", json=payload)

    assert retried.status_code == 422, retried.text
    assert retried.json()["reason"] == "numeric_story_recovery_pending"
    assert store.has_staged_public_archive(receipt_id)
    assert store._read(store._public_archive_path(payload["session_id"])) is None


def test_failed_delete_rollback_registers_the_story_for_the_process(tmp_path, monkeypatch):
    """A rollback this process cannot finish must block the story before the lock is released."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance
    from services.theater.numeric_v2_store import NumericV2StoreError

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    root = tmp_path / "theater"
    transaction_dir = root / "numeric_v2" / "delete_transactions" / "tx_rollback_failed"
    transaction_dir.mkdir(parents=True)
    manifest = {
        "story_id": "story_delete_rollback",
        "quarantined_archive_files": [],
        "quarantined_session_files": [],
    }

    def fail_restore(*args, **kwargs):
        raise OSError("rollback storage is busy")

    def fail_delete(*args, **kwargs):
        raise OSError("session storage is busy")

    monkeypatch.setattr(
        numeric_v2_maintenance,
        "_prepare_delete_transaction",
        lambda *args, **kwargs: (transaction_dir, transaction_dir / "manifest.json", manifest),
    )
    monkeypatch.setattr(numeric_v2_maintenance, "_delete_numeric_v2_sessions_unlocked", fail_delete)
    monkeypatch.setattr(numeric_v2_maintenance, "_restore_delete_transaction", fail_restore)
    with pytest.raises(NumericV2StoreError) as excinfo:
        numeric_v2_maintenance._delete_story_files(
            root, SimpleNamespace(), "story_delete_rollback",
        )

    assert "numeric_story_delete_rollback_failed" in str(excinfo.value)
    # The transaction directory is settled right after the failure, so nothing on disk remembers the
    # story; the in-memory barrier is what keeps a later publish of its cold archive closed.
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(root, "story_delete_rollback")
    assert not numeric_v2_maintenance.numeric_v2_story_recovery_pending(root, "another_story")

    # The once-per-root maintenance pass runs later in the same process; its recovery result must
    # merge with (not replace) a block that already failed here.
    (root / "numeric_v2" / "packages").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        numeric_v2_maintenance, "recover_numeric_v2_delete_transactions",
        lambda theater_root, recovered=None: set(),
    )
    numeric_v2_maintenance._MAINTAINED_ROOTS.discard(str(root.resolve()))
    numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        root, NumericV2PackageRegistry(root / "numeric_v2" / "packages"),
        character_ids_by_name={},
    )
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(root, "story_delete_rollback")


def test_story_delete_prepared_during_generation_blocks_the_commit(tmp_path, monkeypatch):
    """A delete started while the opening generates is re-checked under the commit locks."""  # noqa: DOCSTRING_CJK

    from services.theater import numeric_v2_maintenance

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    client = _client(tmp_path, monkeypatch)

    async def opening(*args, **kwargs):
        # Another window deletes the story meanwhile and its rollback cannot finish, so only the
        # prepared transaction on disk remembers the story.
        _prepare_pending_delete_transaction(tmp_path, "numeric_v2_contract")
        return _performance("这是重新生成的新开场。", opening=True)

    monkeypatch.setattr(numeric_theater_router.NumericV2Actor, "generate_opening", opening)
    with client:
        started = client.post(
            "/api/theater-numeric/session/start",
            json={"story_id": "numeric_v2_contract", "session_id": "recovery_race"},
        )

    assert started.status_code == 422, started.text
    assert started.json()["reason"] == "numeric_story_recovery_pending"
    assert not (
        tmp_path / "theater" / "numeric_v2" / "sessions" / "recovery_race.json"
    ).exists()
