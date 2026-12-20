import asyncio
import ast
import copy
import importlib
import inspect
import json
import os
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from main_routers.shared_state import init_shared_state


@contextmanager
def _memory_http_clients(client):
    """Cover both the shared release/replay client and the separate reload client."""
    with (
        patch("utils.internal_http_client.get_internal_http_client", return_value=client),
        patch("main_routers.characters_router.notify.httpx.AsyncClient", return_value=client),
    ):
        yield


@contextmanager
def _isolated_sidecar_stores(memory_dir):
    """Swap the three sidecar singletons for FRESH instances.

    Saving the module globals and restoring them is not enough. These tests
    mutate ``_cache`` and ``_retired`` on the EXISTING objects, and putting the
    same reference back leaves those mutations in place -- so an entry another
    test also uses is silently dropped and the suite becomes order-dependent.
    """
    import memory.anti_repeat as anti_repeat_module
    import memory.anti_repeat_effects as effects_module
    import memory.startup_greeting_history as greeting_module

    config_manager = SimpleNamespace(memory_dir=str(memory_dir))
    store = effects_module.AntiRepeatEffectStore()
    store._config_manager = config_manager
    corpus = anti_repeat_module.AntiRepeatCorpus()
    corpus._config_manager = config_manager
    greeting = greeting_module.StartupGreetingHistory(config_manager)

    previous = (
        effects_module._GLOBAL_STORE,
        anti_repeat_module._GLOBAL_CORPUS,
        greeting_module._GLOBAL_HISTORY,
    )
    effects_module._GLOBAL_STORE = store
    anti_repeat_module._GLOBAL_CORPUS = corpus
    greeting_module._GLOBAL_HISTORY = greeting
    try:
        yield (store, corpus, greeting)
    finally:
        (
            effects_module._GLOBAL_STORE,
            anti_repeat_module._GLOBAL_CORPUS,
            greeting_module._GLOBAL_HISTORY,
        ) = previous

def _make_role_state_for_test(session_managers: dict) -> dict:
    """Seed role_state with pre-existing session_managers (post-#855 + cross_server async).

    The legacy 6-dict layout (sync_message_queue / sync_shutdown_event /
    session_manager / session_id / sync_process / websocket_locks) was
    consolidated into RoleState on main. ``sync_shutdown_event`` /
    ``sync_process`` were further removed when cross_server moved from
    daemon thread to a main-loop ``asyncio.Task`` (now ``sync_task``).
    Tests that only care about seeding session_manager construct stub
    RoleState entries with live Queue / asyncio.Lock so adapters don't
    crash on attribute access.
    """
    # Import lazily to avoid circular import at module load time
    from app.main_server import RoleState, _SyncMessageQueue
    return {
        name: RoleState(
            sync_message_queue=_SyncMessageQueue(),
            websocket_lock=asyncio.Lock(),
            session_manager=session_manager,
        )
        for name, session_manager in session_managers.items()
    }
from tests.fake_clock import patch_module_clock
from utils.config_manager import ConfigManager
from utils.cloudsave_runtime import (
    CLOUDSAVE_DISABLED_ENV,
    MaintenanceModeError,
    ROOT_MODE_BOOTSTRAP_IMPORTING,
    bootstrap_local_cloudsave_environment,
)


def _make_config_manager(tmp_root: Path):
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager,
        "_get_standard_data_directory_candidates",
        return_value=[tmp_root],
    ), patch.object(
        ConfigManager,
        "get_legacy_app_root_candidates",
        return_value=[],
    ), patch.object(
        ConfigManager,
        "_get_project_root",
        return_value=tmp_root,
    ):
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [tmp_root]
    config_manager.get_legacy_app_root_candidates = lambda: []
    config_manager.project_memory_dir = tmp_root / "memory" / "store"
    return config_manager


def reload_module(module_name: str):
    module = importlib.import_module(module_name)
    return importlib.reload(module)


@pytest.fixture
def characters_clock(monkeypatch):
    """Monotonic clock of the characters cache; ``advance`` skips write-back backoffs."""
    import utils.config_manager.characters as characters_module

    clock = SimpleNamespace(now=1000.0)

    def advance(seconds=3600.0):  # default: past any write-back backoff
        clock.now += seconds

    clock.advance = advance
    patch_module_clock(monkeypatch, characters_module, monotonic=lambda: clock.now)
    return clock


@pytest.mark.unit
def test_catgirl_character_ids_are_persisted_and_duplicate_ids_are_repaired(
    tmp_path,
):
    cm = _make_config_manager(tmp_path)
    duplicate_id = "character_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    cm.save_characters(
        {
            "当前猫娘": "A",
            "猫娘": {
                "A": {"_reserved": {"character_id": duplicate_id}},
                "B": {"_reserved": {"character_id": duplicate_id}},
                "C": {},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )
    with cm._characters_cache_lock:
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None

    migrated = cm.load_characters()
    character_ids = [
        migrated["猫娘"][name]["_reserved"]["character_id"]
        for name in ("A", "B", "C")
    ]

    assert character_ids[0] == duplicate_id
    assert len(set(character_ids)) == 3
    assert all(value.startswith("character_") and len(value) == 42 for value in character_ids)
    assert [
        cm.load_characters()["猫娘"][name]["_reserved"]["character_id"]
        for name in ("A", "B", "C")
    ] == character_ids


@pytest.mark.unit
def test_catgirl_character_id_stays_stable_when_migration_write_is_temporarily_blocked(
    tmp_path, characters_clock,
):
    cm = _make_config_manager(tmp_path)
    cm.save_characters(
        {
            "当前猫娘": "Legacy",
            "猫娘": {"Legacy": {}},
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )
    with cm._characters_cache_lock:
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None

    with patch.object(cm, "save_characters", side_effect=OSError("readonly")):
        first = cm.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"]
        second = cm.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"]

    assert first == second
    # After writes recover, the cache fast path must first persist the same ID; clearing cache and rereading must remain consistent.
    characters_clock.advance()  # past the write-back backoff
    persisted = cm.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"]
    with cm._characters_cache_lock:
        assert cm._characters_dirty is False
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None
    reloaded = cm.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"]

    assert persisted == first
    assert reloaded == first


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["mtime", "stat_missing", "read", "missing"])
def test_dirty_character_identity_survives_subsequent_source_read_failure(
    tmp_path, failure, characters_clock,
):
    cm = _make_config_manager(tmp_path)
    cm.save_characters({"当前猫娘": "Legacy", "猫娘": {"Legacy": {}}, "主人": {}}, bypass_write_fence=True)
    cm._characters_cache = None
    with patch.object(cm, "save_characters", side_effect=OSError("readonly")):
        first = cm.load_characters()
    assert cm._characters_dirty
    if failure in {"mtime", "stat_missing"}:
        error = FileNotFoundError("missing") if failure == "stat_missing" else OSError("unreadable")
        with patch("utils.config_manager.characters._characters_file_signature", side_effect=error), \
             patch.object(cm, "save_characters") as save:
            loaded = cm.load_characters()
            save.assert_not_called()
    else:
        error = FileNotFoundError("missing") if failure == "missing" else OSError("unreadable")
        # A changed signature forces a re-read, which then fails.
        with patch("utils.config_manager.characters._characters_file_signature", return_value=(-1, -1)), \
             patch("builtins.open", side_effect=error):
            loaded = cm.load_characters()
    assert loaded == first
    assert cm._characters_dirty
    characters_clock.advance()  # past the write-back backoff
    assert cm.load_characters() == first
    assert not cm._characters_dirty


@pytest.mark.unit
def test_character_read_failure_never_persists_fallback_defaults(tmp_path):
    """A corrupt character file must trigger only an in-memory fallback, never replacement with default characters."""  # noqa: DOCSTRING_CJK

    cm = _make_config_manager(tmp_path)
    characters_path = cm.config_dir / "characters.json"
    characters_path.parent.mkdir(parents=True, exist_ok=True)
    malformed_payload = '{"猫娘":'
    characters_path.write_text(malformed_payload, encoding="utf-8")
    with cm._characters_cache_lock:
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None
        cm._characters_dirty = False

    loaded = cm.load_characters()
    loaded_again = cm.load_characters()

    assert loaded == cm._characters_cache
    assert loaded_again == loaded
    assert all(
        catgirl.get("_reserved", {}).get("character_id", "").startswith("character_")
        for catgirl in loaded.get("猫娘", {}).values()
    )
    assert characters_path.read_text(encoding="utf-8") == malformed_payload
    assert cm._characters_dirty is False


@pytest.mark.unit
@pytest.mark.parametrize("warm_cache", [False, True])
def test_character_audit_rejects_unpersisted_ids_and_reuses_them_after_retry(tmp_path, warm_cache):
    from services.theater.numeric_v2_identity import numeric_v2_character_ids

    cm = _make_config_manager(tmp_path)
    cm.save_characters({"当前猫娘": "Legacy", "猫娘": {"Legacy": {}}, "主人": {}}, bypass_write_fence=True)
    cm._characters_cache = None
    with patch.object(cm, "save_characters", side_effect=OSError("readonly")):
        if warm_cache:
            cm.load_characters()
        with pytest.raises(ValueError, match="numeric_character_config_unavailable"):
            numeric_v2_character_ids(cm)
        assert cm._characters_dirty
        cached_id = cm._characters_cache["猫娘"]["Legacy"]["_reserved"]["character_id"]
        # Normal chat retains the existing in-memory fallback behavior.
        assert cm.load_characters()["猫娘"]["Legacy"]["_reserved"]["character_id"] == cached_id
    assert numeric_v2_character_ids(cm) == {"Legacy": cached_id}
    assert not cm._characters_dirty


@pytest.mark.unit
@pytest.mark.parametrize("authoritative", [False, True])
def test_missing_character_file_retries_dirty_identity_after_write_recovers(
    tmp_path, authoritative, characters_clock,
):
    from services.theater.numeric_v2_identity import numeric_v2_character_ids

    cm = _make_config_manager(tmp_path)
    path = Path(cm.get_config_path("characters.json"))
    assert not path.exists()
    with patch.object(cm, "save_characters", side_effect=OSError("readonly")):
        first = cm.load_characters()
        assert cm._characters_dirty and cm._characters_cache_mtime is None
        with pytest.raises(ValueError, match="numeric_character_config_unavailable"):
            numeric_v2_character_ids(cm)
        assert cm.load_characters() == first
    # A stat permission failure does not establish that the source is absent.
    with patch(
        "utils.config_manager.characters._characters_file_signature",
        side_effect=PermissionError("unreadable"),
    ), patch.object(cm, "save_characters") as save:
        assert cm.load_characters() == first
        with pytest.raises(ValueError, match="numeric_character_config_unavailable"):
            numeric_v2_character_ids(cm)
        save.assert_not_called()
    characters_clock.advance()  # past the write-back backoff
    assert cm.load_characters(require_authoritative=authoritative) == first
    assert not cm._characters_dirty
    assert json.loads(path.read_text(encoding="utf-8")) == first
    assert numeric_v2_character_ids(cm) == {
        name: profile["_reserved"]["character_id"] for name, profile in first["猫娘"].items()
    }


def _legacy_characters_under_write_fence(tmp_path: Path):
    """A legacy card without character_id, loaded once a maintenance fence is up."""
    from utils.cloudsave_runtime import ROOT_MODE_MAINTENANCE_READONLY, set_root_mode

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    cm.save_characters(
        {"当前猫娘": "Legacy", "猫娘": {"Legacy": {}}, "主人": {}}, bypass_write_fence=True,
    )
    with cm._characters_cache_lock:
        cm._characters_cache = None
    set_root_mode(cm, ROOT_MODE_MAINTENANCE_READONLY)
    return cm


class _ForbiddenLock:
    def __enter__(self):
        raise AssertionError("characters slow path taken")

    def __exit__(self, *_exc):
        return False


def _legacy_id(characters: dict) -> str:
    return characters["猫娘"]["Legacy"]["_reserved"]["character_id"]


@pytest.mark.unit
def test_selected_binding_retries_immediately_when_write_fence_lifts(tmp_path, characters_clock):
    from utils.cloudsave_runtime import ROOT_MODE_NORMAL, set_root_mode

    cm = _legacy_characters_under_write_fence(tmp_path)
    transient_id = _legacy_id(cm.load_characters())
    assert cm._characters_dirty
    set_root_mode(cm, ROOT_MODE_NORMAL)
    snapshot = cm.load_character_binding_snapshot('Legacy')
    assert _legacy_id(snapshot) == transient_id
    assert not cm._characters_dirty
    persisted = json.loads(Path(cm.get_config_path('characters.json')).read_text(encoding='utf-8'))
    assert _legacy_id(persisted) == transient_id


@pytest.mark.unit
def test_dirty_character_write_back_backs_off_during_a_write_fence(tmp_path, characters_clock):
    """Reads during a maintenance window do not retry the rejected save every time."""
    from utils.cloudsave_runtime import ROOT_MODE_NORMAL, set_root_mode

    cm = _legacy_characters_under_write_fence(tmp_path)
    path = Path(cm.get_config_path("characters.json"))
    with patch.object(cm, "save_characters", wraps=cm.save_characters) as save:
        character_id = _legacy_id(cm.load_characters())
        assert save.call_count == 1 and cm._characters_dirty
        # Served from the fast path: no reload lock, no re-read.
        with patch.object(cm, "_characters_reload_lock", _ForbiddenLock()):
            for _ in range(5):
                assert _legacy_id(cm.load_characters()) == character_id
        characters_clock.advance(29)
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 1

        # The window expired: one retry, rejected again, and a longer wait.
        characters_clock.advance(2)
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 2
        characters_clock.advance(31)
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 2
        characters_clock.advance(30)
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 3

        # Authoritative callers still retry and still refuse an unpersisted id.
        with pytest.raises(MaintenanceModeError):
            cm.load_characters(require_authoritative=True)
        assert save.call_count == 4

        # The fence lifts: the next retry after the backoff persists the same id.
        set_root_mode(cm, ROOT_MODE_NORMAL)
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 4 and cm._characters_dirty
        characters_clock.advance()
        assert _legacy_id(cm.load_characters()) == character_id
        assert save.call_count == 5
    assert not cm._characters_dirty
    assert _legacy_id(json.loads(path.read_text(encoding="utf-8"))) == character_id
    assert cm._characters_dirty_retry_at is None


@pytest.mark.unit
def test_dirty_character_write_back_retries_at_once_when_the_file_changes(
    tmp_path, characters_clock,
):
    cm = _legacy_characters_under_write_fence(tmp_path)
    path = Path(cm.get_config_path("characters.json"))
    with patch.object(cm, "save_characters", wraps=cm.save_characters) as save:
        cm.load_characters()
        assert save.call_count == 1
        rewritten = json.loads(path.read_text(encoding="utf-8"))
        rewritten["猫娘"]["Bee"] = {"_reserved": {"character_id": "character_" + "2" * 32}}
        path.write_text(json.dumps(rewritten, ensure_ascii=False), encoding="utf-8")

        assert set(cm.load_characters()["猫娘"]) == {"Legacy", "Bee"}
        assert save.call_count == 2


@pytest.mark.unit
def test_dirty_character_ids_survive_an_external_rewrite_without_ids(
    tmp_path, characters_clock,
):
    """A rewrite that still lacks the unpersisted ids reuses them instead of minting new ones."""
    from utils.cloudsave_runtime import ROOT_MODE_NORMAL, set_root_mode

    cm = _legacy_characters_under_write_fence(tmp_path)
    path = Path(cm.get_config_path("characters.json"))
    character_id = _legacy_id(cm.load_characters())
    assert cm._characters_dirty

    bee_id = "character_" + "2" * 32
    # A cloud restore or manual edit rewrites the file: Legacy still has no id
    # and Bee is a new card that brings its own.
    path.write_text(
        json.dumps(
            {
                "当前猫娘": "Legacy",
                "猫娘": {
                    "Legacy": {"昵称": "edited"},
                    "Bee": {"_reserved": {"character_id": bee_id}},
                },
                "主人": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reloaded = cm.load_characters()
    assert _legacy_id(reloaded) == character_id
    assert reloaded["猫娘"]["Legacy"]["昵称"] == "edited"
    assert reloaded["猫娘"]["Bee"]["_reserved"]["character_id"] == bee_id
    # The carried id is itself an unpersisted migration that must be retried.
    assert cm._characters_dirty

    # Once writable, the carried id is the one that persists.
    set_root_mode(cm, ROOT_MODE_NORMAL)
    characters_clock.advance()
    assert _legacy_id(cm.load_characters()) == character_id
    assert not cm._characters_dirty
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert _legacy_id(persisted) == character_id
    assert persisted["猫娘"]["Bee"]["_reserved"]["character_id"] == bee_id


@pytest.mark.unit
@pytest.mark.parametrize("legacy_has_disk_id", [True, False])
def test_disk_character_ids_win_over_unpersisted_cached_ids(
    tmp_path, characters_clock, legacy_has_disk_id,
):
    cm = _legacy_characters_under_write_fence(tmp_path)
    path = Path(cm.get_config_path("characters.json"))
    cached_id = _legacy_id(cm.load_characters())

    disk_id = "character_" + "3" * 32
    if legacy_has_disk_id:
        # The rewritten Legacy card carries its own id: the file wins.
        catgirls = {"Legacy": {"_reserved": {"character_id": disk_id}}, "Fresh": {}}
    else:
        # Another card now claims the cached id: it keeps it, and the cached id
        # is never duplicated onto Legacy.
        catgirls = {"Legacy": {}, "Other": {"_reserved": {"character_id": cached_id}}}
    path.write_text(
        json.dumps(
            {"当前猫娘": "Legacy", "猫娘": catgirls, "主人": {}}, ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reloaded = cm.load_characters()["猫娘"]
    ids = {name: card["_reserved"]["character_id"] for name, card in reloaded.items()}
    assert len(set(ids.values())) == len(ids)
    if legacy_has_disk_id:
        assert ids["Legacy"] == disk_id
        assert ids["Fresh"] != cached_id
    else:
        assert ids["Other"] == cached_id
        assert ids["Legacy"] != cached_id


@pytest.mark.unit
def test_explicit_character_save_clears_the_write_back_backoff(tmp_path, characters_clock):
    from utils.cloudsave_runtime import ROOT_MODE_NORMAL, set_root_mode

    cm = _legacy_characters_under_write_fence(tmp_path)
    characters = cm.load_characters()
    assert cm._characters_dirty and cm._characters_dirty_retry_at is not None
    set_root_mode(cm, ROOT_MODE_NORMAL)
    cm.save_characters(characters)

    assert not cm._characters_dirty
    assert cm._characters_dirty_retry_at is None
    assert cm._characters_dirty_retry_delay == 0.0
    assert _legacy_id(cm.load_characters()) == _legacy_id(characters)


def _seed_only_config_manager(tmp_path: Path):
    """Config manager whose runtime characters.json is missing but a seed exists."""

    cm = _make_config_manager(tmp_path)
    cm.project_config_dir = tmp_path / "project_seed_config"
    seed_path = cm.project_config_dir / "characters.json"
    seed_path.parent.mkdir(parents=True, exist_ok=True)
    seed_path.write_text(
        json.dumps({"当前猫娘": "Legacy", "猫娘": {"Legacy": {}}, "主人": {}}, ensure_ascii=False),
        encoding="utf-8",
    )
    runtime_path = Path(cm.get_runtime_config_path("characters.json"))
    if runtime_path.exists():
        runtime_path.unlink()
    with cm._characters_cache_lock:
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None
        cm._characters_dirty = False
    assert Path(cm.get_config_path("characters.json")) == seed_path
    return cm, seed_path, runtime_path


@pytest.mark.unit
def test_character_id_migration_from_seed_persists_only_to_runtime_config(tmp_path):
    cm, seed_path, runtime_path = _seed_only_config_manager(tmp_path)
    seed_bytes = seed_path.read_bytes()

    loaded = cm.load_characters()

    character_id = loaded["猫娘"]["Legacy"]["_reserved"]["character_id"]
    assert character_id
    assert seed_path.read_bytes() == seed_bytes
    persisted = json.loads(runtime_path.read_text(encoding="utf-8"))
    assert persisted["猫娘"]["Legacy"]["_reserved"]["character_id"] == character_id
    assert Path(cm.get_config_path("characters.json")) == runtime_path
    assert cm.load_characters() == loaded
    assert not cm._characters_dirty


@pytest.mark.unit
def test_character_id_migration_never_writes_seed_when_runtime_config_unwritable(tmp_path):
    from utils.config_manager import characters as characters_module

    cm, seed_path, runtime_path = _seed_only_config_manager(tmp_path)
    seed_bytes = seed_path.read_bytes()
    real_write = characters_module.atomic_write_json
    attempted: list[Path] = []

    def refuse_write(path, *args, **kwargs):
        attempted.append(Path(path))
        raise OSError("runtime config unavailable")

    with patch.object(characters_module, "atomic_write_json", side_effect=refuse_write):
        first = cm.load_characters()
        second = cm.load_characters()
        with pytest.raises(OSError):
            cm.load_characters(require_authoritative=True)

    character_id = first["猫娘"]["Legacy"]["_reserved"]["character_id"]
    assert second["猫娘"]["Legacy"]["_reserved"]["character_id"] == character_id
    assert attempted and set(attempted) == {runtime_path}
    assert seed_path.read_bytes() == seed_bytes
    assert not runtime_path.exists()
    assert cm._characters_dirty

    with patch.object(characters_module, "atomic_write_json", side_effect=real_write) as write:
        recovered = cm.load_characters(require_authoritative=True)
    assert {Path(call.args[0]) for call in write.call_args_list} == {runtime_path}
    assert recovered["猫娘"]["Legacy"]["_reserved"]["character_id"] == character_id
    assert seed_path.read_bytes() == seed_bytes
    persisted = json.loads(runtime_path.read_text(encoding="utf-8"))
    assert persisted["猫娘"]["Legacy"]["_reserved"]["character_id"] == character_id
    assert not cm._characters_dirty


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_thread_call_returns_retained_lock_transaction():
    """Cancellation must wait for the worker and preserve its cleanup token."""
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        characters_router_module = reload_module("main_routers.characters_router.crud")
        from utils.character_memory import (
            begin_character_recent_transaction,
            release_character_recent_transaction,
        )

        worker_entered = threading.Event()
        release_worker = threading.Event()

        def _acquire_then_block():
            transaction = begin_character_recent_transaction(cm, "Old", "New")
            worker_entered.set()
            assert release_worker.wait(3)
            return transaction

        operation = asyncio.create_task(
            characters_router_module._await_thread_call_to_completion(
                _acquire_then_block,
            )
        )
        assert await asyncio.to_thread(worker_entered.wait, 3)
        operation.cancel()
        await asyncio.sleep(0.05)
        assert not operation.done()

        release_worker.set()
        transaction, cancelled = await operation
        assert cancelled is True
        locks = list(transaction["held_locks"])
        assert locks and all(lock.locked() for lock in locks)
        release_character_recent_transaction(transaction)
        assert all(not lock.locked() for lock in locks)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_cancellation_during_release_runs_admission_rollback(tmp_path):
    """Cancellation in the release response window must restore old admission."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
        cm.save_characters(characters, bypass_write_fence=True)
        release_started = asyncio.Event()
        finish_release = asyncio.Event()
        rollback = AsyncMock(return_value="")

        async def _release(*_args, **_kwargs):
            release_started.set()
            await finish_release.wait()
            return True

        with patch.object(
            crud, "release_memory_server_character", side_effect=_release,
        ), patch.object(crud, "_rollback_character_operation", rollback):
            operation = asyncio.create_task(
                crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
            )
            await asyncio.wait_for(release_started.wait(), timeout=3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            finish_release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

        claims = rollback.await_args.kwargs["release_derived_task_claims"]
        assert set(claims) == {"Old"}
        assert len(claims["Old"]) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_cancellation_during_release_runs_admission_rollback(tmp_path):
    """Delete must also compensate a completed release before cancellation."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["DeleteMe"] = {"昵称": "DeleteMe"}
        cm.save_characters(characters, bypass_write_fence=True)
        release_started = asyncio.Event()
        finish_release = asyncio.Event()
        rollback = AsyncMock(return_value="")

        async def _release(*_args, **_kwargs):
            release_started.set()
            await finish_release.wait()
            return True

        with patch.object(
            crud, "release_memory_server_character", side_effect=_release,
        ), patch.object(crud, "_rollback_character_operation", rollback):
            operation = asyncio.create_task(crud.delete_catgirl("DeleteMe"))
            await asyncio.wait_for(release_started.wait(), timeout=3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            finish_release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

        claims = rollback.await_args.kwargs["release_derived_task_claims"]
        assert set(claims) == {"DeleteMe"}
        assert len(claims["DeleteMe"]) == 1


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation_kind", ["rename", "delete"])
async def test_release_false_compensation_preserves_cancellation(tmp_path, operation_kind):
    """Cancellation during release compensation must propagate after cleanup."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    name = "Old" if operation_kind == "rename" else "DeleteMe"
    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})[name] = {"昵称": name}
        cm.save_characters(characters, bypass_write_fence=True)
        compensation_started = asyncio.Event()
        finish_compensation = asyncio.Event()
        rollback = AsyncMock(return_value="")

        async def _compensate(*_args, **_kwargs):
            compensation_started.set()
            await finish_compensation.wait()
            return ""

        with patch.object(
            crud,
            "release_memory_server_character",
            AsyncMock(return_value=False),
        ), patch.object(
            crud,
            "_resume_released_character_admission",
            side_effect=_compensate,
        ), patch.object(crud, "_rollback_character_operation", rollback):
            if operation_kind == "rename":
                operation = asyncio.create_task(
                    crud.rename_catgirl(name, _DummyRequest({"new_name": "New"}))
                )
            else:
                operation = asyncio.create_task(crud.delete_catgirl(name))

            await asyncio.wait_for(compensation_started.wait(), timeout=3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            finish_compensation.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

        claims = rollback.await_args.kwargs["release_derived_task_claims"]
        assert set(claims) == {name}
        assert len(claims[name]) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_backup_setup_failure_happens_before_release(tmp_path):
    """Backup setup errors must occur before derived-task admission is held."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
        cm.save_characters(characters, bypass_write_fence=True)
        release_memory = AsyncMock(return_value=True)

        with patch.object(
            crud, "_create_character_operation_backup_dir", side_effect=OSError("disk full"),
        ), patch.object(
            crud, "release_memory_server_character", release_memory,
        ), pytest.raises(OSError, match="disk full"):
            await crud.rename_catgirl(
                "Old", _DummyRequest({"new_name": "New"}),
            )

        release_memory.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_theater_preflight_scans_off_the_event_loop(tmp_path):
    """The strict theater scan parses every file; it must not block the loop under the character lock."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
        cm.save_characters(characters, bypass_write_fence=True)
        loop_thread = threading.get_ident()
        scanned_on = []

        def _scan(*_args, **_kwargs):
            scanned_on.append(threading.get_ident())
            raise OSError("probe stops the rename here")

        release_memory = AsyncMock(return_value=True)
        with patch.object(crud, "list_numeric_v2_sessions", side_effect=_scan), patch.object(
            crud, "release_memory_server_character", release_memory,
        ):
            response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    assert response.status_code >= 400
    assert scanned_on and all(ident != loop_thread for ident in scanned_on)
    release_memory.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["first_write", "legacy", "existing"])
async def test_rename_rollback_restores_history_flushed_during_release(tmp_path, monkeypatch, layout):
    from main_routers.characters_router import crud
    from memory.recent import CompressedRecentHistoryManager, RecentHistoryPendingError
    from utils import recent_file
    from utils.llm_client import HumanMessage, messages_from_dict, messages_to_dict

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    characters = cm.load_characters()
    characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
    cm.save_characters(characters, bypass_write_fence=True)
    root = Path(cm.memory_dir)
    recent = root / "Old" / "recent.json"
    if layout == "legacy":
        recent = cm.project_memory_dir / "recent_Old.json"
        data = (*cm.get_character_data()[:-1], {"Old": str(recent)})
        monkeypatch.setattr(cm, "get_character_data", lambda **kwargs: data)
    if layout == "existing":
        recent_file.write_recent_payload(recent, messages_to_dict([HumanMessage("prior")]))

    monkeypatch.setattr("memory.recent.get_config_manager", lambda: cm)
    manager = CompressedRecentHistoryManager()
    with patch.object(recent_file, "write_recent_payload_unlocked", side_effect=OSError("disk busy")):
        with pytest.raises(RecentHistoryPendingError):
            await manager.update_history(
                [HumanMessage("Old说：tail")], "Old", defer_summary=True, boundary_id="settled",
            )
    assert len(recent_file.get_recent_pending(recent)) == 1
    if layout == "first_write":
        assert not recent.parent.exists()
    if layout == "legacy":
        assert not recent.exists()

    flushed = None

    async def release(name, *, flush_recent_pending, **kwargs):
        nonlocal flushed
        assert flush_recent_pending and name == "Old"
        await manager.flush_pending_for_rename(name, deadline=asyncio.get_running_loop().time() + 2)
        assert not recent_file.get_recent_pending(recent)
        flushed = recent.read_bytes()
        return True

    save = cm.save_characters

    def fail_rename(data, **kwargs):
        if "New" in data["猫娘"]:
            assert not recent.exists()
            assert (root / "New" / "recent.json").is_file()
            raise OSError("config publish failed")
        return save(data, **kwargs)

    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {})
    monkeypatch.setattr(crud, "get_initialize_character_data", lambda: AsyncMock())
    monkeypatch.setattr(crud, "release_memory_server_character", release)
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    monkeypatch.setattr(cm, "save_characters", fail_rename)
    with _isolated_sidecar_stores(root):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    assert response.status_code == 500
    assert "config publish failed" in json.loads(response.body)["error"]
    saved = cm.load_characters()["猫娘"]
    assert "Old" in saved and "New" not in saved
    assert not (root / "New").exists()
    assert not recent_file.get_recent_pending(recent)
    assert recent.is_file() and recent.read_bytes() == flushed
    restored = messages_from_dict(json.loads(flushed))
    expected = ["prior"] if layout == "existing" else []
    assert [message.content for message in restored] == [*expected, "Old说：tail"]
    assert restored[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "settled"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_cancellation_waits_for_config_worker_before_rollback(tmp_path):
    """A late config publish must not overwrite the cancellation rollback."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*args, **kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
        cm.save_characters(characters, bypass_write_fence=True)
        old_recent = Path(cm.memory_dir) / "Old" / "recent.json"
        old_recent.parent.mkdir(parents=True, exist_ok=True)
        old_recent.write_text("[]", encoding="utf-8")

        entered = threading.Event()
        release = threading.Event()
        original_save = cm.save_characters

        def _delayed_save(data, character_json_path=None, *, bypass_write_fence=False):
            if not bypass_write_fence and "New" in (data.get("猫娘") or {}):
                entered.set()
                assert release.wait(3)
            return original_save(
                data,
                character_json_path=character_json_path,
                bypass_write_fence=bypass_write_fence,
            )

        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
            patch.object(cm, "save_characters", side_effect=_delayed_save),
        ):
            operation = asyncio.create_task(
                crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
            )
            assert await asyncio.to_thread(entered.wait, 3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

        saved = cm.load_characters()
        assert "Old" in saved.get("猫娘", {})
        assert "New" not in saved.get("猫娘", {})
        assert old_recent.is_file()
        assert not (Path(cm.memory_dir) / "New").exists()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_cancellation_waits_for_config_worker_before_rollback(tmp_path):
    """A late delete publish must not overwrite the cancellation rollback."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*args, **kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["DeleteMe"] = {"昵称": "DeleteMe"}
        cm.save_characters(characters, bypass_write_fence=True)
        old_recent = Path(cm.memory_dir) / "DeleteMe" / "recent.json"
        old_recent.parent.mkdir(parents=True, exist_ok=True)
        old_recent.write_text("[]", encoding="utf-8")

        entered = threading.Event()
        release = threading.Event()
        original_save = cm.save_characters

        def _delayed_save(data, character_json_path=None, *, bypass_write_fence=False):
            if not bypass_write_fence and "DeleteMe" not in (data.get("猫娘") or {}):
                entered.set()
                assert release.wait(3)
            return original_save(
                data,
                character_json_path=character_json_path,
                bypass_write_fence=bypass_write_fence,
            )

        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
            patch.object(crud, "is_cloudsave_disabled", return_value=True),
            patch.object(cm, "save_characters", side_effect=_delayed_save),
        ):
            operation = asyncio.create_task(crud.delete_catgirl("DeleteMe"))
            assert await asyncio.to_thread(entered.wait, 3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

        assert "DeleteMe" in cm.load_characters().get("猫娘", {})
        assert old_recent.is_file()


class _DummyRequest:
    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


@pytest.mark.unit
@pytest.mark.asyncio
async def test_add_catgirl_activates_reused_recent_name_before_config_publish(
    tmp_path, monkeypatch,
):
    """A reused recent identity is active before config publication and rolls back on failure."""
    from utils import recent_file
    from utils.character_memory import list_character_recent_paths

    reused_name = "Reused"
    former_target = tmp_path / "Former" / "recent.json"

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        async def aload_characters(self):
            return {"猫娘": {}}

        async def asave_characters(self, _characters):
            for path in list_character_recent_paths(self, reused_name):
                key = recent_file._lock_key(path)
                with recent_file._LOCKS_GUARD:
                    assert recent_file._resolve_key_unlocked(key) == key
            raise RuntimeError("simulated config publish failure")

    config = _Config()
    reused_paths = list_character_recent_paths(config, reused_name)
    recent_file.redirect_recent_paths(reused_paths, former_target)
    characters_router_module = reload_module("main_routers.characters_router.crud")
    monkeypatch.setattr(characters_router_module, "get_config_manager", lambda: config)
    monkeypatch.setattr(
        characters_router_module, "_get_new_catgirl_default_voice_id", lambda: "voice",
    )

    with pytest.raises(RuntimeError, match="simulated config publish failure"):
        await characters_router_module.add_catgirl(_DummyRequest({"档案名": reused_name}))

    with recent_file._LOCKS_GUARD:
        target_key = recent_file._lock_key(former_target)
        assert all(
            recent_file._resolve_key_unlocked(recent_file._lock_key(path)) == target_key
            for path in reused_paths
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_publish_cancellation_waits_for_save_and_keeps_activation(
    tmp_path,
):
    """Cancellation cannot roll identity back after the config publish succeeds."""
    from utils import recent_file
    from utils.character_memory import (
        asave_characters_with_recent_activation,
        list_character_recent_paths,
    )

    entered = asyncio.Event()
    release = asyncio.Event()

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        async def asave_characters(self, _characters):
            entered.set()
            await release.wait()

    config = _Config()
    names = ("First", "Second")
    for name in names:
        recent_file.redirect_recent_paths(
            list_character_recent_paths(config, name),
            tmp_path / f"Former-{name}" / "recent.json",
        )

    operation = asyncio.create_task(asave_characters_with_recent_activation(
        config, {"猫娘": {}}, *names,
    ))
    await entered.wait()
    operation.cancel()
    await asyncio.sleep(0.05)
    assert not operation.done()

    release.set()
    assert await operation is True

    with recent_file._LOCKS_GUARD:
        for name in names:
            for path in list_character_recent_paths(config, name):
                key = recent_file._lock_key(path)
                assert recent_file._resolve_key_unlocked(key) == key
        assert all(not lock.locked() for lock in recent_file._LOCKS.values())


@pytest.mark.unit
@pytest.mark.asyncio
async def test_add_cancellation_finishes_post_publish_initialization(tmp_path):
    """A committed add must initialize runtime services before cancellation escapes."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    entered = threading.Event()
    release = threading.Event()
    initialized = asyncio.Event()
    original_save = cm.save_characters

    def _delayed_save(data, character_json_path=None, *, bypass_write_fence=False):
        if not bypass_write_fence and "Deferred" in (data.get("猫娘") or {}):
            entered.set()
            assert release.wait(3)
        return original_save(
            data,
            character_json_path=character_json_path,
            bypass_write_fence=bypass_write_fence,
        )

    async def _init_one(name, *, is_new=False):
        assert name == "Deferred"
        assert is_new is True
        initialized.set()

    async def _noop(*args, **kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_init_one,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        reload_memory = AsyncMock(return_value=True)
        with (
            patch.object(cm, "save_characters", side_effect=_delayed_save),
            patch.object(
                crud,
                "_mark_new_character_greeting_pending_safe",
                AsyncMock(return_value=(True, "")),
            ),
            patch.object(crud, "notify_memory_server_reload", reload_memory),
            patch.object(crud, "_get_new_catgirl_default_voice_id", return_value="voice"),
        ):
            operation = asyncio.create_task(
                crud.add_catgirl(_DummyRequest({"档案名": "Deferred"}))
            )
            assert await asyncio.to_thread(entered.wait, 3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

    assert initialized.is_set()
    reload_memory.assert_awaited_once()
    assert "Deferred" in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_save_character_card_activates_reused_name_before_publish(
    tmp_path, monkeypatch,
):
    """Character-card creation publishes only after its reused identity is active."""
    from utils import recent_file
    from utils.character_memory import list_character_recent_paths

    reused_name = "Card-Reused"

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        async def aload_characters(self):
            return {"猫娘": {}}

        async def asave_characters(self, _characters):
            for path in list_character_recent_paths(self, reused_name):
                key = recent_file._lock_key(path)
                with recent_file._LOCKS_GUARD:
                    assert recent_file._resolve_key_unlocked(key) == key

    config = _Config()
    recent_file.redirect_recent_paths(
        list_character_recent_paths(config, reused_name),
        tmp_path / "Former-Card" / "recent.json",
    )
    cards_module = reload_module("main_routers.characters_router.cards")
    monkeypatch.setattr(cards_module, "get_config_manager", lambda: config)
    monkeypatch.setattr(
        cards_module,
        "_mark_new_character_greeting_pending_safe",
        AsyncMock(return_value=(True, "")),
    )
    monkeypatch.setattr(
        cards_module,
        "_refresh_catgirl_context_after_profile_change",
        AsyncMock(return_value={"context_refreshed": True}),
    )
    reload_memory = AsyncMock(return_value=True)
    monkeypatch.setattr(
        cards_module,
        "notify_memory_server_reload",
        reload_memory,
    )

    result = await cards_module.save_character_card(_DummyRequest({
        "character_card_name": reused_name,
        "charaData": {"档案名": reused_name, "昵称": "Card"},
    }))

    assert result["success"] is True
    assert result["context_refreshed"] is True
    reload_memory.assert_awaited_once_with(
        reason=f"角色卡保存新角色: {reused_name}",
        resume_derived_task_names=(reused_name,),
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_memory_rename_delegates_to_canonical_character_lifecycle(monkeypatch):
    """The compatibility route must reuse the canonical rename transaction."""
    memory_router = reload_module("main_routers.memory_router")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"Old": {}}}

    monkeypatch.setattr(
        "utils.config_manager.get_config_manager", lambda: _Config(),
    )
    canonical_result = {"success": True, "memory_renamed": True}
    canonical_rename = AsyncMock(return_value=canonical_result)
    monkeypatch.setattr(
        "main_routers.characters_router.crud.rename_catgirl",
        canonical_rename,
    )
    request = _DummyRequest({"old_name": "Old", "new_name": "New"})

    result = await memory_router.update_catgirl_name(request)

    assert result is canonical_result
    canonical_rename.assert_awaited_once_with("Old", request)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_memory_rename_is_idempotent_after_canonical_rename(monkeypatch):
    """Legacy follow-up calls should succeed after the canonical rename committed."""
    memory_router = reload_module("main_routers.memory_router")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"New": {}}}

    monkeypatch.setattr(
        "utils.config_manager.get_config_manager", lambda: _Config(),
    )
    monkeypatch.setattr(
        memory_router,
        "character_memory_exists",
        lambda _config, name: name == "New",
    )
    canonical_rename = AsyncMock()
    monkeypatch.setattr(
        "main_routers.characters_router.crud.rename_catgirl",
        canonical_rename,
    )

    result = await memory_router.update_catgirl_name(
        _DummyRequest({"old_name": "Old", "new_name": "New"})
    )

    assert result == {
        "success": True,
        "changed": False,
        "exists_after": True,
        "already_renamed": True,
    }
    canonical_rename.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_memory_rename_rejects_published_name_with_old_storage(monkeypatch):
    """An idempotent response must not hide a partially migrated storage tree."""
    memory_router = reload_module("main_routers.memory_router")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"New": {}}}

    monkeypatch.setattr(
        "utils.config_manager.get_config_manager", lambda: _Config(),
    )
    monkeypatch.setattr(
        memory_router,
        "character_memory_exists",
        lambda _config, name: name == "Old",
    )
    canonical_rename = AsyncMock()
    monkeypatch.setattr(
        "main_routers.characters_router.crud.rename_catgirl",
        canonical_rename,
    )

    result = await memory_router.update_catgirl_name(
        _DummyRequest({"old_name": "Old", "new_name": "New"})
    )

    assert result.status_code == 409
    payload = json.loads(result.body.decode("utf-8"))
    assert payload["success"] is False
    canonical_rename.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_abort_releases_owned_claims_for_active_and_deleted_names():
    """Exact old tokens must be retired before a deleted name can be reused."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"StillHere": {}, "Unrelated": {}}}

    reload_memory = AsyncMock(return_value=True)
    with patch(
        "main_routers.characters_router.notify_memory_server_reload",
        reload_memory,
    ):
        resumed = await unsubscribe._resume_released_derived_tasks(
            _Config(), {"StillHere": "claim-a", "Deleted": "claim-b"}, 42,
        )

    assert resumed is True
    reload_memory.assert_awaited_once()
    assert reload_memory.await_args.kwargs["release_derived_task_claims"] == {
        "StillHere": ("claim-a",),
        "Deleted": ("claim-b",),
    }
    assert "仍存在=['StillHere']" in reload_memory.await_args.kwargs["reason"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_unsubscribe_revalidates_origin_after_config_lock_wait(
    monkeypatch,
    tmp_path,
):
    """A stale origin-index hit must not delete a same-name replacement."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    from main_routers import characters_router as characters_router_package

    item_id = 42
    character_name = "ReusedName"
    target_character = {
        "_reserved": {
            "character_origin": {"source": "steam_workshop", "source_id": str(item_id)},
        },
    }
    local_replacement = {
        "_reserved": {
            "character_origin": {"source": "local", "source_id": ""},
        },
    }

    class _Config:
        def __init__(self):
            self.characters = {"当前猫娘": "Other", "猫娘": {
                character_name: target_character,
            }}
            self.saved = []

        async def aload_characters(self):
            return self.characters

        async def asave_characters(self, characters):
            self.saved.append(characters)
            self.characters = characters

    config = _Config()
    config.app_docs_dir = tmp_path
    discovery_finished = threading.Event()
    mutation_lock = asyncio.Lock()
    monkeypatch.setattr(
        unsubscribe, "character_config_mutation_lock", mutation_lock,
    )

    def _discover(_config, discovered_item_id):
        assert discovered_item_id == item_id
        assert _config.characters["猫娘"][character_name] is target_character
        discovery_finished.set()
        return [character_name]

    unsubscribe_calls = []

    class _Workshop:
        def UnsubscribeItem(self, requested_item_id, *, callback, override_callback):
            assert override_callback is True
            unsubscribe_calls.append(requested_item_id)
            callback(SimpleNamespace(publishedFileId=requested_item_id, result=1))

        def GetItemState(self, _requested_item_id):
            return 0

    workshop = _Workshop()
    steamworks = SimpleNamespace(Workshop=workshop)
    release_character = AsyncMock(return_value=True)
    reload_memory = AsyncMock(return_value=True)

    class _NoopThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(unsubscribe, "get_config_manager", lambda: config)
    monkeypatch.setattr(unsubscribe, "get_steamworks", lambda: steamworks)
    monkeypatch.setattr(
        unsubscribe, "_collect_character_names_by_workshop_item_id", _discover,
    )
    monkeypatch.setattr(
        unsubscribe, "_resolve_workshop_item_install_path", lambda *_args: None,
    )
    monkeypatch.setattr(
        unsubscribe, "_scan_workshop_folder_character_names", lambda _path: [],
    )
    monkeypatch.setattr(
        unsubscribe,
        "threading",
        SimpleNamespace(Event=threading.Event, Lock=threading.Lock, Thread=_NoopThread),
    )
    monkeypatch.setattr(
        characters_router_package, "create_derived_task_claim_token",
        lambda: "unsubscribe-claim",
    )
    monkeypatch.setattr(
        characters_router_package, "release_memory_server_character", release_character,
    )
    monkeypatch.setattr(
        characters_router_package, "notify_memory_server_reload", reload_memory,
    )

    await mutation_lock.acquire()
    operation = asyncio.create_task(
        unsubscribe._unsubscribe_workshop_item(
            _DummyRequest({"item_id": str(item_id)}), asyncio.Event(),
        )
    )
    assert await asyncio.to_thread(discovery_finished.wait, 3)
    # Replace the discovered identity while unsubscribe waits for the config lock.
    config.characters = {
        "当前猫娘": "Other",
        "猫娘": {character_name: local_replacement},
    }
    mutation_lock.release()
    result = await operation

    assert result["success"] is True
    assert result["cleanup_summary"]["cleaned_characters"] == []
    assert result["cleanup_summary"]["skipped_unverified_characters"] == [character_name]
    assert config.characters["猫娘"] == {character_name: local_replacement}
    assert config.saved == []
    assert unsubscribe_calls == [item_id]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_abort_surfaces_derived_task_resume_failure():
    """A failed reload must not masquerade as a completed rollback."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"StillHere": {}}}

    with patch(
        "main_routers.characters_router.notify_memory_server_reload",
        AsyncMock(return_value=False),
    ), pytest.raises(RuntimeError, match="notify_memory_server_reload returned False"):
        await unsubscribe._resume_released_derived_tasks(
            _Config(), {"StillHere": "claim-a"}, 42,
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_resume_exception_is_not_swallowed():
    """Transport exceptions must remain visible on a non-cancelled request."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"StillHere": {}}}

    with patch(
        "main_routers.characters_router.notify_memory_server_reload",
        AsyncMock(side_effect=OSError("reload unavailable")),
    ), pytest.raises(OSError, match="reload unavailable"):
        await unsubscribe._resume_released_derived_tasks(
            _Config(), {"StillHere": "claim-a"}, 42,
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_resume_failure_retries_owned_claim_until_acknowledged(
    monkeypatch,
):
    """A transient reload failure must retain and retry the owned claim token."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")

    class _Config:
        async def aload_characters(self):
            return {"猫娘": {"StillHere": {}}}

    monkeypatch.setattr(
        unsubscribe,
        "_RESUME_RETRY_INITIAL_DELAY_SECONDS",
        0,
    )
    reload_memory = AsyncMock(side_effect=[False, True])
    with patch(
        "main_routers.characters_router.notify_memory_server_reload",
        reload_memory,
    ):
        with pytest.raises(
            RuntimeError,
            match="notify_memory_server_reload returned False",
        ):
            await unsubscribe._resume_released_derived_tasks(
                _Config(), {"StillHere": "claim-a"}, 42,
            )

        tasks = list(unsubscribe._released_derived_task_resume_tasks.values())
        await asyncio.gather(*tasks)

    assert reload_memory.await_count == 2
    for call in reload_memory.await_args_list:
        assert call.kwargs["release_derived_task_claims"] == {
            "StillHere": ("claim-a",),
        }
    assert unsubscribe._released_derived_task_resume_tasks == {}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_release_timeout_retains_claim_for_reconciliation():
    """An indeterminate HTTP timeout must keep the client-owned claim token."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    release_started = asyncio.Event()
    received_tokens = {}

    async def _release(name, **kwargs):
        received_tokens[name] = kwargs["derived_task_claim_token"]
        release_started.set()
        await asyncio.Event().wait()

    claims = {}
    results = await unsubscribe._release_workshop_character_handles(
        ["StillHere"],
        42,
        _release,
        lambda: "claim-timeout",
        claims,
        per_call_timeout=0.01,
        overall_timeout=0.1,
    )

    assert release_started.is_set()
    assert claims == {"StillHere": "claim-timeout"}
    assert received_tokens == claims
    assert results[0][0:2] == ("StillHere", False)


@pytest.mark.unit
def test_workshop_recent_delete_finalizes_inside_each_iteration():
    """Workshop must not retain one character lock while acquiring the next."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    tree = ast.parse(inspect.getsource(unsubscribe))
    delete_helpers = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_delete_memory_with_retry_sync"
    ]
    assert len(delete_helpers) == 1
    helper_calls = {
        node.func.id
        for node in ast.walk(delete_helpers[0])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "finalize_character_recent_delete" in helper_calls
    assert "recent_delete_transactions" not in inspect.getsource(unsubscribe)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_thread_transaction_finishes_before_cancellation_returns():
    """Cancellation cannot abandon or outlive a thread-owned recent transaction."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    started = threading.Event()
    finish = threading.Event()

    def _worker():
        started.set()
        assert finish.wait(timeout=2)
        return "done"

    operation = asyncio.create_task(
        unsubscribe._await_thread_call_to_completion(_worker)
    )
    while not started.is_set():
        await asyncio.sleep(0)
    operation.cancel()
    await asyncio.sleep(0)
    assert not operation.done()
    finish.set()

    result, cancelled = await operation
    assert result == "done"
    assert cancelled is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_thread_failure_cannot_replace_caller_cancellation():
    """A worker failure after cancellation remains diagnostic, not terminal."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    started = threading.Event()
    finish = threading.Event()

    def _worker():
        started.set()
        assert finish.wait(timeout=2)
        raise RuntimeError("worker failed after cancellation")

    operation = asyncio.create_task(
        unsubscribe._await_thread_call_to_completion(_worker)
    )
    while not started.is_set():
        await asyncio.sleep(0)
    operation.cancel()
    finish.set()

    with pytest.raises(asyncio.CancelledError) as exc_info:
        await operation
    assert isinstance(exc_info.value.__cause__, RuntimeError)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_resume_failure_cannot_replace_active_cancellation():
    """A failing finally recovery remains the cause of request cancellation."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    started = asyncio.Event()
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def _resume():
        entered.set()
        await finish.wait()
        raise RuntimeError("resume failed in finally")

    async def _operation():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await unsubscribe._finish_resume_preserving_cancellation(_resume())

    operation = asyncio.create_task(_operation())
    await started.wait()
    operation.cancel()
    await entered.wait()
    finish.set()

    with pytest.raises(asyncio.CancelledError) as exc_info:
        await operation
    assert isinstance(exc_info.value.__cause__, RuntimeError)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_memory_reload_failure_still_resumes_requested_admission():
    """Reload failure releases only the requested claim, preserving its peer."""
    from app.memory_server import review, runtime

    name = "ReloadFailureClaimOwner"
    await review.resume_character_derived_task_admission(name)
    await review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
        claim_token="rename-claim",
    )
    await review.cancel_character_derived_tasks(
        name,
        claim_token="workshop-claim",
    )
    with patch.object(
        runtime,
        "CompressedRecentHistoryManager",
        side_effect=RuntimeError("reload failed"),
    ):
        reloaded = await runtime.reload_memory_components(
            release_derived_task_claims={name: {"workshop-claim"}},
        )

    assert reloaded is False
    assert review._derived_task_admission_claims[name] == {
        "rename-claim": (True, 0),
    }
    assert name in review._retired_derived_task_names
    assert name in review._publication_held_derived_task_names
    await review.resume_character_derived_task_admission(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_request_cancellation_survives_late_resume_failure(monkeypatch):
    """A late transaction error must not replace caller cancellation."""
    unsubscribe = reload_module("main_routers.workshop_router.unsubscribe")
    inner_started = asyncio.Event()
    finish_inner = asyncio.Event()

    async def _failing_operation(_request, commit_started):
        commit_started.set()
        inner_started.set()
        await finish_inner.wait()
        raise RuntimeError("resume failed")

    monkeypatch.setattr(unsubscribe, "_unsubscribe_workshop_item", _failing_operation)
    operation = asyncio.create_task(unsubscribe.unsubscribe_workshop_item(object()))
    await asyncio.wait_for(inner_started.wait(), timeout=3)
    operation.cancel()
    await asyncio.sleep(0.05)
    assert not operation.done()

    finish_inner.set()
    with pytest.raises(asyncio.CancelledError):
        await operation


class _DummyGetRequest:
    def __init__(self, query_params=None, headers=None):
        self.query_params = query_params or {}
        self.headers = headers or {}


class _FakeTranslationService:
    async def translate_dict(self, data, target_lang, fields_to_translate=None):
        result = dict(data)
        for field in fields_to_translate or []:
            value = result.get(field)
            if isinstance(value, str) and value:
                result[field] = f"{target_lang}:{value}"
        return result


@pytest.mark.unit
def test_character_router_profile_name_validation_maps_dot_error_codes():
    router_module = reload_module("main_routers.characters_router.crud")

    assert "点号" in router_module._validate_profile_name(".")
    assert "点号" in router_module._validate_profile_name("foo.")
    assert "路径分隔符" in router_module._validate_profile_name("..")
    assert "点号" in router_module._validate_profile_name("N.E.K.O")
    assert "保留" in router_module._validate_profile_name("api")

    assert router_module._validate_existing_character_path_name(".") is not None
    assert router_module._validate_existing_character_path_name("foo.") is not None
    assert router_module._validate_existing_character_path_name("..") is not None
    assert router_module._validate_existing_character_path_name("N.E.K.O") is None
    assert router_module._validate_existing_character_path_name("api") is None


@pytest.mark.unit
def test_profile_rename_event_prompt_i18n_is_complete_and_first_person():
    from config.prompts.prompts_memory import (
        PROFILE_RENAME_EVENT_FIELD,
        PROFILE_RENAME_EVENT_TEXT,
        render_profile_rename_event_context,
    )

    expected_langs = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PROFILE_RENAME_EVENT_FIELD) == expected_langs
    assert set(PROFILE_RENAME_EVENT_TEXT) == expected_langs

    zh_label, zh_text = render_profile_rename_event_context("zh-CN", "旧角色", "新角色")
    assert zh_label == "我的改名记录"
    assert "我曾用名" in zh_text
    assert "旧角色" in zh_text
    assert "新角色" in zh_text
    assert "只代表改名前的历史称呼" not in zh_text

    en_label, en_text = render_profile_rename_event_context("en", "Old", "New")
    assert en_label == "My Profile Rename Record"
    assert "formerly known as" in en_text
    assert "Old" in en_text
    assert "New" in en_text
    assert "historical name before the rename" not in en_text


@pytest.mark.unit
def test_profile_rename_event_master_is_person_neutral():
    """The owner's rename is recorded in the neko persona's master section; the reader is the neko,
    while the user is the person renaming. First person would imply the neko renamed herself, so use
    neutral statements with neither "我" nor "你"."""  # noqa: DOCSTRING_CJK
    from config.prompts.prompts_memory import (
        PROFILE_RENAME_EVENT_FIELD_MASTER,
        PROFILE_RENAME_EVENT_TEXT_MASTER,
        render_profile_rename_event_context,
    )

    expected_langs = {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    assert set(PROFILE_RENAME_EVENT_FIELD_MASTER) == expected_langs
    assert set(PROFILE_RENAME_EVENT_TEXT_MASTER) == expected_langs

    zh_label, zh_text = render_profile_rename_event_context("zh-CN", "旧名", "新名", entity="master")
    assert zh_label == "改名记录"
    assert "旧名" in zh_text and "新名" in zh_text
    # Remove personal perspective: neither first-person "我" nor second-person "你".
    assert "我" not in zh_text
    assert "你" not in zh_text

    en_label, en_text = render_profile_rename_event_context("en", "Old", "New", entity="master")
    assert en_label == "Profile Rename Record"
    assert "Old" in en_text and "New" in en_text
    assert "My " not in en_text and "Your " not in en_text

    # Default (neko) remains first-person; the owner variant does not affect default behavior.
    _, neko_text = render_profile_rename_event_context("zh-CN", "旧名", "新名")
    assert "我曾用名" in neko_text


@pytest.mark.unit
def test_master_effective_payload_rename_context_is_person_neutral(monkeypatch):
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-CN")
    from utils.config_manager import _build_effective_character_payload

    payload = {
        "档案名": "新主人名",
        "_reserved": {
            "ai_context": {
                "rename_events": [
                    {"type": "profile_rename", "old_name": "旧主人名", "new_name": "新主人名"},
                ]
            }
        },
    }
    effective = _build_effective_character_payload(payload, entity="master")
    context = effective["__ai_context.profile_rename_events"]
    assert "旧主人名" in context and "新主人名" in context
    assert "我" not in context
    assert "你" not in context


def _rename_card_sync_fixture(td: str, language: str | None = "zh-CN"):
    """Character config with master rename events and a persisted prompt locale.

    ``language=None`` leaves ``prompt_locale.json`` unwritten, as for a
    character whose sessions never declared a language.
    """
    from memory.persona import PersonaManager

    cm = _make_config_manager(Path(td))
    bootstrap_local_cloudsave_environment(cm)
    characters = cm.load_characters()
    characters["主人"]["_reserved"] = {
        "ai_context": {
            "rename_events": [
                {"type": "profile_rename", "old_name": "博士", "new_name": "IKUN"},
                {"type": "profile_rename", "old_name": "IKUN", "new_name": "哀坤"},
                {"type": "profile_rename", "old_name": "哀坤", "new_name": "棍母"},
            ]
        }
    }
    her_name = characters.get("当前猫娘") or next(iter(characters["猫娘"]))
    cm.save_characters(characters)
    locale_dir = Path(cm.memory_dir) / her_name
    locale_dir.mkdir(parents=True, exist_ok=True)
    locale_path = locale_dir / "prompt_locale.json"
    if language is not None:
        locale_path.write_text(json.dumps({"language": language}), encoding="utf-8")

    pm = PersonaManager()
    pm._config_manager = cm
    persona = {"master": {"facts": []}, "neko": {"facts": []}}

    def rename_entry() -> dict:
        for fact in persona["master"]["facts"]:
            text = str(fact.get("text") or "")
            if text.startswith(("改名记录:", "Profile Rename Record:")):
                return fact
        return {}

    def rename_text() -> str:
        return str(rename_entry().get("text") or "")

    def add_master_rename(old_name: str, new_name: str) -> None:
        current = cm.load_characters()
        current["主人"]["_reserved"]["ai_context"]["rename_events"].append(
            {"type": "profile_rename", "old_name": old_name, "new_name": new_name},
        )
        cm.save_characters(current)

    return SimpleNamespace(
        cm=cm,
        pm=pm,
        persona=persona,
        her_name=her_name,
        locale_path=locale_path,
        rename_entry=rename_entry,
        rename_text=rename_text,
        add_master_rename=add_master_rename,
    )


@pytest.mark.unit
def test_persona_card_sync_pins_rename_fact_to_durable_locale():
    """Neither the process language nor language_context may rewrite a saved rename fact.

    Persona refine temporarily switches the global language to the session
    locale, while the embedding sweep and other ensure paths see the process
    language. Both persist the persona, so the same master rename fact used to
    flip between languages on every 30-minute pass.
    """
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td)
        pm, persona, her_name = fx.pm, fx.persona, fx.her_name
        locale_path, _rename_text = fx.locale_path, fx.rename_text

        with language_context("en"):
            assert pm._sync_character_card(her_name, persona) is True
            pinned = _rename_text()
        with language_context("zh-CN"):
            assert pm._sync_character_card(her_name, persona) is False
        with language_context("en"):
            assert pm._sync_character_card(her_name, persona) is False

        assert pinned.startswith("改名记录:")
        assert "博士、IKUN、哀坤" in pinned
        assert "棍母" in pinned
        assert "Profile Rename Record" not in pinned
        assert _rename_text() == pinned

        locale_path.write_text('{"language": "en"}', encoding="utf-8")
        with language_context("zh-CN"):
            assert pm._sync_character_card(her_name, persona) is True
            switched = _rename_text()
        with language_context("en"):
            assert pm._sync_character_card(her_name, persona) is False

        assert switched.startswith("Profile Rename Record:")
        assert "博士, IKUN, 哀坤" in switched
        assert "棍母" in switched
        assert _rename_text() == switched


@pytest.mark.unit
@pytest.mark.asyncio
async def test_async_persona_card_sync_pins_rename_fact_off_the_event_loop():
    """The async ensure path writes the same pinned sentence, reading files off the loop."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td)
        loop_thread = threading.get_ident()
        read_threads: list[int] = []
        original_locale = fx.cm._read_durable_prompt_locale
        original_load = fx.cm.load_characters

        def _recording_locale(*args, **kwargs):
            read_threads.append(threading.get_ident())
            return original_locale(*args, **kwargs)

        def _recording_load(*args, **kwargs):
            read_threads.append(threading.get_ident())
            return original_load(*args, **kwargs)

        fx.cm._read_durable_prompt_locale = _recording_locale
        fx.cm.load_characters = _recording_load

        with language_context("en"):
            assert await fx.pm._async_sync_character_card(fx.her_name, fx.persona) is True

        assert fx.rename_text().startswith("改名记录:")
        assert read_threads and all(t != loop_thread for t in read_threads)


@pytest.mark.unit
def test_persona_card_sync_reads_character_config_once():
    """A second read could fall back to default characters and sync them over the card."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td)
        loads = 0
        original_load = fx.cm.load_characters

        def _counting_load(*args, **kwargs):
            nonlocal loads
            loads += 1
            return original_load(*args, **kwargs)

        fx.cm.load_characters = _counting_load

        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True

        assert loads == 1
        assert fx.rename_text().startswith("改名记录:")


@pytest.mark.unit
def test_persona_card_sync_skips_when_durable_locale_read_fails_transiently():
    """A transient locale read error must skip the pass, not write the process language."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td)
        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        pinned = fx.rename_text()
        assert pinned.startswith("改名记录:")

        real_open = open

        def _flaky_open(path, *args, **kwargs):
            if str(path).endswith("prompt_locale.json"):
                raise PermissionError("sidecar locked by cloud sync")
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", _flaky_open), language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False

        assert fx.rename_text() == pinned


@pytest.mark.unit
def test_persona_card_sync_without_durable_locale_keeps_rename_fact_language():
    """Without prompt_locale.json the session and process languages must not take turns.

    Session-end sync runs in the session language, a background ensure a few
    seconds later in the process language; both persisted the rename fact, so
    it flipped between the two sentences on every session.
    """
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)
        assert not fx.locale_path.exists()

        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        first = fx.rename_text()
        assert first.startswith("改名记录:")
        assert fx.rename_entry().get("source_fingerprint")

        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False

        assert fx.rename_text() == first


@pytest.mark.unit
@pytest.mark.asyncio
async def test_async_persona_card_sync_without_durable_locale_keeps_rename_fact_language():
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)

        with language_context("zh-CN"):
            assert await fx.pm._async_sync_character_card(fx.her_name, fx.persona) is True
        first = fx.rename_text()
        assert first.startswith("改名记录:")

        with language_context("en"):
            assert await fx.pm._async_sync_character_card(fx.her_name, fx.persona) is False

        assert fx.rename_text() == first


@pytest.mark.unit
def test_persona_card_sync_without_durable_locale_survives_persona_reload():
    """The fingerprint must ride along in persona.json, or every reload rewrites the fact."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)
        with language_context("zh-CN"):
            fx.pm.ensure_persona(fx.her_name)
        persona_path = Path(fx.pm._persona_path(fx.her_name))
        saved = persona_path.read_text(encoding="utf-8")
        assert "改名记录:" in saved

        fx.pm._personas.clear()
        with language_context("en"):
            fx.pm.ensure_persona(fx.her_name)

        assert persona_path.read_text(encoding="utf-8") == saved


@pytest.mark.unit
def test_persona_card_sync_without_durable_locale_rewrites_when_renames_change():
    """A new rename event changes the fingerprint, so the fact is rendered again."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        old_fingerprint = fx.rename_entry()["source_fingerprint"]

        fx.add_master_rename("棍母", "阿坤")
        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        rewritten = fx.rename_text()
        assert rewritten.startswith("Profile Rename Record:")
        assert "棍母" in rewritten and "阿坤" in rewritten
        new_fingerprint = fx.rename_entry()["source_fingerprint"]
        assert new_fingerprint and new_fingerprint != old_fingerprint

        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False
        assert fx.rename_text() == rewritten


@pytest.mark.unit
def test_persona_card_sync_backfills_fingerprint_on_legacy_entry_once():
    """An entry saved before fingerprints existed is written once, then stays put."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)
        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        fx.rename_entry().pop("source_fingerprint")

        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        backfilled = fx.rename_text()
        assert fx.rename_entry().get("source_fingerprint")

        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is False
        assert fx.rename_text() == backfilled


@pytest.mark.unit
def test_persona_card_sync_with_durable_locale_still_follows_locale_change():
    """A persisted language keeps text comparison, so changing it re-renders the fact."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language="zh-CN")
        with language_context("en"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        assert fx.rename_text().startswith("改名记录:")
        fingerprint = fx.rename_entry()["source_fingerprint"]

        fx.locale_path.write_text('{"language": "en"}', encoding="utf-8")
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        assert fx.rename_text().startswith("Profile Rename Record:")
        assert fx.rename_entry()["source_fingerprint"] == fingerprint


@pytest.mark.unit
def test_persona_card_sync_user_ai_context_field_still_compares_by_text():
    """A user field that only shares the __ai_context. prefix is not a synthetic field."""
    from utils.language_utils import language_context

    with TemporaryDirectory() as td:
        fx = _rename_card_sync_fixture(td, language=None)
        characters = fx.cm.load_characters()
        characters["主人"]["__ai_context.profile_rename_events"] = "用户自己写的字段"
        fx.cm.save_characters(characters)
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True

        def _user_entry() -> dict:
            return next(
                fact for fact in fx.persona["master"]["facts"]
                if fact.get("text") in ("用户自己写的字段", "用户改过的字段")
            )

        assert "source_fingerprint" not in _user_entry()
        characters = fx.cm.load_characters()
        characters["主人"]["__ai_context.profile_rename_events"] = "用户改过的字段"
        fx.cm.save_characters(characters)
        with language_context("zh-CN"):
            assert fx.pm._sync_character_card(fx.her_name, fx.persona) is True
        assert _user_entry()["text"] == "用户改过的字段"
        assert fx.rename_text().startswith("改名记录:")


@pytest.mark.unit
def test_profile_rename_event_uses_collision_safe_synthetic_key(monkeypatch):
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-CN")
    from utils.config_manager import _build_effective_character_payload

    payload = {
        "档案名": "新角色",
        "我的改名记录": "用户自己写的字段",
        "_reserved": {
            "ai_context": {
                "rename_events": [
                    {
                        "type": "profile_rename",
                        "old_name": "旧角色",
                        "new_name": "临时角色",
                    },
                    {
                        "type": "profile_rename",
                        "old_name": "临时角色",
                        "new_name": "新角色",
                    }
                ]
            }
        },
    }
    effective = _build_effective_character_payload(payload)

    assert effective["我的改名记录"] == "用户自己写的字段"
    hidden_context = effective["__ai_context.profile_rename_events"]
    assert "我的改名记录" in hidden_context
    assert "我曾用名" in hidden_context
    assert "旧角色" in hidden_context
    assert "临时角色" in hidden_context
    assert "新角色" in hidden_context
    assert hidden_context.count("我的改名记录") == 1

    payload["__ai_context.profile_rename_events"] = "用户内部命名字段"
    effective_with_internal_collision = _build_effective_character_payload(payload)
    assert effective_with_internal_collision["__ai_context.profile_rename_events"] == "用户内部命名字段"
    collision_values = [
        value
        for key, value in effective_with_internal_collision.items()
        if key.startswith("__ai_context.profile_rename_events.")
    ]
    assert any("我曾用名" in str(value) for value in collision_values)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_management_and_recent_save_regression():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        # Simulate a crashed import run and verify bootstrap can recover on next start.
        root_state = cm.load_root_state()
        root_state["mode"] = ROOT_MODE_BOOTSTRAP_IMPORTING
        cm.save_root_state(root_state)
        bootstrap_local_cloudsave_environment(cm)
        assert cm.load_root_state()["mode"] == "normal"

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        force_disable_agent = AsyncMock(return_value=True)
        with patch("utils.config_manager._config_manager", cm), ExitStack() as stack:
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            # set_current_catgirl POSTs set_agent_enabled=False to the real tool
            # server on 127.0.0.1:48915; left unpatched, every run of this test
            # turns off the cat paw of the N.E.K.O instance running on this
            # machine. Patched on crud after the reload so the real function is
            # restored for later tests sharing the loaded module.
            stack.enter_context(
                patch.object(
                    characters_router_module,
                    "force_disable_agent_for_character_switch",
                    force_disable_agent,
                )
            )
            memory_router_module = reload_module("main_routers.memory_router")
            initial_name = next(iter(cm.load_characters().get("猫娘", {}).keys()))

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with _memory_http_clients(fake_client):
                add_result = await characters_router_module.add_catgirl(
                    _DummyRequest({"档案名": "测试角色"})
                )
            assert add_result["success"] is True
            assert "测试角色" in cm.load_characters().get("猫娘", {})

            switch_lock_states = []
            original_save_characters = cm.asave_characters

            async def _tracked_save_characters(payload):
                switch_lock_states.append(
                    characters_router_module.character_config_mutation_lock.locked()
                )
                return await original_save_characters(payload)

            with patch.object(cm, "asave_characters", _tracked_save_characters):
                switch_result = await characters_router_module.set_current_catgirl(
                    _DummyRequest({"catgirl_name": "测试角色"})
                )
            assert switch_result["success"] is True
            assert cm.load_characters()["当前猫娘"] == "测试角色"
            assert switch_lock_states == [True]

            from utils.recent_file import write_recent_payload

            recent_path = Path(cm.memory_dir) / "测试角色" / "recent.json"
            write_recent_payload(recent_path, [])
            recent_snapshot = await memory_router_module.get_recent_file(
                "recent_测试角色.json"
            )
            save_recent_result = await memory_router_module.save_recent_file(
                _DummyRequest(
                    {
                        "filename": "recent_测试角色.json",
                        "chat": [{"role": "user", "text": "你好"}],
                        "fingerprint": recent_snapshot["fingerprint"],
                        "identity_token": recent_snapshot["identity_token"],
                    }
                )
            )
            assert save_recent_result["success"] is True
            assert recent_path.is_file()

            from services.theater.numeric_v2_archive import NumericV2ArchiveStore
            from services.theater.numeric_v2_runtime import NumericV2Engine, NumericV2Runtime
            from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story

            numeric_runtime = NumericV2Runtime(
                NumericV2Engine.from_mapping(numeric_v2_story()),
                Path(cm.app_docs_dir) / "theater",
            )
            numeric_session = await numeric_runtime.start_session(
                session_id="character_delete_numeric_session",
                catgirl_binding={
                    "character_id": cm.load_characters()["猫娘"]["测试角色"]["_reserved"]["character_id"],
                    "catgirl_id": "catgirl:" + cm.load_characters()["猫娘"]["测试角色"]["_reserved"]["character_id"],
                    "catgirl_name": "测试角色",
                    "player_address": "哥哥",
                    "profile_revision": "characters:test",
                    "profile_hash": "sha256:test",
                },
                opening_performance={
                    "narration": "开场。",
                    "dialogue": [{"speaker_id": "active_catgirl", "text": "你好。"}],
                    "suggested_inputs": [],
                },
            )
            numeric_session_path = (
                Path(cm.app_docs_dir)
                / "theater"
                / "numeric_v2"
                / "sessions"
                / f"{numeric_session.session.session_id}.json"
            )
            assert numeric_session_path.is_file()
            numeric_archive_store = NumericV2ArchiveStore(
                Path(cm.app_docs_dir) / "theater"
            )
            numeric_archive_store.write_public_archive(
                title="角色删除档案",
                session=numeric_session.session,
                ending=None,
            )
            numeric_public_archive_path = (
                numeric_archive_store._public_archive_path(
                    numeric_session.session.session_id
                )
            )
            assert numeric_public_archive_path.is_file()

            switch_back_result = await characters_router_module.set_current_catgirl(
                _DummyRequest({"catgirl_name": initial_name})
            )
            assert switch_back_result["success"] is True
            assert cm.load_characters()["当前猫娘"] == initial_name
            assert [call.args[0] for call in force_disable_agent.await_args_list] == [
                "测试角色",
                initial_name,
            ]

            original_session = numeric_session_path.read_bytes()
            original_characters = cm.load_characters()
            original_recent = recent_path.read_bytes()
            delete_character_id = original_characters['猫娘']['测试角色']['_reserved']['character_id']
            for story_id in ('numeric_v2_contract', 'already_deleted_story'):
                numeric_archive_store.prepare_forget(story_id=story_id, character_id=delete_character_id,
                    legacy_catgirl_name='测试角色')
            numeric_archive_store.prepare_forget(story_id='already_deleted_story', character_id='other-character',
                legacy_catgirl_name='另一角色')
            # Storage maintenance already ran in this process, so the preflight's
            # one repair attempt is a no-op and the corrupt file still blocks.
            from services.theater import numeric_v2_maintenance

            numeric_v2_maintenance._MAINTAINED_ROOTS.add(
                str((Path(cm.app_docs_dir) / "theater").resolve())
            )
            for corrupt_bytes in (b"{broken-json", b"\xff"):
                numeric_session_path.write_bytes(corrupt_bytes)
                # Still abort entirely (fail-closed), but return structured JSON identifying the blocking theater file rather than a bare exception.
                blocked = await characters_router_module.delete_catgirl("测试角色")
                assert blocked.status_code == 500
                blocked_payload = json.loads(blocked.body)
                assert blocked_payload["success"] is False
                assert blocked_payload["theater_file"] == (
                    f"numeric_v2/sessions/{numeric_session.session.session_id}.json"
                )
                assert cm.load_characters() == original_characters
                assert numeric_session_path.read_bytes() == corrupt_bytes
                assert numeric_public_archive_path.is_file()
                assert recent_path.read_bytes() == original_recent
            numeric_session_path.write_bytes(original_session)

            with _memory_http_clients(fake_client):
                delete_result = await characters_router_module.delete_catgirl("测试角色")
            assert delete_result["success"] is True
            assert "测试角色" not in cm.load_characters().get("猫娘", {})
            assert not (Path(cm.memory_dir) / "测试角色").exists()
            assert not numeric_session_path.exists()
            assert not numeric_public_archive_path.exists()
            assert numeric_archive_store.pending_forget_story_ids(delete_character_id) == []
            assert numeric_archive_store.pending_forget_story_ids('other-character') == ['already_deleted_story']
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert any(entry.get("character_name") == "测试角色" for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_add_catgirl_rejects_unsafe_dot_profile_name():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            response = await characters_router_module.add_catgirl(_DummyRequest({"档案名": "."}))

            assert response.status_code == 400
            payload = json.loads(response.body.decode("utf-8"))
            assert payload["success"] is False
            assert "点号" in payload["error"]
            assert "." not in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_body_delete_rejects_non_object_json_payload():
    characters_router_module = reload_module("main_routers.characters_router.crud")

    response = await characters_router_module.delete_catgirl_by_body(_DummyRequest(["."]))

    assert response.status_code == 400
    payload = json.loads(response.body.decode("utf-8"))
    assert payload["success"] is False
    assert "JSON" in payload["error"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_body_delete_rescues_unsafe_dot_character_without_touching_memory_paths():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["正常角色"] = {"昵称": "正常角色"}
            characters.setdefault("猫娘", {})["."] = {"昵称": "坏角色", "_reserved": {"character_id": "unsafe-delete-id"}}
            characters["当前猫娘"] = "正常角色"
            cm.save_characters(characters, bypass_write_fence=True)

            sentinel = Path(cm.memory_dir) / "sentinel.txt"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_text("keep", encoding="utf-8")

            from services.theater.numeric_v2_archive import NumericV2ArchiveStore

            numeric_archive_store = NumericV2ArchiveStore(
                Path(cm.app_docs_dir) / "theater"
            )
            numeric_public_archive_path = numeric_archive_store._public_archive_path(
                "unsafe_name_archive"
            )
            numeric_archive_store._write(numeric_public_archive_path, {
                "schema": "neko.theater.numeric.v2.public-archive",
                "story_id": "unsafe_name_story",
                "session_id": "unsafe_name_archive",
                "character_id": "",
                "catgirl_name": ".",
            })
            assert numeric_public_archive_path.is_file()

            numeric_archive_store.prepare_forget(story_id='unsafe_name_story', character_id='unsafe-delete-id',
                legacy_catgirl_name='.')
            characters_router_module = reload_module("main_routers.characters_router.crud")
            mock_notify_reload = AsyncMock(return_value=True)
            with (
                patch.object(characters_router_module, "notify_memory_server_reload", mock_notify_reload),
                patch.object(characters_router_module, "delete_character_memory_storage") as mock_delete_memory,
            ):
                result = await characters_router_module.delete_catgirl_by_body(_DummyRequest({"name": "."}))

            assert result["success"] is True
            assert result["unsafe_name_rescue"] is True
            assert result["memory_deleted"] is False
            mock_notify_reload.assert_awaited_once()
            assert "." not in cm.load_characters().get("猫娘", {})
            assert sentinel.read_text(encoding="utf-8") == "keep"
            assert not numeric_public_archive_path.exists()
            assert numeric_archive_store.pending_forget_story_ids('unsafe-delete-id') == []
            mock_delete_memory.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe_name", [".", "a/b"])
async def test_unsafe_name_rescue_retires_the_sidecar_stores(unsafe_name):
    """A rescued deletion must end the identity, not just its configuration.

    Every other end-of-identity path retires the sidecar stores; this branch
    returned without doing so, and a snapshot staged while the removal was in
    flight then flushed afterwards -- writing ``anti_repeat_effects.json``
    straight into the memory ROOT for ".", and creating a phantom "a/b/" tree
    for a name carrying historical separators. ``facts_sync`` enumerates any
    directory under ``memory/`` as a character, so the artifact outlives the
    deletion.

    The assertion is on the DISK, deliberately, not on the retirement flag: for
    "." the flag can be set while the file still lands, because ``memory/.`` is
    the root and therefore already exists, so ``_write_file_path`` still returns
    a real path. What actually suppresses the write is the sequence fence, and
    only a disk assertion sees that.
    """
    from memory import anti_repeat_effects

    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["正常角色"] = {"昵称": "正常角色"}
            characters.setdefault("猫娘", {})[unsafe_name] = {"昵称": "坏角色"}
            characters["当前猫娘"] = "正常角色"
            cm.save_characters(characters, bypass_write_fence=True)

            memory_root = Path(cm.memory_dir)
            memory_root.mkdir(parents=True, exist_ok=True)
            before = {path.name for path in memory_root.iterdir()}

            store = anti_repeat_effects.AntiRepeatEffectStore()
            store._config_manager = cm
            with patch.object(anti_repeat_effects, "_GLOBAL_STORE", store):
                # Staged while the removal is in flight, flushed after it lands.
                staged = store.stage_decision(
                    unsafe_name,
                    anti_repeat_effects.AntiRepeatDecision(
                        source="proactive",
                        reasons=("bm25",),
                        action="block",
                        outcome="blocked_initial",
                    ),
                )

                crud = reload_module("main_routers.characters_router.crud")
                with (
                    patch.object(
                        crud, "notify_memory_server_reload", AsyncMock(return_value=True)
                    ),
                    patch.object(crud, "delete_character_memory_storage"),
                ):
                    result = await crud.delete_catgirl_by_body(
                        _DummyRequest({"name": unsafe_name})
                    )

                assert result["success"] is True
                assert result["unsafe_name_rescue"] is True

                store._flush_snapshot(*staged)
                # A SECOND write after the deletion pins the fence rather than
                # the flag: a name whose directory happens to exist would
                # otherwise keep writing.
                store._flush_snapshot(
                    *store.stage_decision(
                        unsafe_name,
                        anti_repeat_effects.AntiRepeatDecision(
                            source="proactive",
                            reasons=("bm25",),
                            action="block",
                            outcome="blocked_initial",
                        ),
                    )
                )

            after = {path.name for path in memory_root.iterdir()}
            assert after == before, (
                f"the rescued deletion left {sorted(after - before)} under memory/"
            )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_read_endpoints_disable_caching():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            characters_response = await characters_router_module.get_characters(
                _DummyGetRequest(headers={"Accept-Language": "zh-CN"})
            )
            current_response = await characters_router_module.get_current_catgirl()

            assert characters_response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
            assert characters_response.headers["Pragma"] == "no-cache"
            assert current_response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
            assert current_response.headers["Pragma"] == "no-cache"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_characters_preserves_profile_names_when_translating_display_fields():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        characters = cm.load_characters()
        characters["主人"] = {"档案名": "主人原名", "昵称": "主人昵称"}
        characters["猫娘"] = {
            "猫娘原名": {
                "档案名": "猫娘原名",
                "昵称": "猫娘昵称",
                "性别": "女",
            }
        }
        characters["当前猫娘"] = "猫娘原名"
        cm.save_characters(characters)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm), patch(
            "utils.language_utils.get_translation_service",
            return_value=_FakeTranslationService(),
        ):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            response = await characters_router_module.get_characters(
                _DummyGetRequest(headers={"Accept-Language": "en-US"})
            )
            payload = json.loads(response.body.decode("utf-8"))

            assert payload["主人"]["档案名"] == "主人原名"
            assert payload["主人"]["昵称"] == "en:主人昵称"
            assert "猫娘原名" in payload["猫娘"]
            assert payload["猫娘"]["猫娘原名"]["档案名"] == "猫娘原名"
            assert payload["猫娘"]["猫娘原名"]["昵称"] == "en:猫娘昵称"
            assert payload["猫娘"]["猫娘原名"]["性别"] == "en:女"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("name", ("SafeName", "."))
async def test_delete_catgirl_keeps_receipts_when_snapshot_read_fails(tmp_path, name):
    from main_routers.characters_router import crud

    receipt_root = tmp_path / "numeric_v2" / "end_receipts"
    receipt_root.mkdir(parents=True)
    receipt_path = receipt_root / ("theater_end_" + "0" * 40 + ".json")
    receipt_path.write_text("{invalid", encoding="utf-8")
    characters = {"猫娘": {name: {"昵称": name}}, "当前猫娘": ""}
    config_manager = SimpleNamespace(app_docs_dir=tmp_path, aload_characters=AsyncMock(return_value=characters))

    with patch.object(crud, "get_config_manager", return_value=config_manager), \
         patch.object(crud, "assert_cloudsave_writable"), \
         patch.object(crud, "theater_root", return_value=tmp_path), \
         patch.object(crud, "list_numeric_v2_sessions", return_value=[]), \
         patch.object(crud, "list_numeric_v2_public_archives", return_value=[]), \
         patch.object(crud, "_create_character_operation_backup_dir") as backup:
        response = await crud.delete_catgirl(name)

    assert response.status_code == 500
    payload = json.loads(response.body)
    assert payload["success"] is False
    assert payload["theater_file"] == f"numeric_v2/end_receipts/{receipt_path.name}"
    backup.assert_not_called()
    assert receipt_path.read_text(encoding="utf-8") == "{invalid"
    assert name in characters["猫娘"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("failed_preflight", ("sessions", "archives", "receipts"))
async def test_rename_catgirl_returns_json_when_numeric_preflight_fails(tmp_path, failed_preflight):
    from main_routers.characters_router import crud

    characters = {"猫娘": {"OldName": {"昵称": "OldName"}}, "当前猫娘": ""}
    config_manager = SimpleNamespace(aload_characters=AsyncMock(return_value=characters))
    request = SimpleNamespace(json=AsyncMock(return_value={"new_name": "NewName"}))
    with patch.object(crud, "get_config_manager", return_value=config_manager), \
         patch.object(crud, "get_session_manager", return_value={}), \
         patch.object(crud, "assert_cloudsave_writable"), \
         patch.object(crud, "theater_root", return_value=tmp_path), \
         patch.object(crud, "list_numeric_v2_sessions", return_value=[]) as sessions, \
         patch.object(crud, "list_numeric_v2_public_archives", return_value=[]) as archives, \
         patch.object(crud.NumericV2ArchiveStore, "receipt_paths_for_scope", return_value=[]) as receipts:
        failing_call, failure = {
            "sessions": (sessions, crud.NumericV2StoreError("session read failed")),
            "archives": (archives, OSError("archive read failed")),
            "receipts": (receipts, crud.NumericV2ArchiveError("receipt read failed")),
        }[failed_preflight]
        failing_call.side_effect = failure
        response = await crud.rename_catgirl("OldName", request)

    assert response.status_code == 500
    assert json.loads(response.body)["success"] is False
    assert characters["猫娘"] == {"OldName": {"昵称": "OldName"}}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "file_name"),
    (
        ("sessions", "other_character_session.json"),
        ("public_archives", "0" * 64 + ".json"),
        ("end_receipts", "theater_end_" + "1" * 40 + ".json"),
    ),
)
async def test_character_rename_and_delete_name_unreadable_theater_file(tmp_path, kind, file_name):
    """An unreadable theater file of unknown owner fails closed with an actionable JSON error."""
    from main_routers.characters_router import crud

    # A corrupt file's ownership can only be determined from its body, so abort even if this character never used theater;
    # both deletion and renaming must return structured errors naming the specific file under the theater root.
    bad_file = tmp_path / "numeric_v2" / kind / file_name
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("{broken", encoding="utf-8")
    characters = {
        "猫娘": {"A": {"昵称": "A", "_reserved": {"character_id": "character-a"}}},
        "当前猫娘": "",
    }
    original_characters = copy.deepcopy(characters)
    config_manager = SimpleNamespace(app_docs_dir=tmp_path, aload_characters=AsyncMock(return_value=characters))
    expected_file = f"numeric_v2/{kind}/{file_name}"

    with patch.object(crud, "get_config_manager", return_value=config_manager), \
         patch.object(crud, "get_session_manager", return_value={}), \
         patch.object(crud, "assert_cloudsave_writable"), \
         patch.object(crud, "theater_root", return_value=tmp_path), \
         patch.object(crud, "_create_character_operation_backup_dir") as backup:
        delete_response = await crud.delete_catgirl("A")
        rename_response = await crud.rename_catgirl(
            "A",
            SimpleNamespace(json=AsyncMock(return_value={"new_name": "B"})),
        )

    for response in (delete_response, rename_response):
        assert response.status_code == 500
        payload = json.loads(response.body)
        assert payload["success"] is False
        assert payload["theater_file"] == expected_file
        assert expected_file in payload["error"]
    backup.assert_not_called()
    assert characters == original_characters
    assert bad_file.read_text(encoding="utf-8") == "{broken"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_catgirl_moves_runtime_and_legacy_memory_storage(monkeypatch):
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-CN")
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            memory_router_module = reload_module("main_routers.memory_router")

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success", "recent_pending_flushed": True}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with _memory_http_clients(fake_client):
                add_result = await characters_router_module.add_catgirl(
                    _DummyRequest({"档案名": "旧角色"})
                )
            assert add_result["success"] is True

            characters = cm.load_characters()
            characters["当前猫娘"] = "旧角色"
            cm.save_characters(characters)

            old_memory_dir = Path(cm.memory_dir) / "旧角色"
            old_memory_dir.mkdir(parents=True, exist_ok=True)
            (Path(cm.project_memory_dir)).mkdir(parents=True, exist_ok=True)

            (old_memory_dir / "persona.json").write_text('{"traits":["温柔"]}', encoding="utf-8")
            (old_memory_dir / "recent.json").write_text(
                json.dumps(
                    [
                        {
                            "speaker": "旧角色",
                            "data": {"content": "旧角色说：你好"},
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (Path(cm.project_memory_dir) / "facts_旧角色.json").write_text(
                '[{"id":"fact-1","text":"旧记忆"}]',
                encoding="utf-8",
            )
            # Construct pre-upgrade theater archives and end receipts without character_id, verifying they join the same rename transaction.
            from services.theater.numeric_v2_archive import NumericV2ArchiveStore
            from services.theater.paths import theater_root

            numeric_archive_store = NumericV2ArchiveStore(theater_root(cm))
            legacy_receipt_id = "theater_end_" + "b" * 40
            numeric_archive_store._write(
                numeric_archive_store._public_archive_path("legacy_rename_session"),
                {
                    "schema": "neko.theater.numeric.v2.public-archive",
                    "story_id": "legacy_rename_story",
                    "session_id": "legacy_rename_session",
                    "character_id": "",
                    "catgirl_name": "旧角色",
                },
            )
            numeric_archive_store._write(
                numeric_archive_store._receipt_path(legacy_receipt_id),
                {
                    "schema": "neko.theater.numeric.v2.end-receipt",
                    "receipt_id": legacy_receipt_id,
                    "story_id": "legacy_rename_story",
                    "session_id": "legacy_rename_session",
                    "character_id": "",
                    "catgirl_name": "旧角色",
                },
            )

            before = json.loads((await characters_router_module.get_current_catgirl()).body)
            websocket = AsyncMock()
            sessions = {"旧角色": SimpleNamespace(is_active=False, session=None, websocket=websocket)}
            finalize = characters_router_module.finalize_character_recent_rename
            publication_order = []

            def record_finalize(result):
                finalize(result)
                publication_order.append("finalized")

            async def record_replay(name):
                assert (Path(cm.memory_dir) / name / "recent.json").is_file()
                publication_order.append(name)

            outbox_replay = AsyncMock(side_effect=record_replay)
            with (
                _memory_http_clients(fake_client),
                patch.object(characters_router_module, "get_session_manager", return_value=sessions),
                patch.object(characters_router_module, "finalize_character_recent_rename", record_finalize),
                patch.object(characters_router_module, "notify_memory_server_outbox_replay", outbox_replay),
            ):
                rename_result = await characters_router_module.rename_catgirl(
                    "旧角色",
                    _DummyRequest({"new_name": "新角色"}),
                )
            websocket.send_text.assert_awaited_once()
            frame = json.loads(websocket.send_text.await_args.args[0])
            after = json.loads((await characters_router_module.get_current_catgirl()).body)
            assert before["switch_revision"] < frame["switch_revision"] == after["switch_revision"]
            assert frame["new_catgirl"] == after["current_catgirl"] == "新角色"

            assert rename_result["success"] is True
            assert rename_result["memory_renamed"] is True
            outbox_replay.assert_awaited_once_with("新角色")
            assert publication_order == ["finalized", "新角色"]
            saved_characters = cm.load_characters()
            assert "新角色" in saved_characters.get("猫娘", {})
            assert "旧角色" not in saved_characters.get("猫娘", {})
            saved_profile = saved_characters["猫娘"]["新角色"]
            assert "我的改名记录" not in saved_profile
            rename_events = saved_profile["_reserved"]["ai_context"]["rename_events"]
            assert rename_events[-1]["old_name"] == "旧角色"
            assert rename_events[-1]["new_name"] == "新角色"
            assert "text" not in rename_events[-1]

            _, _, _, effective_character_data, _, _, _, _, _ = cm.get_character_data()
            hidden_context = effective_character_data["新角色"]["__ai_context.profile_rename_events"]
            assert "我的改名记录" in hidden_context
            assert "我曾用名" in hidden_context
            assert "旧角色" in hidden_context
            assert "新角色" in hidden_context
            from memory.persona import PersonaManager
            persona_md = PersonaManager().render_persona_markdown("新角色")
            # Internal bare keys of synthesized fields must not leak into model-facing persona text; keep only localized labels.
            assert "__ai_context.profile_rename_events" not in persona_md
            assert "我的改名记录" in persona_md
            assert "我曾用名" in persona_md
            assert "旧角色" in persona_md
            assert "新角色" in persona_md
            assert not (Path(cm.memory_dir) / "旧角色").exists()
            assert (Path(cm.memory_dir) / "新角色" / "persona.json").is_file()
            assert (Path(cm.memory_dir) / "新角色" / "facts.json").is_file()
            renamed_character_id = saved_profile["_reserved"]["character_id"]
            renamed_archive = numeric_archive_store._read(
                numeric_archive_store._public_archive_path("legacy_rename_session")
            )
            renamed_receipt = numeric_archive_store._read(
                numeric_archive_store._receipt_path(legacy_receipt_id)
            )
            assert renamed_archive["character_id"] == renamed_character_id
            assert renamed_archive["catgirl_name"] == "新角色"
            assert renamed_receipt["character_id"] == renamed_character_id
            assert renamed_receipt["catgirl_name"] == "新角色"

            recent_payload = json.loads(
                (Path(cm.memory_dir) / "新角色" / "recent.json").read_text(encoding="utf-8")
            )
            assert recent_payload[0]["speaker"] == "新角色"
            assert recent_payload[0]["data"]["content"].startswith("新角色说：")

            memory_rename_result = await memory_router_module.update_catgirl_name(
                _DummyRequest({"old_name": "旧角色", "new_name": "新角色"})
            )
            assert memory_rename_result["success"] is True
            assert (Path(cm.memory_dir) / "新角色" / "recent.json").is_file()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_master_adds_hidden_ai_context_and_master_save_preserves_it(monkeypatch):
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-CN")
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            old_master_name = cm.load_characters()["主人"]["档案名"]
            current_catgirl = cm.load_characters()["当前猫娘"]

            rename_result = await characters_router_module.rename_master(
                old_master_name,
                _DummyRequest({"new_name": "新主人"}),
            )

            assert rename_result["success"] is True
            saved_master = cm.load_characters()["主人"]
            assert "我的改名记录" not in saved_master
            rename_events = saved_master["_reserved"]["ai_context"]["rename_events"]
            assert rename_events[-1]["old_name"] == old_master_name
            assert rename_events[-1]["new_name"] == "新主人"
            assert "text" not in rename_events[-1]

            _, _, master_basic_config, _, _, _, _, _, _ = cm.get_character_data()
            hidden_context = master_basic_config["__ai_context.profile_rename_events"]
            # Record the owner's rename in the neko persona's master section, using neutral statements:
            # no first-person "我" (which would imply the neko renamed herself), nor second-person "你".
            assert "改名记录" in hidden_context
            assert "我" not in hidden_context
            assert "你" not in hidden_context
            assert old_master_name in hidden_context
            assert "新主人" in hidden_context

            from memory.persona import PersonaManager
            persona_md = PersonaManager().render_persona_markdown(current_catgirl)
            # Likewise: bare keys must not leak, and the owner section has no personal perspective.
            assert "__ai_context.profile_rename_events" not in persona_md
            assert "改名记录" in persona_md
            assert old_master_name in persona_md
            assert "新主人" in persona_md

            update_result = await characters_router_module.update_master(
                _DummyRequest({"档案名": "新主人", "昵称": "柚希"})
            )
            assert update_result["success"] is True
            saved_after_update = cm.load_characters()["主人"]
            assert saved_after_update["档案名"] == "新主人"
            assert saved_after_update["_reserved"]["ai_context"]["rename_events"][-1]["new_name"] == "新主人"
            initial_count = len(saved_after_update["_reserved"]["ai_context"]["rename_events"])

            bypass_result = await characters_router_module.update_master(
                _DummyRequest({"档案名": "绕过改名", "昵称": "柚希"})
            )
            assert bypass_result["success"] is True
            saved_after_bypass = cm.load_characters()["主人"]
            assert saved_after_bypass["档案名"] == "新主人"
            assert saved_after_bypass["_reserved"]["ai_context"]["rename_events"][-1]["new_name"] == "新主人"
            assert len(saved_after_bypass["_reserved"]["ai_context"]["rename_events"]) == initial_count

            same_name_result = await characters_router_module.rename_master(
                "新主人",
                _DummyRequest({"new_name": "新主人"}),
            )
            assert same_name_result["success"] is True
            saved_after_same_name = cm.load_characters()["主人"]
            assert len(saved_after_same_name["_reserved"]["ai_context"]["rename_events"]) == initial_count

            legacy_conflict_characters = cm.load_characters()
            legacy_conflict_characters.setdefault("猫娘", {})["新主人"] = {"档案名": "新主人"}
            cm.save_characters(legacy_conflict_characters)
            legacy_conflict_update = await characters_router_module.update_master(
                _DummyRequest({"昵称": "柚希2"})
            )
            assert legacy_conflict_update["success"] is True
            assert cm.load_characters()["主人"]["档案名"] == "新主人"
            empty_update = await characters_router_module.update_master(_DummyRequest({}))
            assert empty_update["success"] is True
            saved_after_empty_update = cm.load_characters()["主人"]
            assert saved_after_empty_update["档案名"] == "新主人"
            assert "昵称" not in saved_after_empty_update
            assert len(saved_after_empty_update["_reserved"]["ai_context"]["rename_events"]) == initial_count

            rename_conflict_characters = cm.load_characters()
            rename_conflict_characters.setdefault("猫娘", {})["主人同名猫娘"] = {"档案名": "主人同名猫娘"}
            cm.save_characters(rename_conflict_characters)
            cross_namespace_rename = await characters_router_module.rename_master(
                "新主人",
                _DummyRequest({"new_name": "主人同名猫娘"}),
            )
            assert cross_namespace_rename["success"] is True
            saved_after_cross_namespace_rename = cm.load_characters()["主人"]
            assert saved_after_cross_namespace_rename["档案名"] == "主人同名猫娘"
            assert saved_after_cross_namespace_rename["_reserved"]["ai_context"]["rename_events"][-1]["new_name"] == "主人同名猫娘"

            conflict_characters = cm.load_characters()
            conflict_characters["主人"] = {}
            conflict_characters.setdefault("猫娘", {})["占用名"] = {"档案名": "占用名"}
            cm.save_characters(conflict_characters)
            conflict_result = await characters_router_module.update_master(
                _DummyRequest({"档案名": "占用名", "昵称": "柚希"})
            )
            assert conflict_result["success"] is True
            assert cm.load_characters()["主人"]["档案名"] == "占用名"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_master_body_rename_fallback_repairs_legacy_path_name(monkeypatch):
    monkeypatch.setattr("utils.language_utils.get_global_language_full", lambda: "zh-CN")
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            legacy_characters = cm.load_characters()
            legacy_characters["主人"]["档案名"] = "旧/主人"
            legacy_characters["主人"]["昵称"] = "旧昵称"
            cm.save_characters(legacy_characters)

            repair_result = await characters_router_module.update_master(
                _DummyRequest({"档案名": "修复主人", "昵称": "柚希"})
            )
            assert repair_result["success"] is True
            saved_after_repair = cm.load_characters()["主人"]
            assert saved_after_repair["档案名"] == "修复主人"
            assert saved_after_repair["昵称"] == "柚希"
            rename_events = saved_after_repair["_reserved"]["ai_context"]["rename_events"]
            assert rename_events[-1]["old_name"] == "旧/主人"
            assert rename_events[-1]["new_name"] == "修复主人"
            initial_count = len(rename_events)

            bypass_result = await characters_router_module.update_master(
                _DummyRequest({"档案名": "再次绕过", "昵称": "柚希2"})
            )
            assert bypass_result["success"] is True
            saved_after_bypass = cm.load_characters()["主人"]
            assert saved_after_bypass["档案名"] == "修复主人"
            assert saved_after_bypass["昵称"] == "柚希2"
            assert len(saved_after_bypass["_reserved"]["ai_context"]["rename_events"]) == initial_count


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_catgirl_rolls_back_memory_and_suppresses_switch_notice_on_persist_failure():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        websocket = AsyncMock()

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state=_make_role_state_for_test({
                    "旧角色": SimpleNamespace(is_active=False, websocket=websocket, session=None),
                }),
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success", "recent_pending_flushed": True}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with _memory_http_clients(fake_client):
                add_result = await characters_router_module.add_catgirl(
                    _DummyRequest({"档案名": "旧角色"})
                )
            assert add_result["success"] is True

            characters = cm.load_characters()
            characters["当前猫娘"] = "旧角色"
            cm.save_characters(characters, bypass_write_fence=True)

            old_memory_dir = Path(cm.memory_dir) / "旧角色"
            old_memory_dir.mkdir(parents=True, exist_ok=True)
            (old_memory_dir / "recent.json").write_text(
                json.dumps(
                    [
                        {
                            "speaker": "旧角色",
                            "data": {"content": "旧角色说：你好"},
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            original_save_characters = cm.save_characters

            def _fail_primary_save(data, character_json_path=None, *, bypass_write_fence=False):
                if not bypass_write_fence and "新角色" in (data.get("猫娘") or {}):
                    raise OSError("disk full")
                return original_save_characters(
                    data,
                    character_json_path=character_json_path,
                    bypass_write_fence=bypass_write_fence,
                )

            with _memory_http_clients(fake_client), patch.object(
                cm,
                "save_characters",
                side_effect=_fail_primary_save,
            ):
                rename_result = await characters_router_module.rename_catgirl(
                    "旧角色",
                    _DummyRequest({"new_name": "新角色"}),
                )

            assert rename_result.status_code == 500
            payload = json.loads(rename_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert "disk full" in payload["error"]

            current_characters = cm.load_characters()
            assert "旧角色" in current_characters.get("猫娘", {})
            assert "新角色" not in current_characters.get("猫娘", {})
            assert current_characters["当前猫娘"] == "旧角色"
            assert old_memory_dir.exists()
            assert not (Path(cm.memory_dir) / "新角色").exists()

            restored_recent_payload = json.loads((old_memory_dir / "recent.json").read_text(encoding="utf-8"))
            assert restored_recent_payload[0]["speaker"] == "旧角色"
            websocket.send_text.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("release_status", [503, 200], ids=["failed", "legacy-without-flush-ack"])
async def test_rename_catgirl_returns_503_and_keeps_disk_unchanged_when_memory_release_fails(release_status):
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        websocket = AsyncMock()

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state=_make_role_state_for_test({
                    "旧角色": SimpleNamespace(is_active=False, websocket=websocket, session=None),
                }),
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with _memory_http_clients(fake_client):
                add_result = await characters_router_module.add_catgirl(
                    _DummyRequest({"档案名": "旧角色"})
                )
            assert add_result["success"] is True

            characters = cm.load_characters()
            characters["当前猫娘"] = "旧角色"
            cm.save_characters(characters, bypass_write_fence=True)

            old_memory_dir = Path(cm.memory_dir) / "旧角色"
            old_memory_dir.mkdir(parents=True, exist_ok=True)
            (old_memory_dir / "recent.json").write_text(
                json.dumps(
                    [
                        {
                            "speaker": "旧角色",
                            "data": {"content": "旧角色说：你好"},
                        }
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            resume_memory = AsyncMock(return_value=True)
            fake_client.post.reset_mock()
            fake_response.status_code = release_status
            with patch(
                "utils.internal_http_client.get_internal_http_client", return_value=fake_client,
            ), patch.object(
                characters_router_module,
                "notify_memory_server_reload",
                resume_memory,
            ):
                rename_result = await characters_router_module.rename_catgirl(
                    "旧角色",
                    _DummyRequest({"new_name": "新角色"}),
                )

            assert rename_result.status_code == 503
            payload = json.loads(rename_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert payload["code"] == "MEMORY_SERVER_RELEASE_FAILED"
            fake_client.post.assert_awaited_once()
            params = fake_client.post.await_args.kwargs["params"]
            assert params["hold_derived_task_admission"] == params["flush_recent_pending"] == "true"
            claim_token = params["derived_task_claim_token"]
            resume_memory.assert_awaited_once_with(
                reason="角色重命名 release 失败补偿: 旧角色 -> 新角色",
                release_derived_task_claims={
                    "旧角色": (claim_token,),
                },
                replay_released_outbox=True,
            )

            current_characters = cm.load_characters()
            assert "旧角色" in current_characters.get("猫娘", {})
            assert "新角色" not in current_characters.get("猫娘", {})
            assert current_characters["当前猫娘"] == "旧角色"
            assert old_memory_dir.exists()
            assert (old_memory_dir / "recent.json").is_file()
            assert not (Path(cm.memory_dir) / "新角色").exists()
            websocket.send_text.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_catgirl_maintenance_error_preserves_original_exception_type_when_rollback_reports_string():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["维护重命名角色"] = {"昵称": "维护重命名角色"}
            cm.save_characters(characters, bypass_write_fence=True)

            maintenance_error = MaintenanceModeError(
                "maintenance_readonly",
                operation="rename",
                target="characters/维护重命名角色 -> 新角色",
            )
            original_save_characters = cm.save_characters

            def _raise_maintenance_on_primary_save(data, character_json_path=None, *, bypass_write_fence=False):
                if not bypass_write_fence and "新角色" in (data.get("猫娘") or {}):
                    raise maintenance_error
                return original_save_characters(
                    data,
                    character_json_path=character_json_path,
                    bypass_write_fence=bypass_write_fence,
                )

            with (
                patch.object(
                    characters_router_module,
                    "release_memory_server_character",
                    AsyncMock(return_value=True),
                ),
                patch.object(cm, "save_characters", side_effect=_raise_maintenance_on_primary_save),
                patch.object(
                    characters_router_module,
                    "_rollback_character_operation",
                    AsyncMock(return_value="notify_memory_server_reload failed: returned False"),
                ),
            ):
                with pytest.raises(MaintenanceModeError) as exc_info:
                    await characters_router_module.rename_catgirl(
                        "维护重命名角色",
                        _DummyRequest({"new_name": "新角色"}),
                    )

            assert exc_info.value is maintenance_error
            assert isinstance(exc_info.value.__cause__, RuntimeError)
            assert "notify_memory_server_reload failed: returned False" in str(exc_info.value.__cause__)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_error_rollback_finishes_when_request_is_cancelled(tmp_path):
    """Cancellation arriving in an error handler must not detach rollback."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {"昵称": "Old"}
        cm.save_characters(characters, bypass_write_fence=True)

        rollback_entered = asyncio.Event()
        release_rollback = asyncio.Event()

        async def _rollback(*_args, **_kwargs):
            rollback_entered.set()
            await release_rollback.wait()
            return ""

        with patch.object(
            crud,
            "release_memory_server_character",
            AsyncMock(return_value=True),
        ), patch.object(
            cm,
            "save_characters",
            side_effect=OSError("primary publish failed"),
        ), patch.object(
            crud,
            "_rollback_character_operation",
            side_effect=_rollback,
        ):
            operation = asyncio.create_task(crud.rename_catgirl(
                "Old", _DummyRequest({"new_name": "New"})
            ))
            await asyncio.wait_for(rollback_entered.wait(), timeout=3)
            operation.cancel()
            await asyncio.sleep(0.05)
            assert not operation.done()

            release_rollback.set()
            with pytest.raises(asyncio.CancelledError):
                await operation


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_sync_imports_legacy_dotted_name_but_rejects_unsafe_names():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
            installed_folder = Path(td) / "legacy_dotted_name_workshop_item"
            installed_folder.mkdir(parents=True, exist_ok=True)

            card_payloads = {
                "legacy.chara.json": {"档案名": "N.E.K.O", "昵称": "历史点号角色"},
                "traversal.chara.json": {"档案名": "..", "昵称": "路径穿越"},
                "trailing-dot.chara.json": {"档案名": "角色.", "昵称": "尾随点号"},
                "separator.chara.json": {"档案名": "角色/子目录", "昵称": "路径分隔符"},
            }
            for filename, payload in card_payloads.items():
                (installed_folder / filename).write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            reload_memory = AsyncMock(return_value=True)
            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch(
                "main_routers.characters_router.notify_memory_server_reload",
                reload_memory,
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                )

            assert sync_result["added"] == 1
            assert sync_result["found_character_names"] == ["N.E.K.O"]
            assert sync_result["added_character_names"] == ["N.E.K.O"]
            current_catgirls = cm.load_characters().get("猫娘", {})
            assert "N.E.K.O" in current_catgirls
            assert ".." not in current_catgirls
            assert "角色." not in current_catgirls
            assert "角色/子目录" not in current_catgirls
            reload_memory.assert_awaited_once_with(
                reason="创意工坊角色卡同步",
                resume_derived_task_names=["N.E.K.O"],
                workshop_publication_uids={"N.E.K.O": current_catgirls["N.E.K.O"]["_reserved"]["character_uid"]},
            )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_deleted_workshop_character_casefold_variant_is_not_restored_by_startup_sync():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            characters = cm.load_characters()
            initial_name = next(iter(characters.get("猫娘", {})))
            characters["猫娘"]["N.E.K.O"] = {"昵称": "会复活吗"}
            cm.save_characters(characters, bypass_write_fence=True)

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with _memory_http_clients(fake_client):
                delete_result = await characters_router_module.delete_catgirl("N.E.K.O")
            assert delete_result["success"] is True
            assert "N.E.K.O" not in cm.load_characters().get("猫娘", {})

            installed_folder = Path(td) / "mock_workshop_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "n.e.k.o", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 0
            assert sync_result["skipped"] >= 1
            current_characters = cm.load_characters()
            assert "n.e.k.o" not in current_characters.get("猫娘", {})
            assert current_characters["当前猫娘"] == initial_name


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_sync_skips_casefold_conflicting_dotted_names():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
            installed_folder = Path(td) / "casefold_conflict_workshop_item"
            installed_folder.mkdir(parents=True, exist_ok=True)

            for filename, payload in {
                "upper.chara.json": {"档案名": "N.E.K.O", "昵称": "历史点号角色"},
                "lower.chara.json": {"档案名": "n.e.k.o", "昵称": "大小写冲突角色"},
            }.items():
                (installed_folder / filename).write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                )

            assert sync_result["added"] == 1
            assert sync_result["skipped"] >= 1
            current_catgirls = cm.load_characters().get("猫娘", {})
            assert len(current_catgirls) == len(
                {name.casefold() for name in current_catgirls}
            )
            imported_names = {"N.E.K.O", "n.e.k.o"} & set(current_catgirls)
            assert len(imported_names) == 1
            assert sync_result["existing_character_names"] == [
                next(iter(imported_names))
            ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_skips_tombstone_state_when_cloudsave_local_state_is_unavailable(monkeypatch):
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
            importlib.import_module('main_routers.workshop_router.meta')._session_deleted_names.clear()
            characters = cm.load_characters()
            initial_name = next(iter(characters.get("猫娘", {})))
            characters["猫娘"]["禁用云存档删除角色"] = {"昵称": "禁用云存档删除角色"}
            characters["当前猫娘"] = initial_name
            cm.save_characters(characters, bypass_write_fence=True)

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            monkeypatch.setenv(CLOUDSAVE_DISABLED_ENV, "local_state_unavailable")
            with (
                _memory_http_clients(fake_client),
                patch.object(
                    cm,
                    "load_character_tombstones_state",
                    side_effect=AssertionError("disabled cloudsave delete path should not load tombstones"),
                ),
                patch.object(
                    cm,
                    "save_character_tombstones_state",
                    side_effect=AssertionError("disabled cloudsave delete path should not save tombstones"),
                ),
                patch.object(
                    characters_router_module,
                    "_build_character_tombstones_state",
                    side_effect=AssertionError("disabled cloudsave delete path should not build tombstones"),
                ),
            ):
                delete_result = await characters_router_module.delete_catgirl("禁用云存档删除角色")

            assert delete_result["success"] is True
            current_characters = cm.load_characters()
            assert "禁用云存档删除角色" not in current_characters.get("猫娘", {})
            assert current_characters["当前猫娘"] == initial_name

            installed_folder = Path(td) / "disabled_cloudsave_workshop_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "禁用云存档删除角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 0
            assert sync_result["skipped"] >= 1
            current_characters = cm.load_characters()
            assert "禁用云存档删除角色" not in current_characters.get("猫娘", {})
            importlib.import_module('main_routers.workshop_router.meta')._session_deleted_names.clear()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_manual_workshop_character_sync_restores_deleted_character_and_clears_tombstone():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            deleted_name = "N.E.K.O"
            deleted_alias = "n.e.k.o"
            restored_name = "N.e.k.o"
            cm.save_character_tombstones_state({
                "version": cm.CHARACTER_TOMBSTONES_STATE_VERSION,
                "tombstones": [
                    {
                        "character_name": deleted_name,
                        "deleted_at": "2026-05-25T00:00:00Z",
                        "sequence_number": 1,
                    },
                    {
                        "character_name": deleted_alias,
                        "deleted_at": "2026-05-25T00:00:01Z",
                        "sequence_number": 2,
                    },
                ],
            })

            installed_folder = Path(td) / "mock_workshop_manual_restore_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": restored_name, "昵称": "来自手动恢复"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            subscribed_items_mock = AsyncMock(
                return_value={
                    "success": True,
                    "items": [
                        {
                            "publishedFileId": "123456",
                            "installedFolder": str(installed_folder),
                        }
                    ],
                }
            )
            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                subscribed_items_mock,
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )
                second_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )

            assert sync_result["added"] == 1
            assert sync_result["added_character_names"] == [restored_name]
            assert sync_result["restored_deleted_names"] == [restored_name]
            current_characters = cm.load_characters()
            assert restored_name in current_characters.get("猫娘", {})
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert not any(
                str(entry.get("character_name") or "").casefold()
                == restored_name.casefold()
                for entry in tombstones
            )

            assert second_result["added"] == 0
            assert second_result["existing_character_names"] == [restored_name]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_manual_workshop_character_sync_clears_tombstone_for_existing_character():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            existing_name = "N.E.K.O"
            restored_name = "n.e.k.o"
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})[existing_name] = {
                "昵称": "已存在",
                "_reserved": {
                    "character_origin": {
                        "source": "steam_workshop",
                        "source_id": "123456",
                    }
                },
            }
            cm.save_characters(characters, bypass_write_fence=True)
            cm.save_character_tombstones_state({
                "version": cm.CHARACTER_TOMBSTONES_STATE_VERSION,
                "tombstones": [
                    {
                        "character_name": restored_name,
                        "deleted_at": "2026-05-25T00:00:00Z",
                        "sequence_number": 1,
                    }
                ],
            })

            installed_folder = Path(td) / "mock_workshop_existing_restore_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": restored_name, "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )

            assert sync_result["added"] == 0
            assert sync_result["existing_character_names"] == [existing_name]
            assert sync_result["restored_deleted_names"] == [existing_name]
            current_characters = cm.load_characters().get("猫娘", {})
            assert existing_name in current_characters
            assert restored_name not in current_characters
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert not any(entry.get("character_name") == restored_name for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_manual_workshop_character_sync_clears_tombstone_for_avatar_only_bound_character():
    # Regression: old / partially migrated data may bind only avatar.asset_source (e.g. live2d_item_id
    # migration writes only avatar.asset_source_id, or users manually bind a Workshop model in model settings),
    # with no character_origin. Unsubscribe already matches via avatar, deletes it, and writes a tombstone;
    # restore must also match via avatar and clear the tombstone, or this character stays stuck at 409 forever.
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            restored_name = "仅头像绑定角色"
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})[restored_name] = {
                "昵称": "已存在",
                "_reserved": {
                    "avatar": {
                        "asset_source": "steam_workshop",
                        "asset_source_id": "123456",
                    }
                },
            }
            cm.save_characters(characters, bypass_write_fence=True)
            cm.save_character_tombstones_state({
                "version": cm.CHARACTER_TOMBSTONES_STATE_VERSION,
                "tombstones": [
                    {
                        "character_name": restored_name,
                        "deleted_at": "2026-05-25T00:00:00Z",
                        "sequence_number": 1,
                    }
                ],
            })

            installed_folder = Path(td) / "mock_workshop_avatar_only_restore_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": restored_name, "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )

            assert sync_result["added"] == 0
            assert sync_result["existing_character_names"] == [restored_name]
            assert sync_result["restored_deleted_names"] == [restored_name]
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert not any(entry.get("character_name") == restored_name for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_manual_workshop_character_sync_keeps_tombstone_for_nonmatching_existing_character():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            restored_name = "同名本地角色"
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})[restored_name] = {"昵称": "本地角色"}
            cm.save_characters(characters, bypass_write_fence=True)
            cm.save_character_tombstones_state({
                "version": cm.CHARACTER_TOMBSTONES_STATE_VERSION,
                "tombstones": [
                    {
                        "character_name": restored_name,
                        "deleted_at": "2026-05-25T00:00:00Z",
                        "sequence_number": 1,
                    }
                ],
            })

            installed_folder = Path(td) / "mock_workshop_nonmatching_restore_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": restored_name, "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )

            assert sync_result["added"] == 0
            assert sync_result["existing_character_names"] == [restored_name]
            assert sync_result["restored_deleted_names"] == []
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert any(entry.get("character_name") == restored_name for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_manual_workshop_character_sync_defers_tombstone_cleanup_after_successful_save():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            restored_name = "延后清理墓碑角色"
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})[restored_name] = {
                "昵称": "已存在",
                "_reserved": {
                    "character_origin": {
                        "source": "steam_workshop",
                        "source_id": "123456",
                    }
                },
            }
            cm.save_characters(characters, bypass_write_fence=True)
            cm.save_character_tombstones_state({
                "version": cm.CHARACTER_TOMBSTONES_STATE_VERSION,
                "tombstones": [
                    {
                        "character_name": restored_name,
                        "deleted_at": "2026-05-25T00:00:00Z",
                        "sequence_number": 1,
                    }
                ],
            })

            installed_folder = Path(td) / "mock_workshop_deferred_restore_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "existing.chara.json").write_text(
                json.dumps({"档案名": restored_name, "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (installed_folder / "new.chara.json").write_text(
                json.dumps({"档案名": "新工坊角色", "昵称": "新角色"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with (
                patch.object(
                    workshop_router_module,
                    "get_subscribed_workshop_items",
                    AsyncMock(
                        return_value={
                            "success": True,
                            "items": [
                                {
                                    "publishedFileId": "123456",
                                    "installedFolder": str(installed_folder),
                                }
                            ],
                        }
                    ),
                ),
                patch.object(workshop_router_module, "_ensure_workshop_card_face_from_preview", return_value=False),
                patch.object(workshop_router_module, "_ensure_workshop_card_face_meta", return_value=False),
                patch.object(
                    workshop_router_module,
                    "is_write_fence_active",
                    side_effect=[False, False, False, False, False, False, True],
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards(
                    target_item_id="123456",
                    restore_deleted=True,
                )

            assert sync_result["added"] == 1
            assert sync_result["tombstone_cleanup_deferred"] is True
            assert "新工坊角色" in cm.load_characters().get("猫娘", {})
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert any(entry.get("character_name") == restored_name for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_single_workshop_character_card_treats_restored_existing_as_success():
    workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
    sync_result = {
        "added": 0,
        "backfilled_faces": 0,
        "skipped": 1,
        "errors": 0,
        "target_found": True,
        "found_character_names": ["恢复角色"],
        "existing_character_names": ["恢复角色"],
        "restored_deleted_names": ["恢复角色"],
    }

    with patch.object(
        workshop_router_module,
        "sync_workshop_character_cards",
        AsyncMock(return_value=sync_result),
    ):
        response = await workshop_router_module.api_sync_single_workshop_character_card("123456")

    assert response["success"] is True
    assert response["restored_deleted_names"] == ["恢复角色"]
    assert response["message"] == "已加入角色卡：恢复角色"
    # Frontend success notifications read only added_character_names. Restore-only results must include restored names,
    # or formatWorkshopCharacterNameList falls back to "unknown character card".
    assert response["added_character_names"] == ["恢复角色"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sync_result", "expected_status", "expected_code"),
    [
        (
            {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 0,
                "target_found": False,
                "code": "WORKSHOP_ITEM_NOT_FOUND",
            },
            404,
            "WORKSHOP_ITEM_NOT_FOUND",
        ),
        (
            {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 1,
                "errors": 0,
                "target_found": True,
                "found_character_names": ["已存在角色"],
                "existing_character_names": ["已存在角色"],
            },
            409,
            "WORKSHOP_CHARACTER_ALREADY_EXISTS",
        ),
        (
            {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 0,
                "target_found": True,
                "found_character_names": [],
                "existing_character_names": [],
            },
            404,
            "WORKSHOP_CHARACTER_NOT_FOUND",
        ),
        (
            {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 0,
                "target_found": True,
                "found_character_names": ["未加入角色"],
                "existing_character_names": [],
            },
            422,
            "WORKSHOP_CHARACTER_NOT_ADDED",
        ),
        (
            # A genuine backend exception explicitly marked WORKSHOP_SYNC_FAILED must return 500;
            # stale target_found / found_character_names values must not misclassify it as a business outcome.
            {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 1,
                "target_found": True,
                "found_character_names": [],
                "existing_character_names": [],
                "code": "WORKSHOP_SYNC_FAILED",
            },
            500,
            "WORKSHOP_SYNC_FAILED",
        ),
    ],
)
async def test_sync_single_workshop_character_card_uses_error_status_codes(
    sync_result,
    expected_status,
    expected_code,
):
    workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

    with patch.object(
        workshop_router_module,
        "sync_workshop_character_cards",
        AsyncMock(return_value=sync_result),
    ):
        response = await workshop_router_module.api_sync_single_workshop_character_card("123456")

    payload = json.loads(response.body.decode("utf-8"))
    assert response.status_code == expected_status
    assert payload["success"] is False
    assert payload["code"] == expected_code
    assert "error" in payload


@pytest.mark.unit
@pytest.mark.asyncio
async def test_batch_workshop_character_sync_reports_subscription_unavailable():
    workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
    sync_result = {
        "added": 0,
        "backfilled_faces": 0,
        "skipped": 0,
        "errors": 1,
        "code": "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE",
    }

    with patch.object(
        workshop_router_module,
        "sync_workshop_character_cards",
        AsyncMock(return_value=sync_result),
    ):
        response = await workshop_router_module.api_sync_workshop_character_cards()

    payload = json.loads(response.body.decode("utf-8"))
    assert response.status_code == 503
    assert payload["success"] is False
    assert payload["code"] == "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE"
    assert payload["errors"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_batch_workshop_character_sync_reports_internal_failure_as_500():
    # Bulk endpoints must also return 500 for backend exceptions marked WORKSHOP_SYNC_FAILED,
    # rather than disguising them as successful synchronization.
    workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")
    sync_result = {
        "added": 0,
        "backfilled_faces": 0,
        "skipped": 0,
        "errors": 1,
        "code": "WORKSHOP_SYNC_FAILED",
    }

    with patch.object(
        workshop_router_module,
        "sync_workshop_character_cards",
        AsyncMock(return_value=sync_result),
    ):
        response = await workshop_router_module.api_sync_workshop_character_cards()

    payload = json.loads(response.body.decode("utf-8"))
    assert response.status_code == 500
    assert payload["success"] is False
    assert payload["code"] == "WORKSHOP_SYNC_FAILED"
    assert payload["errors"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_skips_save_when_maintenance_fence_turns_on():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_maintenance_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "维护态工坊角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            maintenance_error = MaintenanceModeError(
                "maintenance_readonly",
                operation="save",
                target="characters.json",
            )
            assert_saved_mock = AsyncMock(side_effect=maintenance_error)

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch.object(cm, "asave_characters", assert_saved_mock):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result == {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 0,
                "blocked_by_write_fence": True,
            }
            assert_saved_mock.assert_awaited_once()
            assert "维护态工坊角色" not in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_preserves_persona_override_written_during_scan():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_persona_race_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "启动竞态工坊角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            current_name = cm.load_characters()["当前猫娘"]

            def _write_persona_override_during_scan(_installed_folder, _chara_name=None, _chara_file_stem=None):
                latest = cm.load_characters()
                latest["猫娘"][current_name].setdefault("_reserved", {})["persona_override"] = {
                    "preset_id": "classic_genki",
                    "source": "onboarding",
                    "selected_at": "2026-05-08T12:00:00Z",
                    "prompt_guidance": "保持测试人格",
                    "profile": {
                        "性格原型": "经典元气猫娘",
                    },
                }
                cm.save_characters(latest, bypass_write_fence=True)
                return None

            with (
                patch.object(
                    workshop_router_module,
                    "get_subscribed_workshop_items",
                    AsyncMock(
                        return_value={
                            "success": True,
                            "items": [
                                {
                                    "publishedFileId": "123456",
                                    "installedFolder": str(installed_folder),
                                }
                            ],
                        }
                    ),
                ),
                patch.object(
                    workshop_router_module,
                    "find_preview_image_in_folder",
                    side_effect=_write_persona_override_during_scan,
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 1
            saved_characters = cm.load_characters()
            assert "启动竞态工坊角色" in saved_characters.get("猫娘", {})
            saved_override = saved_characters["猫娘"][current_name].get("_reserved", {}).get("persona_override")
            assert saved_override["preset_id"] == "classic_genki"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_does_not_write_orphan_face_when_pending_add_is_skipped():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_orphan_face_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "并发工坊角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            duplicate_dir = installed_folder / "duplicate"
            duplicate_dir.mkdir()
            (duplicate_dir / "重复角色卡.chara.json").write_text(
                json.dumps({"档案名": "并发工坊角色", "昵称": "重复工坊卡"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            preview_path = installed_folder / "preview.png"
            Image.new("RGBA", (1024, 1024), (80, 160, 220, 255)).save(preview_path)

            def _create_same_character_during_scan(_installed_folder, _chara_name=None, _chara_file_stem=None):
                latest = cm.load_characters()
                latest.setdefault("猫娘", {})["并发工坊角色"] = {"昵称": "并发创建"}
                cm.save_characters(latest, bypass_write_fence=True)
                return str(preview_path)

            with (
                patch.object(
                    workshop_router_module,
                    "get_subscribed_workshop_items",
                    AsyncMock(
                        return_value={
                            "success": True,
                            "items": [
                                {
                                    "publishedFileId": "123456",
                                    "installedFolder": str(installed_folder),
                                }
                            ],
                        }
                    ),
                ),
                patch.object(
                    workshop_router_module,
                    "find_preview_image_in_folder",
                    side_effect=_create_same_character_during_scan,
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 0
            assert sync_result["skipped"] >= 1
            saved_characters = cm.load_characters()
            assert saved_characters["猫娘"]["并发工坊角色"]["昵称"] == "并发创建"
            assert not (cm.card_faces_dir / "并发工坊角色.png").exists()
            assert not cm.card_face_meta_path("并发工坊角色").exists()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_aborts_when_latest_catgirl_map_is_malformed():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_bad_latest_characters"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "坏结构保护角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            initial_characters = cm.load_characters()
            malformed_latest = {**initial_characters, "猫娘": []}
            save_mock = AsyncMock()

            with (
                patch.object(
                    workshop_router_module,
                    "get_subscribed_workshop_items",
                    AsyncMock(
                        return_value={
                            "success": True,
                            "items": [
                                {
                                    "publishedFileId": "123456",
                                    "installedFolder": str(installed_folder),
                                }
                            ],
                        }
                    ),
                ),
                patch.object(cm, "aload_characters", AsyncMock(side_effect=[initial_characters, malformed_latest])),
                patch.object(cm, "asave_characters", save_mock),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 0
            assert sync_result["errors"] == 1
            save_mock.assert_not_awaited()
            assert "坏结构保护角色" not in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_skips_face_writes_when_maintenance_fence_turns_on_mid_scan():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_face_fence_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "围栏封面角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            Image.new("RGBA", (1024, 1024), (80, 160, 220, 255)).save(installed_folder / "preview.png")

            fence_states = iter([False, True])

            def _fake_write_fence(_config_mgr):
                return next(fence_states, True)

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch.object(workshop_router_module, "is_write_fence_active", side_effect=_fake_write_fence):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result == {
                "added": 0,
                "backfilled_faces": 0,
                "skipped": 0,
                "errors": 0,
                "blocked_by_write_fence": True,
            }
            assert "围栏封面角色" not in cm.load_characters().get("猫娘", {})
            assert not (cm.card_faces_dir / "围栏封面角色.png").exists()
            assert not cm.card_face_meta_path("围栏封面角色").exists()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_counts_errors_when_new_face_backfill_fails():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_face_error_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "封面失败角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch.object(
                workshop_router_module,
                "_ensure_workshop_card_face_from_preview",
                side_effect=RuntimeError("preview render failed"),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 1
            assert sync_result["errors"] == 1
            assert "封面失败角色" in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_counts_errors_when_existing_face_backfill_fails():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["已有工坊角色"] = {
                "昵称": "已存在",
                "_reserved": {
                    "character_origin": {
                        "source": "steam_workshop",
                        "source_id": "123456",
                    }
                },
            }
            cm.save_characters(characters, bypass_write_fence=True)

            installed_folder = Path(td) / "mock_workshop_existing_face_error_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps({"档案名": "已有工坊角色", "昵称": "来自工坊"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch.object(
                workshop_router_module,
                "_ensure_workshop_card_face_from_preview",
                side_effect=RuntimeError("preview render failed"),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 0
            assert sync_result["skipped"] >= 1
            assert sync_result["errors"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_uses_character_specific_preview_in_multi_card_item():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_multi_card_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "Alice.chara.json").write_text(
                json.dumps({"档案名": "Alice", "昵称": "from workshop"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (installed_folder / "Bob.chara.json").write_text(
                json.dumps({"档案名": "Bob", "昵称": "from workshop"}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            Image.new("RGBA", (1024, 1024), (80, 160, 220, 255)).save(installed_folder / "Alice.png")
            Image.new("RGBA", (1024, 1024), (120, 80, 180, 255)).save(installed_folder / "Bob.png")

            preview_by_character = {}

            def _capture_preview(_config_mgr, chara_name, preview_image_path, _item):
                preview_by_character[chara_name] = Path(preview_image_path).name if preview_image_path else None
                return True

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "123456",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ), patch.object(
                workshop_router_module,
                "_ensure_workshop_card_face_from_preview",
                side_effect=_capture_preview,
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

            assert sync_result["added"] == 2
            assert preview_by_character == {
                "Alice": "Alice.png",
                "Bob": "Bob.png",
            }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sync_workshop_character_cards_persists_character_origin_metadata():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_origin_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            (installed_folder / "角色卡.chara.json").write_text(
                json.dumps(
                    {
                        "档案名": "工坊同步角色",
                        "昵称": "来自创意工坊",
                        "model_type": "live2d",
                        "live2d": "Blue cat",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "3671939765",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

        assert sync_result["added"] == 1

        from utils.config_manager import get_reserved

        current_characters = cm.load_characters()
        payload = current_characters.get("猫娘", {}).get("工坊同步角色")
        assert isinstance(payload, dict)
        assert payload["昵称"] == "来自创意工坊"
        assert get_reserved(payload, "avatar", "asset_source", default="") == "steam_workshop"
        assert get_reserved(payload, "avatar", "asset_source_id", default="") == "3671939765"
        assert get_reserved(payload, "avatar", "live2d", "model_path", default="") == "/workshop/3671939765/Blue cat/Blue cat.model3.json"
        assert get_reserved(payload, "character_origin", "source", default="") == "steam_workshop"
        assert get_reserved(payload, "character_origin", "source_id", default="") == "3671939765"
        assert get_reserved(payload, "character_origin", "display_name", default="") == "Blue cat"
        assert get_reserved(payload, "character_origin", "model_ref", default="") == "/workshop/3671939765/Blue cat/Blue cat.model3.json"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "card_payload", "expected_model_field", "expected_model_ref", "expected_display_name",
        "local_override", "republished_model",
    ),
    (
        (
            {
                "档案名": "工坊VRM角色",
                "昵称": "来自创意工坊 VRM",
                "model_type": "vrm",
                "vrm": "/user_vrm/BlueCat.vrm",
            },
            "vrm",
            "/workshop/3671939765/BlueCat.vrm",
            "BlueCat",
            None,
            None,
        ),
        (
            {
                "档案名": "工坊MMD角色",
                "昵称": "来自创意工坊 MMD",
                "model_type": "mmd",
                "mmd": "/user_mmd/miku/Miku.pmx",
            },
            "mmd",
            "/workshop/3671939765/miku/Miku.pmx",
            "Miku",
            "/user_mmd/Custom.pmx",
            None,
        ),
        (
            {
                "档案名": "工坊重新发布MMD角色",
                "model_type": "live3d",
                "mmd": "/workshop/123/Avatar.pmx",
            },
            "mmd",
            "/workshop/3671939765/123/Avatar.pmx",
            "Avatar",
            None,
            ("123/Avatar.pmx", "123/Avatar.pmx"),
        ),
        (
            {
                "档案名": "工坊本地MMD重新发布角色",
                "model_type": "live3d",
                "mmd": "/user_mmd/Avatar.pmx",
            },
            "mmd",
            "/workshop/3671939765/Avatar.pmx",
            "Avatar",
            None,
            ("123/Avatar.pmx", "123/Avatar.pmx"),
        ),
        (
            {
                "档案名": "工坊根目录MMD角色",
                "model_type": "live3d",
                "mmd": "/user_mmd/Avatar.pmx",
            },
            "mmd",
            "/workshop/3671939765/Avatar.pmx",
            "Avatar",
            None,
            ("/workshop/123/Avatar.pmx", "Avatar.pmx"),
        ),
    ),
)
async def test_sync_workshop_character_cards_persists_live3d_workshop_origin_metadata(
    card_payload,
    expected_model_field,
    expected_model_ref,
    expected_display_name,
    local_override,
    republished_model,
):
    from main_routers.workshop_router.meta import _build_subscriber_workshop_model_ref
    from utils.config_manager import get_reserved, set_reserved

    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            workshop_router_module = reload_module("main_routers.workshop_router.sync_cards")

            installed_folder = Path(td) / "mock_workshop_live3d_item"
            installed_folder.mkdir(parents=True, exist_ok=True)
            packaged_file = installed_folder / expected_model_ref.removeprefix("/workshop/3671939765/")
            packaged_file.parent.mkdir(parents=True, exist_ok=True)
            packaged_file.touch()
            card_file = installed_folder / "角色卡.chara.json"
            card_file.write_text(
                json.dumps(card_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            with patch.object(
                workshop_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value={
                        "success": True,
                        "items": [
                            {
                                "publishedFileId": "3671939765",
                                "installedFolder": str(installed_folder),
                            }
                        ],
                    }
                ),
            ):
                sync_result = await workshop_router_module.sync_workshop_character_cards()

                assert sync_result["added"] == 1
                current_characters = cm.load_characters()
                name = card_payload["档案名"]
                payload = current_characters["猫娘"][name]
                assert get_reserved(payload, "avatar", "asset_source") == "steam_workshop"
                assert get_reserved(payload, "avatar", "asset_source_id") == "3671939765"
                assert get_reserved(payload, "avatar", "model_type") == "live3d"
                assert get_reserved(payload, "avatar", expected_model_field, "model_path") == expected_model_ref
                assert get_reserved(payload, "character_origin", "source") == "steam_workshop"
                assert get_reserved(payload, "character_origin", "source_id") == "3671939765"
                assert get_reserved(payload, "character_origin", "display_name") == expected_display_name
                assert get_reserved(payload, "character_origin", "model_ref") == expected_model_ref

                old_model_ref = _build_subscriber_workshop_model_ref(
                    "3671939765", card_payload[expected_model_field],
                )
                set_reserved(payload, "character_origin", "model_ref", old_model_ref)
                set_reserved(payload, "avatar", expected_model_field, "model_path", local_override or old_model_ref)
                if local_override:
                    set_reserved(payload, "avatar", "asset_source", "local_imported")
                    set_reserved(payload, "avatar", "asset_source_id", "")
                await cm.asave_characters(current_characters)

                if republished_model:
                    updated_card_ref, updated_file_path = republished_model
                    updated_card = {**card_payload, expected_model_field: updated_card_ref}
                    card_file.write_text(json.dumps(updated_card, ensure_ascii=False), encoding="utf-8")
                    republished_file = installed_folder / updated_file_path
                    republished_file.parent.mkdir(parents=True, exist_ok=True)
                    republished_file.touch()
                    expected_model_ref = f"/workshop/3671939765/{updated_file_path}"
                    original_file = installed_folder / old_model_ref.removeprefix("/workshop/3671939765/")
                    original_file.parent.mkdir(parents=True, exist_ok=True)
                    original_file.touch()
                    reload_characters = AsyncMock()
                    with (
                        patch.object(cm, "aload_characters", wraps=cm.aload_characters) as load,
                        patch.object(cm, "asave_characters", wraps=cm.asave_characters) as save,
                        patch.object(workshop_router_module, "get_initialize_character_data", return_value=reload_characters),
                    ):
                        await workshop_router_module.sync_workshop_character_cards()
                        await workshop_router_module.sync_workshop_character_cards()
                        assert load.await_count == 2
                        save.assert_not_awaited()
                        reload_characters.assert_not_awaited()
                    original_file.unlink()

                with patch.object(cm, "asave_characters", wraps=cm.asave_characters) as save:
                    repaired = await workshop_router_module.sync_workshop_character_cards()
                    await workshop_router_module.sync_workshop_character_cards()
                    save.assert_awaited_once()

                assert repaired["added"] == 0
                assert repaired["errors"] == 0
                payload = cm.load_characters()["猫娘"][name]
                assert get_reserved(payload, "character_origin", "model_ref") == expected_model_ref
                assert get_reserved(payload, "avatar", expected_model_field, "model_path") == (
                    local_override or expected_model_ref
                )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_workshop_repair_cancellation_waits_for_config_save(tmp_path, monkeypatch):
    from main_routers.workshop_router import sync_cards
    from utils.config_manager import get_reserved, set_reserved

    name = "工坊VRM角色"
    item_id = "123"
    old_ref = f"/workshop/{item_id}/user_vrm/Avatar.vrm"
    character = {}
    set_reserved(character, "character_origin", "source", "steam_workshop")
    set_reserved(character, "character_origin", "source_id", item_id)
    set_reserved(character, "character_origin", "model_ref", old_ref)
    characters = {"猫娘": {name: character}}
    (tmp_path / "Avatar.vrm").touch()
    (tmp_path / "Avatar.chara.json").write_text(
        json.dumps({"档案名": name, "vrm": "/user_vrm/Avatar.vrm"}),
        encoding="utf-8",
    )

    lock = asyncio.Lock()
    save_started = asyncio.Event()
    finish_save = asyncio.Event()
    saved = []

    async def save_characters(data):
        save_started.set()
        await finish_save.wait()
        saved.append(data)

    config_mgr = SimpleNamespace(
        aload_characters=AsyncMock(side_effect=lambda: copy.deepcopy(characters)),
        asave_characters=save_characters,
    )
    monkeypatch.setattr(sync_cards, "_ugc_sync_lock", lock)
    monkeypatch.setattr(sync_cards, "get_config_manager", lambda: config_mgr)
    monkeypatch.setattr(sync_cards, "get_subscribed_workshop_items", AsyncMock(return_value={
        "success": True,
        "items": [{"publishedFileId": item_id, "installedFolder": str(tmp_path)}],
    }))
    monkeypatch.setattr(sync_cards, "is_write_fence_active", lambda _: False)
    monkeypatch.setattr(sync_cards, "_load_deleted_character_names", lambda _: set())
    monkeypatch.setattr(sync_cards, "_ensure_workshop_card_face_meta", lambda *_: False)

    sync = asyncio.create_task(sync_cards.sync_workshop_character_cards())
    try:
        await asyncio.wait_for(save_started.wait(), timeout=5)
        sync.cancel()
        await asyncio.sleep(0)
        assert lock.locked()
        assert not sync.done()
    finally:
        finish_save.set()
        outcome, = await asyncio.gather(sync, return_exceptions=True)

    assert isinstance(outcome, asyncio.CancelledError)
    assert not lock.locked()
    assert len(saved) == 1
    assert get_reserved(saved[0]["猫娘"][name], "character_origin", "model_ref") == f"/workshop/{item_id}/Avatar.vrm"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_returns_error_when_memory_cleanup_fails():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["删除失败角色"] = {"昵称": "删除失败角色"}
            cm.save_characters(characters, bypass_write_fence=True)

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            with (
                _memory_http_clients(fake_client),
                patch(
                    "main_routers.characters_router.crud.delete_character_memory_storage",
                    side_effect=OSError("time_indexed.db is locked"),
                ),
            ):
                delete_result = await characters_router_module.delete_catgirl("删除失败角色")

            assert delete_result.status_code == 500
            payload = json.loads(delete_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert "time_indexed.db is locked" in payload["error"]
            assert payload["memory_server_released"] is True
            assert "删除失败角色" in cm.load_characters().get("猫娘", {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_returns_503_when_memory_handle_release_fails_before_disk_changes():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["删除句柄失败角色"] = {"昵称": "删除句柄失败角色"}
            cm.save_characters(characters, bypass_write_fence=True)

            with (
                patch.object(
                    characters_router_module,
                    "release_memory_server_character",
                    AsyncMock(return_value=False),
                ),
                patch.object(
                    characters_router_module,
                    "notify_memory_server_reload",
                    AsyncMock(return_value=True),
                ),
                patch.object(characters_router_module, "delete_character_memory_storage") as mock_delete_memory,
            ):
                delete_result = await characters_router_module.delete_catgirl("删除句柄失败角色")

            assert delete_result.status_code == 503
            payload = json.loads(delete_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert payload["memory_server_released"] is False
            assert "删除句柄失败角色" in cm.load_characters().get("猫娘", {})
            mock_delete_memory.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_rolls_back_tombstone_and_memory_when_persist_failure_occurs():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["删除回滚角色"] = {
                "昵称": "删除回滚角色", "_reserved": {"character_id": "rollback-delete-id"}}
            cm.save_characters(characters, bypass_write_fence=True)

            memory_dir = Path(cm.memory_dir) / "删除回滚角色"
            memory_dir.mkdir(parents=True, exist_ok=True)
            (memory_dir / "recent.json").write_text(
                json.dumps([{"speaker": "删除回滚角色", "content": "你好"}], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            from services.theater.numeric_v2_archive import NumericV2ArchiveStore

            numeric_archive_store = NumericV2ArchiveStore(
                Path(cm.app_docs_dir) / "theater"
            )
            numeric_public_archive_path = numeric_archive_store._public_archive_path(
                "character_delete_rollback_archive"
            )
            numeric_archive_store._write(numeric_public_archive_path, {
                "schema": "neko.theater.numeric.v2.public-archive",
                "story_id": "character_delete_rollback_story",
                "session_id": "character_delete_rollback_archive",
                "character_id": "",
                "catgirl_name": "删除回滚角色",
            })
            numeric_archive_store.prepare_forget(story_id='deleted_story', character_id='rollback-delete-id',
                legacy_catgirl_name='删除回滚角色')
            forget_path = numeric_archive_store._forget_path('deleted_story', 'rollback-delete-id')
            forget_before = forget_path.read_bytes()
            deleted_before_config_save = []

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response

            original_save_characters = cm.save_characters

            def _fail_primary_save(data, character_json_path=None, *, bypass_write_fence=False):
                if not bypass_write_fence and "删除回滚角色" not in (data.get("猫娘") or {}):
                    deleted_before_config_save.append(not forget_path.exists())
                    raise OSError("disk full")
                return original_save_characters(
                    data,
                    character_json_path=character_json_path,
                    bypass_write_fence=bypass_write_fence,
                )

            with _memory_http_clients(fake_client), patch.object(
                cm,
                "save_characters",
                side_effect=_fail_primary_save,
            ):
                delete_result = await characters_router_module.delete_catgirl("删除回滚角色")

            assert delete_result.status_code == 500
            payload = json.loads(delete_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert "disk full" in payload["error"]
            assert payload["memory_server_released"] is True
            assert "删除回滚角色" in cm.load_characters().get("猫娘", {})
            assert (memory_dir / "recent.json").is_file()
            assert numeric_public_archive_path.is_file()
            assert deleted_before_config_save == [True]
            assert forget_path.read_bytes() == forget_before
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert not any(entry.get("character_name") == "删除回滚角色" for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("fail_after_delete", [False, True])
async def test_delete_catgirl_erases_quarantined_public_archives_inside_snapshot(fail_after_delete):
    """Quarantined cold archives of the character and of unknown owners go with her, rollback-safe."""
    import hashlib

    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["隔离删除角色"] = {
                "昵称": "隔离删除角色", "_reserved": {"character_id": "quarantine-delete-id"}}
            cm.save_characters(characters, bypass_write_fence=True)
            memory_dir = Path(cm.memory_dir) / "隔离删除角色"
            memory_dir.mkdir(parents=True, exist_ok=True)
            (memory_dir / "recent.json").write_text("[]", encoding="utf-8")

            from services.theater.numeric_v2_archive import NumericV2ArchiveStore, quarantined_file_name

            store = NumericV2ArchiveStore(Path(cm.app_docs_dir) / "theater")
            quarantine_root = store.public_archive_quarantine_root
            quarantine_root.mkdir(parents=True)

            def quarantined(label: str, content: str) -> Path:
                key = hashlib.sha256(label.encode("utf-8")).hexdigest()
                path = quarantine_root / quarantined_file_name("invalid", f"{key}.json")
                path.write_text(content, encoding="utf-8")
                return path

            own = quarantined("own", json.dumps({"story_id": "s", "character_id": "quarantine-delete-id"}))
            legacy = quarantined("legacy", json.dumps({"character_id": "", "catgirl_name": "隔离删除角色"}))
            unattributable = quarantined("unknown", "{broken")
            other = quarantined("other", json.dumps({"story_id": "s", "character_id": "other-character"}))
            erased = {path: path.read_bytes() for path in (own, legacy, unattributable)}
            other_before = other.read_bytes()
            erased_before_config_save = []

            fake_response = type(
                "Resp",
                (),
                {"status_code": 200, "json": lambda self: {"status": "success"}},
            )()
            fake_client = AsyncMock()
            fake_client.__aenter__.return_value = fake_client
            fake_client.__aexit__.return_value = False
            fake_client.post.return_value = fake_response
            original_save_characters = cm.save_characters

            def _save_characters(data, character_json_path=None, *, bypass_write_fence=False):
                if not bypass_write_fence and "隔离删除角色" not in (data.get("猫娘") or {}):
                    erased_before_config_save.append(
                        [path.exists() for path in erased] + [other.exists()]
                    )
                    if fail_after_delete:
                        raise OSError("disk full")
                return original_save_characters(
                    data,
                    character_json_path=character_json_path,
                    bypass_write_fence=bypass_write_fence,
                )

            with _memory_http_clients(fake_client), patch.object(
                cm,
                "save_characters",
                side_effect=_save_characters,
            ):
                delete_result = await characters_router_module.delete_catgirl("隔离删除角色")

            assert erased_before_config_save == [[False, False, False, True]]
            assert other.read_bytes() == other_before
            if fail_after_delete:
                assert delete_result.status_code == 500
                assert "隔离删除角色" in cm.load_characters().get("猫娘", {})
                assert {path: path.read_bytes() for path in erased} == erased
            else:
                assert delete_result["success"] is True
                assert "隔离删除角色" not in cm.load_characters().get("猫娘", {})
                assert not any(path.exists() for path in erased)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_rolls_back_when_notify_reload_returns_false():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["删除重载失败角色"] = {"昵称": "删除重载失败角色"}
            cm.save_characters(characters, bypass_write_fence=True)

            memory_dir = Path(cm.memory_dir) / "删除重载失败角色"
            memory_dir.mkdir(parents=True, exist_ok=True)
            recent_path = memory_dir / "recent.json"
            recent_path.write_text("[]", encoding="utf-8")

            with (
                patch.object(
                    characters_router_module,
                    "release_memory_server_character",
                    AsyncMock(return_value=True),
                ),
                patch.object(
                    characters_router_module,
                    "notify_memory_server_reload",
                    AsyncMock(side_effect=[False, True]),
                ),
            ):
                delete_result = await characters_router_module.delete_catgirl("删除重载失败角色")

            assert delete_result.status_code == 500
            payload = json.loads(delete_result.body.decode("utf-8"))
            assert payload["success"] is False
            assert "notify_memory_server_reload returned False" in payload["error"]
            assert payload["memory_server_released"] is True

            reloaded_characters = cm.load_characters()
            assert "删除重载失败角色" in reloaded_characters.get("猫娘", {})
            assert recent_path.is_file()
            tombstones = cm.load_character_tombstones_state().get("tombstones") or []
            assert not any(entry.get("character_name") == "删除重载失败角色" for entry in tombstones)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_catgirl_maintenance_error_preserves_original_exception_type_when_rollback_reports_string():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters = cm.load_characters()
            characters.setdefault("猫娘", {})["维护删除角色"] = {"昵称": "维护删除角色"}
            cm.save_characters(characters, bypass_write_fence=True)

            maintenance_error = MaintenanceModeError(
                "maintenance_readonly",
                operation="delete",
                target="characters/维护删除角色",
            )
            original_save_characters = cm.save_characters

            def _raise_maintenance_on_primary_save(data, character_json_path=None, *, bypass_write_fence=False):
                if not bypass_write_fence and "维护删除角色" not in (data.get("猫娘") or {}):
                    raise maintenance_error
                return original_save_characters(
                    data,
                    character_json_path=character_json_path,
                    bypass_write_fence=bypass_write_fence,
                )

            with (
                patch.object(
                    characters_router_module,
                    "release_memory_server_character",
                    AsyncMock(return_value=True),
                ),
                patch.object(cm, "save_characters", side_effect=_raise_maintenance_on_primary_save),
                patch.object(
                    characters_router_module,
                    "_rollback_character_operation",
                    AsyncMock(return_value="tombstones restore failed: readonly"),
                ),
            ):
                with pytest.raises(MaintenanceModeError) as exc_info:
                    await characters_router_module.delete_catgirl("维护删除角色")

            assert exc_info.value is maintenance_error
            assert isinstance(exc_info.value.__cause__, RuntimeError)
            assert "tombstones restore failed: readonly" in str(exc_info.value.__cause__)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cancel_save", "fail_save"),
    [(True, False), (True, True), (False, True)],
    ids=["cancel-late-write", "cancel-and-write-error", "write-error-without-cancel"],
)
async def test_synced_delete_settles_provisional_save_before_returning(tmp_path, monkeypatch, cancel_save, fail_save):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    old, fallback, uid = 'ProvisionalPrimary', 'ProvisionalSpare', 'a' * 32
    roles = cm.load_characters()
    roles['当前猫娘'] = old
    roles['猫娘'] = {old: {'昵称': old, '_reserved': {'character_uid': uid}}, fallback: {'昵称': fallback}}
    cm.save_characters(roles, bypass_write_fence=True)
    actual_save = cm.save_characters
    save_error = OSError('synthetic provisional save failure')
    entered, landed = asyncio.Event(), asyncio.Event()
    do_save = threading.Event()
    loop = asyncio.get_running_loop()
    paused = False

    def save(value, *args, **kwargs):
        nonlocal paused
        if value['当前猫娘'] == fallback and old in value['猫娘'] and not paused:
            paused = True
            loop.call_soon_threadsafe(entered.set)
            if not do_save.wait(8):
                raise TimeoutError('test release of the real writer')
            try:
                if fail_save:
                    raise save_error
                return actual_save(value, *args, **kwargs)
            finally:
                loop.call_soon_threadsafe(landed.set)
        return actual_save(value, *args, **kwargs)

    socket = SimpleNamespace(send_text=AsyncMock())
    monkeypatch.setattr(cm, 'save_characters', save)
    monkeypatch.setattr(crud, 'get_config_manager', lambda: cm)
    monkeypatch.setattr(crud, 'character_config_mutation_lock', asyncio.Lock())
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 71)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', old)
    monkeypatch.setattr(crud, 'get_session_manager', lambda: {old: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, 'get_switch_current_catgirl_fast', lambda: AsyncMock())
    monkeypatch.setattr(crud, 'force_disable_agent_for_character_switch', AsyncMock())
    monkeypatch.setattr(crud, 'is_character_lifecycle_locked', lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, 'conversation_busy', lambda _: False)
    delete = AsyncMock()
    monkeypatch.setattr(crud, '_delete_catgirl_by_name_serialized', delete)

    task = asyncio.create_task(crud._delete_synced_character(uid, AsyncMock()))
    writer_entered = False
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        writer_entered = True
        if cancel_save:
            task.cancel()
            # Cancellation must not outrun the real ConfigManager writer thread.
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=1.5)
            assert crud.character_config_mutation_lock.locked()
    finally:
        do_save.set()
        if writer_entered:
            await asyncio.wait_for(landed.wait(), timeout=5)
            expected_error = asyncio.CancelledError if cancel_save else OSError
            with pytest.raises(expected_error) as exc_info:
                await asyncio.wait_for(task, timeout=5)
            if not cancel_save:
                assert exc_info.value is save_error
        elif task.done() and not task.cancelled():
            task.result()  # surface the original early failure instead of masking it with cleanup timeout
        elif not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert not crud.character_config_mutation_lock.locked()
    stored = cm.load_characters()
    response = json.loads((await crud.get_current_catgirl()).body)
    delete.assert_not_awaited()
    socket.send_text.assert_not_awaited()
    assert old in stored['猫娘']
    assert stored['当前猫娘'] == old
    assert response == {'current_catgirl': old, 'switch_revision': 71}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [".", "B"])
async def test_synced_legacy_delete_cancel_after_save_notifies_only_a_changed_selection(tmp_path, monkeypatch, initial):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "a" * 32
    chars = cm.load_characters()
    chars["猫娘"] = {".": {"昵称": "legacy", "_reserved": {"character_uid": uid}}, "B": {"昵称": "fallback"}}
    chars["当前猫娘"] = initial
    cm.save_characters(chars, bypass_write_fence=True)
    entered = asyncio.Event()

    async def paused_reload(*args, **kwargs):
        entered.set()
        await asyncio.Future()

    socket = SimpleNamespace(send_text=AsyncMock())
    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", initial)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {initial: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud, "notify_memory_server_reload", paused_reload)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)

    deletion = asyncio.create_task(crud._delete_synced_character(uid, AsyncMock()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        deletion.cancel()
        with pytest.raises(asyncio.CancelledError):
            await deletion

    stored = cm.load_characters()
    assert stored["当前猫娘"] == "B" and "." not in stored["猫娘"]
    if initial == "B":
        socket.send_text.assert_not_awaited()
        assert crud._catgirl_switch_revision == 71
    else:
        socket.send_text.assert_awaited_once()
        frame = json.loads(socket.send_text.await_args.args[0])
        assert (frame["old_catgirl"], frame["new_catgirl"]) == (".", "B")
        assert frame["switch_revision"] == crud._catgirl_switch_revision > 71


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("maintenance", [False, True])
@pytest.mark.parametrize("create_fallback", [False, True])
async def test_synced_delete_keeps_finalize_failure_fallback_provisional_during_rollback_cleanup(tmp_path, monkeypatch, maintenance, create_fallback):
    from main_routers.characters_router import crud
    from utils.cloudsave_runtime import MaintenanceModeError
    from utils.config_manager import get_character_uid

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "a" * 32
    name, other = "RollbackPrimary", "RollbackSpare"
    chars = cm.load_characters()
    chars["当前猫娘"] = name
    chars["猫娘"] = {name: {"昵称": "A", "_reserved": {"character_uid": uid}}}
    if not create_fallback:
        chars["猫娘"][other] = {"昵称": "B"}
    cm.save_characters(chars, bypass_write_fence=True)
    recent = cm.memory_dir / name / "recent.json"
    recent.parent.mkdir(parents=True, exist_ok=True)
    recent.write_text("[]", encoding="utf-8")
    socket = SimpleNamespace(send_text=AsyncMock())
    provisional = {}
    entered_cleanup, release_cleanup = asyncio.Event(), asyncio.Event()

    def fail_finalize(_result):
        stored = cm.load_characters()
        assert name not in stored["猫娘"]
        assert stored["当前猫娘"] != name
        # Persisted B is still provisional until recent-delete finalization
        # succeeds; readers/order evidence remain on A.
        assert crud._catgirl_switch_revision_target == name
        provisional.update(name=stored["当前猫娘"], revision=crud._catgirl_switch_revision)
        if maintenance:
            raise MaintenanceModeError("maintenance_readonly", operation="delete", target=f"characters/{name}")
        raise OSError("recent archive finalization failed")

    async def reload_memory(*, reason, **kwargs):
        return "回滚" not in reason

    async def remove_runtime(deleted_name):
        if deleted_name != name:  # runtime cleanup for the temporary fallback
            assert deleted_name == provisional["name"]
            entered_cleanup.set()
            await release_cleanup.wait()

    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {name: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_init_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: remove_runtime)
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", reload_memory)
    monkeypatch.setattr(crud, "finalize_character_recent_delete", fail_finalize)

    async def delete():
        if maintenance:
            with pytest.raises(MaintenanceModeError):
                await crud._delete_synced_character(uid, AsyncMock())
        else:
            assert await crud._delete_synced_character(uid, AsyncMock()) is False

    deletion = asyncio.create_task(delete())
    try:
        if create_fallback:
            await asyncio.wait_for(entered_cleanup.wait(), timeout=5)
            assert set(cm.load_characters()["猫娘"]) == {name}
            # While rollback cleanup still owns the mutation lock, stable public reads
            # intentionally wait. Verify transaction publication directly instead:
            # the provisional fallback never becomes the public revision target.
            assert crud._catgirl_switch_revision_target == name
            assert crud._catgirl_switch_revision == provisional["revision"]
    finally:
        release_cleanup.set()
        await asyncio.wait_for(deletion, timeout=5)

    restored = cm.load_characters()
    assert restored["当前猫娘"] == name and get_character_uid(restored["猫娘"][name]) == uid
    socket.send_text.assert_not_awaited()
    current = json.loads((await crud.get_current_catgirl()).body)
    assert current == {
        "current_catgirl": name,
        "switch_revision": provisional["revision"],
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_synced_delete_cancel_during_successful_finalize_publishes_fallback_before_cancel(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "a" * 32
    name, fallback = "FinalizeCancelPrimary", "FinalizeCancelSpare"
    chars = cm.load_characters()
    chars["当前猫娘"] = name
    chars["猫娘"] = {
        name: {"昵称": "A", "_reserved": {"character_uid": uid}},
        fallback: {"昵称": "B"},
    }
    cm.save_characters(chars, bypass_write_fence=True)
    recent = cm.memory_dir / name / "recent.json"
    recent.parent.mkdir(parents=True, exist_ok=True)
    recent.write_text("[]", encoding="utf-8")

    socket = SimpleNamespace(send_text=AsyncMock())
    loop = asyncio.get_running_loop()
    finalize_entered = asyncio.Event()
    release_finalize = threading.Event()

    def finalize_success(_result):
        loop.call_soon_threadsafe(finalize_entered.set)
        if not release_finalize.wait(8):
            raise TimeoutError("test release of finalize")
        return None

    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {name: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "finalize_character_recent_delete", finalize_success)

    deletion = asyncio.create_task(crud._delete_synced_character(uid, AsyncMock()))
    try:
        await asyncio.wait_for(finalize_entered.wait(), timeout=5)
        # The persisted fallback is still provisional while finalization is in flight.
        assert cm.load_characters()["当前猫娘"] == fallback
        assert crud._catgirl_switch_revision_target == name
        socket.send_text.assert_not_awaited()

        deletion.cancel()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(deletion), timeout=1)
        release_finalize.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(deletion, timeout=5)
    finally:
        release_finalize.set()
        if not deletion.done():
            deletion.cancel()
        try:
            await deletion
        except asyncio.CancelledError:
            pass

    stored = cm.load_characters()
    assert stored["当前猫娘"] == fallback
    assert name not in stored["猫娘"]
    socket.send_text.assert_awaited_once()
    frame = json.loads(socket.send_text.await_args.args[0])
    assert list(frame) == ["type", "old_catgirl", "new_catgirl", "switch_revision"]
    assert frame["type"] == "catgirl_switched"
    assert (frame["old_catgirl"], frame["new_catgirl"]) == (name, fallback)
    assert frame["switch_revision"] == crud._catgirl_switch_revision > 71
    assert crud._catgirl_switch_revision_target == fallback
    current = json.loads((await crud.get_current_catgirl()).body)
    assert current == {"current_catgirl": fallback, "switch_revision": frame["switch_revision"]}



@pytest.mark.unit
@pytest.mark.asyncio
async def test_coroutine_outcome_retains_caller_cancel_when_inner_operation_fails(monkeypatch):
    from main_routers.characters_router import crud

    entered = asyncio.Event()
    release = asyncio.Event()

    async def fail_after_cancel():
        entered.set()
        await release.wait()
        raise OSError("authoritative read failed")

    task = asyncio.create_task(
        crud._await_coroutine_outcome_to_completion(fail_after_cancel())
    )
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    release.set()

    result, error, caller_cancelled = await asyncio.wait_for(task, timeout=5)
    assert result is None
    assert isinstance(error, OSError)
    assert str(error) == "authoritative read failed"
    assert caller_cancelled is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_synced_delete_cancel_during_committed_notification_finishes_send_then_propagates(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "d" * 32
    name, fallback = "NotifyCancelPrimary", "NotifyCancelSpare"
    chars = cm.load_characters()
    chars["当前猫娘"] = name
    chars["猫娘"] = {
        name: {"昵称": "A", "_reserved": {"character_uid": uid}},
        fallback: {"昵称": "B"},
    }
    cm.save_characters(chars, bypass_write_fence=True)
    recent = cm.memory_dir / name / "recent.json"
    recent.parent.mkdir(parents=True, exist_ok=True)
    recent.write_text("[]", encoding="utf-8")

    notify_entered = asyncio.Event()
    release_notify = asyncio.Event()
    sent_frames = []

    async def slow_send(frame):
        notify_entered.set()
        await release_notify.wait()
        sent_frames.append(json.loads(frame))

    socket = SimpleNamespace(send_text=slow_send)
    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {name: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=True))

    deletion = asyncio.create_task(crud._delete_synced_character(uid, AsyncMock()))
    await asyncio.wait_for(notify_entered.wait(), timeout=5)
    deletion.cancel()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(deletion), timeout=0.1)

    release_notify.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(deletion, timeout=5)

    stored = cm.load_characters()
    assert stored["当前猫娘"] == fallback
    assert name not in stored["猫娘"]
    assert len(sent_frames) == 1
    frame = sent_frames[0]
    assert (frame["old_catgirl"], frame["new_catgirl"]) == (name, fallback)
    assert frame["switch_revision"] == crud._catgirl_switch_revision > 71
    assert crud._catgirl_switch_revision_target == fallback


@pytest.mark.unit
@pytest.mark.asyncio
async def test_current_rename_cancel_after_finalize_notifies_all_pages_before_propagating(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    old_socket = SimpleNamespace(send_text=AsyncMock())
    watcher_socket = SimpleNamespace(send_text=AsyncMock())
    reconnected_watcher_socket = SimpleNamespace(send_text=AsyncMock())
    old_manager = SimpleNamespace(websocket=old_socket, is_active=False, session=None)
    watcher_manager = SimpleNamespace(websocket=watcher_socket, is_active=False, session=None)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state=_make_role_state_for_test({"Old": old_manager, "Watcher": watcher_manager}),
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        from main_routers.characters_router import crud
        crud = reload_module("main_routers.characters_router.crud")

        chars = cm.load_characters()
        chars.setdefault("猫娘", {})["Old"] = {
            "昵称": "Old",
            "_reserved": {"character_id": "character_" + "8" * 32},
        }
        chars["猫娘"]["Watcher"] = {
            "昵称": "Watcher",
            "_reserved": {"character_id": "character_" + "9" * 32},
        }
        chars["当前猫娘"] = "Old"
        cm.save_characters(chars, bypass_write_fence=True)
        recent = Path(cm.memory_dir) / "Old" / "recent.json"
        recent.parent.mkdir(parents=True, exist_ok=True)
        recent.write_text("[]", encoding="utf-8")

        monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
        monkeypatch.setattr(crud, "_catgirl_switch_revision_target", "Old")
        finalize_entered = asyncio.Event()
        release_finalize = threading.Event()
        loop = asyncio.get_running_loop()

        def finalize_success(_result):
            loop.call_soon_threadsafe(finalize_entered.set)
            if not release_finalize.wait(8):
                raise TimeoutError("release rename finalize")
            return None

        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
            patch.object(crud, "finalize_character_recent_rename", side_effect=finalize_success),
        ):
            rename = asyncio.create_task(
                crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
            )
            await asyncio.wait_for(finalize_entered.wait(), timeout=5)
            # The notification code must retain sockets captured before the
            # rename and also discover a manager socket replaced during finalize.
            watcher_manager.websocket = reconnected_watcher_socket
            rename.cancel()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(rename), timeout=0.1)
            release_finalize.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(rename, timeout=5)

        stored = cm.load_characters()
        assert stored["当前猫娘"] == "New"
        assert "New" in stored["猫娘"] and "Old" not in stored["猫娘"]
        assert crud._catgirl_switch_revision_target == "New"
        assert crud._catgirl_switch_revision > 71
        for socket in (old_socket, watcher_socket, reconnected_watcher_socket):
            socket.send_text.assert_awaited_once()
            frame = json.loads(socket.send_text.await_args.args[0])
            assert list(frame) == ["type", "new_catgirl", "old_catgirl", "switch_revision"]
            assert frame["type"] == "catgirl_switched"
            assert (frame["old_catgirl"], frame["new_catgirl"]) == ("Old", "New")
            assert frame["switch_revision"] == crud._catgirl_switch_revision


@pytest.mark.unit
@pytest.mark.asyncio
async def test_synced_delete_cancel_during_restore_finishes_restore_then_propagates(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "e" * 32
    name, fallback = "RestoreCancelPrimary", "RestoreCancelSpare"
    chars = cm.load_characters()
    chars["当前猫娘"] = name
    chars["猫娘"] = {
        name: {"昵称": "A", "_reserved": {"character_uid": uid}},
        fallback: {"昵称": "B"},
    }
    cm.save_characters(chars, bypass_write_fence=True)

    original_save = cm.asave_characters
    restore_entered = asyncio.Event()
    release_restore = asyncio.Event()
    save_calls = 0

    async def controlled_save(payload):
        nonlocal save_calls
        save_calls += 1
        if save_calls == 2:
            restore_entered.set()
            await release_restore.wait()
        return await original_save(payload)

    socket = SimpleNamespace(send_text=AsyncMock())
    monkeypatch.setattr(cm, "asave_characters", controlled_save)
    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {name: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)
    monkeypatch.setattr(crud, "_delete_catgirl_by_name_serialized", AsyncMock(return_value={"success": False}))

    deletion = asyncio.create_task(crud._delete_synced_character(uid, AsyncMock()))
    await asyncio.wait_for(restore_entered.wait(), timeout=5)
    deletion.cancel()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(deletion), timeout=0.1)

    release_restore.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(deletion, timeout=5)

    stored = cm.load_characters()
    assert stored["当前猫娘"] == name
    assert name in stored["猫娘"]
    assert crud._catgirl_switch_revision_target == name
    socket.send_text.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_current_rename_notifies_page_that_connects_during_finalize_when_none_were_connected(tmp_path, monkeypatch):
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    old_manager = SimpleNamespace(websocket=None, is_active=False, session=None)
    watcher_manager = SimpleNamespace(websocket=None, is_active=False, session=None)
    late_socket = SimpleNamespace(send_text=AsyncMock())

    async def _noop(*_args, **_kwargs):
        return None

    with patch('utils.config_manager._config_manager', cm):
        init_shared_state(
            role_state=_make_role_state_for_test({'Old': old_manager, 'Watcher': watcher_manager}),
            steamworks=None, templates=None, config_manager=cm,
            initialize_character_data=_noop, switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop, remove_one_catgirl=_noop,
        )
        from main_routers.characters_router import crud
        crud = reload_module('main_routers.characters_router.crud')

        chars = cm.load_characters()
        chars.setdefault('猫娘', {})['Old'] = {
            '昵称': 'Old', '_reserved': {'character_id': 'character_' + 'a' * 32},
        }
        chars['猫娘']['Watcher'] = {
            '昵称': 'Watcher', '_reserved': {'character_id': 'character_' + 'b' * 32},
        }
        chars['当前猫娘'] = 'Old'
        cm.save_characters(chars, bypass_write_fence=True)
        recent = Path(cm.memory_dir) / 'Old' / 'recent.json'
        recent.parent.mkdir(parents=True, exist_ok=True)
        recent.write_text('[]', encoding='utf-8')

        monkeypatch.setattr(crud, '_catgirl_switch_revision', 71)
        monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'Old')
        finalize_entered = asyncio.Event()
        release_finalize = threading.Event()
        loop = asyncio.get_running_loop()

        def finalize_success(_result):
            loop.call_soon_threadsafe(finalize_entered.set)
            if not release_finalize.wait(8):
                raise TimeoutError('release rename finalize')
            return None

        with (
            patch.object(crud, 'release_memory_server_character', AsyncMock(return_value=True)),
            patch.object(crud, 'notify_memory_server_reload', AsyncMock(return_value=True)),
            patch.object(crud, 'finalize_character_recent_rename', side_effect=finalize_success),
        ):
            rename = asyncio.create_task(
                crud.rename_catgirl('Old', _DummyRequest({'new_name': 'New'}))
            )
            await asyncio.wait_for(finalize_entered.wait(), timeout=5)
            watcher_manager.websocket = late_socket
            release_finalize.set()
            response = await asyncio.wait_for(rename, timeout=5)

        assert response['success'] is True
        late_socket.send_text.assert_awaited_once()
        frame = json.loads(late_socket.send_text.await_args.args[0])
        assert (frame['old_catgirl'], frame['new_catgirl']) == ('Old', 'New')
        assert frame['switch_revision'] == crud._catgirl_switch_revision > 71


@pytest.mark.unit
@pytest.mark.asyncio
async def test_synced_delete_publishes_surviving_authority_when_inner_config_restore_fails(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    uid = "a" * 32
    name, fallback = "RollbackLostPrimary", "RollbackLostSpare"
    chars = cm.load_characters()
    chars["当前猫娘"] = name
    chars["猫娘"] = {
        name: {"昵称": "A", "_reserved": {"character_uid": uid}},
        fallback: {"昵称": "B"},
    }
    cm.save_characters(chars, bypass_write_fence=True)
    recent = cm.memory_dir / name / "recent.json"
    recent.parent.mkdir(parents=True, exist_ok=True)
    recent.write_text("[]", encoding="utf-8")

    socket = SimpleNamespace(send_text=AsyncMock())
    rollback = AsyncMock(return_value="characters restore failed: disk full")
    monkeypatch.setattr(crud, "character_config_mutation_lock", asyncio.Lock())
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 71)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {name: SimpleNamespace(websocket=socket)})
    monkeypatch.setattr(crud, "get_switch_current_catgirl_fast", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "force_disable_agent_for_character_switch", AsyncMock())
    monkeypatch.setattr(crud, "is_character_lifecycle_locked", lambda _: False)
    monkeypatch.setattr(crud._chat_sync_host, "conversation_busy", lambda _: False)
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", AsyncMock(return_value=False))
    monkeypatch.setattr(crud, "_rollback_character_operation", rollback)

    assert await crud._delete_synced_character(uid, AsyncMock()) is False

    stored = cm.load_characters()
    assert stored["当前猫娘"] == fallback
    assert name not in stored["猫娘"]
    rollback.assert_awaited_once()
    socket.send_text.assert_awaited_once()
    frame = json.loads(socket.send_text.await_args.args[0])
    assert (frame["old_catgirl"], frame["new_catgirl"]) == (name, fallback)
    assert frame["switch_revision"] == crud._catgirl_switch_revision > 71
    assert crud._catgirl_switch_revision_target == fallback
    current = json.loads((await crud.get_current_catgirl()).body)
    assert current == {"current_catgirl": fallback, "switch_revision": frame["switch_revision"]}


@pytest.mark.unit
def test_resolve_live2d_model_binding_keeps_manual_external_url_without_catalog_rebind():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")

            with patch.object(
                importlib.import_module('main_routers.characters_router.live2d_models'),
                "find_models",
                side_effect=AssertionError("manual_external should skip local model lookup"),
            ):
                model_ref = "https://example.com/live2d/neko/neko.model3.json"
                model_path, source_id, source = importlib.import_module('main_routers.characters_router.live2d_models')._resolve_live2d_model_binding(model_ref)

            assert model_path == model_ref
            assert source == "manual_external"
            assert source_id == ""


@pytest.mark.unit
def test_character_memory_regression_fixture_isolates_project_memory_dir(tmp_path):
    cm = _make_config_manager(tmp_path)

    assert cm.project_memory_dir == tmp_path / "memory" / "store"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_update_catgirl_l2d_marks_builtin_live2d_as_builtin():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters = cm.load_characters()
            characters["当前猫娘"] = "测试内置模型"
            characters["猫娘"]["测试内置模型"] = json.loads(
                json.dumps(characters["猫娘"][next(iter(characters["猫娘"]))], ensure_ascii=False)
            )
            cm.save_characters(characters, bypass_write_fence=True)

            with patch.object(
                importlib.import_module('main_routers.characters_router.live2d_models'),
                "find_models",
                return_value=[
                    {
                        "name": "mao_pro",
                        "path": "/static/mao_pro/mao_pro.model3.json",
                        "source": "static",
                    }
                ],
            ):
                response = await importlib.import_module('main_routers.characters_router.live2d_models').update_catgirl_l2d(
                    "测试内置模型",
                    _DummyRequest({"live2d": "mao_pro", "model_type": "live2d"}),
                )

            assert response.status_code == 200

            from utils.config_manager import get_reserved

            payload = cm.load_characters()["猫娘"]["测试内置模型"]
            assert get_reserved(payload, "avatar", "live2d", "model_path", default="") == "mao_pro/mao_pro.model3.json"
            assert get_reserved(payload, "avatar", "asset_source", default="") == "builtin"
            assert get_reserved(payload, "avatar", "asset_source_id", default="") == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_rollback_reports_notify_reload_false_as_failure():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            characters_router_module = reload_module("main_routers.characters_router.crud")
            characters_snapshot = cm.load_characters()

            with patch.object(
                characters_router_module,
                "notify_memory_server_reload",
                AsyncMock(return_value=False),
            ):
                rollback_error = await characters_router_module._rollback_character_operation(
                    cm,
                    characters_snapshot=characters_snapshot,
                    memory_snapshot_records=[],
                    reason="unit-test rollback",
                )

        assert "notify_memory_server_reload failed: returned False" in rollback_error


@pytest.mark.unit
def test_rewrite_recent_file_character_name_does_not_rewrite_role_fields(tmp_path):
    from utils.character_memory import rewrite_recent_file_character_name

    recent_path = tmp_path / "recent.json"
    recent_path.write_text(
        json.dumps(
            [
                {
                    "role": "旧角色",
                    "speaker": "旧角色",
                    "data": {
                        "role": "旧角色",
                        "speaker": "旧角色",
                        "content": "旧角色说：你好",
                    },
                }
            ],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    assert rewrite_recent_file_character_name(recent_path, "旧角色", "新角色") is True

    payload = json.loads(recent_path.read_text(encoding="utf-8"))
    assert payload[0]["role"] == "旧角色"
    assert payload[0]["speaker"] == "新角色"
    assert payload[0]["data"]["role"] == "旧角色"
    assert payload[0]["data"]["speaker"] == "新角色"
    assert payload[0]["data"]["content"].startswith("新角色说：")


@pytest.mark.unit
def test_move_path_raises_when_target_file_exists(tmp_path):
    from utils.character_memory import _move_path

    source_path = tmp_path / "source.json"
    target_path = tmp_path / "target.json"
    source_path.write_text("source", encoding="utf-8")
    target_path.write_text("target", encoding="utf-8")

    with pytest.raises(FileExistsError):
        _move_path(source_path, target_path)

    assert source_path.is_file()
    assert target_path.is_file()


@pytest.mark.unit
def test_timeindexed_dispose_engine_also_clears_sql_chat_engine_cache(monkeypatch):
    from memory.timeindex import TimeIndexedMemory
    from utils.llm_client import SQLChatMessageHistory

    class _DummyEngine:
        def __init__(self):
            self.dispose_calls = 0

        def dispose(self):
            self.dispose_calls += 1

    primary_engine = _DummyEngine()
    cached_engine = _DummyEngine()
    normalized_path = os.path.abspath("D:/tmp/test-time-indexed.db").replace("\\", "/")
    connection_string = f"sqlite:///{normalized_path}"

    original_cache = dict(SQLChatMessageHistory._engine_cache)
    try:
        monkeypatch.setitem(SQLChatMessageHistory._engine_cache, connection_string, cached_engine)

        fake_config_manager = SimpleNamespace(
            get_character_data=lambda: ({}, {}, {}, {}, {}, {}, {}, {}, {}),
        )
        monkeypatch.setattr("memory.timeindex.get_config_manager", lambda: fake_config_manager)

        manager = TimeIndexedMemory(recent_history_manager=None)
        manager.engines = {"测试角色": primary_engine}
        manager.db_paths = {"测试角色": "D:/tmp/test-time-indexed.db"}

        released = manager.dispose_engine("测试角色")

        assert released is True
        assert primary_engine.dispose_calls == 1
        assert cached_engine.dispose_calls == 1
        assert "测试角色" not in manager.engines
        assert "测试角色" not in manager.db_paths
        assert connection_string not in SQLChatMessageHistory._engine_cache
        assert manager.dispose_engine("不存在角色") is False
    finally:
        SQLChatMessageHistory._engine_cache.clear()
        SQLChatMessageHistory._engine_cache.update(original_cache)


@pytest.mark.unit
def test_timeindexed_engine_admission_fence_prevents_lazy_recreation(monkeypatch):
    from memory.timeindex import CharacterEngineAdmissionError, TimeIndexedMemory

    manager = TimeIndexedMemory(
        recent_history_manager=None,
        engine_admission_check=lambda _name: False,
    )
    monkeypatch.setattr(
        manager,
        "_resolve_expected_db_path",
        lambda *_args, **_kwargs: pytest.fail(
            "fenced identity must not resolve or create storage"
        ),
    )

    with pytest.raises(CharacterEngineAdmissionError):
        manager._ensure_engine_exists("正在删除角色")
    with pytest.raises(CharacterEngineAdmissionError):
        manager._ensure_engine_exists("正在删除角色", readonly=True)
    with pytest.raises(CharacterEngineAdmissionError):
        manager.retrieve_original_by_timeframe("正在删除角色", None, None)


@pytest.mark.unit
def test_timeindexed_engine_init_failure_disposes_engine_and_clears_temp_cache(monkeypatch, tmp_path):
    from memory.timeindex import TimeIndexedMemory
    from utils.llm_client import SQLChatMessageHistory

    class _DummyEngine:
        def __init__(self):
            self.dispose_calls = 0

        def dispose(self):
            self.dispose_calls += 1

    created_engine = _DummyEngine()
    cached_engine = _DummyEngine()
    db_path = (tmp_path / "time_indexed.db").resolve()
    connection_string = f"sqlite:///{db_path.as_posix()}"

    original_cache = dict(SQLChatMessageHistory._engine_cache)
    try:
        fake_config_manager = SimpleNamespace(
            get_character_data=lambda: ({}, {}, {}, {}, {}, {}, {}, {}, {}),
        )
        monkeypatch.setattr("memory.timeindex.get_config_manager", lambda: fake_config_manager)
        monkeypatch.setattr("memory.timeindex.create_engine", lambda _connection_string: created_engine)

        manager = TimeIndexedMemory(recent_history_manager=None)
        monkeypatch.setattr(manager, "_assert_timeindex_writable", lambda _lanlan_name: None)

        def _explode_after_cache(_engine, _connection_string, _lanlan_name):
            SQLChatMessageHistory._engine_cache[_connection_string] = cached_engine
            raise RuntimeError("force init failure")

        monkeypatch.setattr(manager, "_ensure_tables_exist_with", _explode_after_cache)

        assert manager._ensure_engine_exists("测试角色", db_path=str(db_path), readonly=False) is False
        assert created_engine.dispose_calls == 1
        assert cached_engine.dispose_calls == 1
        assert connection_string not in SQLChatMessageHistory._engine_cache
        assert "测试角色" not in manager.engines
        assert "测试角色" not in manager.db_paths
    finally:
        SQLChatMessageHistory._engine_cache.clear()
        SQLChatMessageHistory._engine_cache.update(original_cache)


@pytest.mark.unit
def test_timeindexed_readonly_open_still_runs_writable_bootstrap_on_first_write(monkeypatch, tmp_path):
    from memory.timeindex import TimeIndexedMemory

    class _DummyEngine:
        def __init__(self, name):
            self.name = name
            self.dispose_calls = 0

        def dispose(self):
            self.dispose_calls += 1

    db_path = (tmp_path / "time_indexed.db").resolve()
    db_path.write_text("", encoding="utf-8")
    readonly_engine = _DummyEngine("readonly")
    writable_engine = _DummyEngine("writable")
    created_engines = [readonly_engine, writable_engine]
    ensure_calls = []
    migrate_calls = []

    fake_config_manager = SimpleNamespace(
        get_character_data=lambda: ({}, {}, {}, {}, {}, {}, {}, {}, {}),
    )
    monkeypatch.setattr("memory.timeindex.get_config_manager", lambda: fake_config_manager)
    monkeypatch.setattr("memory.timeindex.create_engine", lambda _connection_string: created_engines.pop(0))

    manager = TimeIndexedMemory(recent_history_manager=None)
    monkeypatch.setattr(manager, "_assert_timeindex_writable", lambda _lanlan_name: None)
    monkeypatch.setattr(
        manager,
        "_ensure_tables_exist_with",
        lambda _engine, _connection_string, _lanlan_name: ensure_calls.append((_lanlan_name, _engine)),
    )
    monkeypatch.setattr(
        manager,
        "_check_and_migrate_schema",
        lambda _engine, _lanlan_name: migrate_calls.append((_lanlan_name, _engine)),
    )

    assert manager._ensure_engine_exists("测试角色", db_path=str(db_path), readonly=True) is True
    assert ensure_calls == []
    assert migrate_calls == []
    assert manager.engines["测试角色"] is readonly_engine
    assert manager._engine_readonly_flags["测试角色"] is True

    assert manager._ensure_engine_exists("测试角色", db_path=str(db_path), readonly=False) is True
    assert ensure_calls == [("测试角色", writable_engine)]
    assert migrate_calls == [("测试角色", writable_engine)]
    assert readonly_engine.dispose_calls == 1
    assert manager.engines["测试角色"] is writable_engine
    assert manager._engine_readonly_flags["测试角色"] is False

    assert manager._ensure_engine_exists("测试角色", db_path=str(db_path), readonly=False) is True
    assert ensure_calls == [("测试角色", writable_engine)]
    assert migrate_calls == [("测试角色", writable_engine)]


def test_timeindexed_dispose_and_rebuild_when_memory_dir_drifts(monkeypatch, tmp_path):
    """``TimeIndexedMemory.db_paths`` is a per-character path cache. A cache hit
    short-circuits without rechecking current ``memory_dir``. Rarely, ``/reload``
    rewrites underlying ``storage_policy``, or a test monkeypatches memory_dir,
    causing the cached path to diverge. The old SQLAlchemy engine stays on the old file,
    receiving all new data. ``/process`` additionally swallows SQL errors through
    ``except Exception``, making the database appear unchanged (disrupting time perception).

    Verify that ``_ensure_engine_exists`` detects cached/expected drift,
    disposes the old engine, and rebuilds using the expected path.
    """  # noqa: DOCSTRING_CJK
    from memory.timeindex import TimeIndexedMemory

    class _DummyEngine:
        def __init__(self, name):
            self.name = name
            self.dispose_calls = 0

        def dispose(self):
            self.dispose_calls += 1

    old_db_path = (tmp_path / "old" / "测试角色" / "time_indexed.db").resolve()
    old_db_path.parent.mkdir(parents=True, exist_ok=True)
    old_db_path.write_text("", encoding="utf-8")
    new_db_path = (tmp_path / "new" / "测试角色" / "time_indexed.db").resolve()
    new_db_path.parent.mkdir(parents=True, exist_ok=True)
    new_db_path.write_text("", encoding="utf-8")

    old_engine = _DummyEngine("old")
    new_engine = _DummyEngine("new")
    created_engines = [old_engine, new_engine]
    ensure_calls: list = []
    migrate_calls: list = []

    # Controlled time_store: return old first, then new, simulating memory_dir drift.
    current_time_store = {"测试角色": str(old_db_path)}

    def _fake_character_data():
        return ({}, {}, {}, {}, {}, {}, dict(current_time_store), {}, {})

    fake_config_manager = SimpleNamespace(get_character_data=_fake_character_data)
    monkeypatch.setattr("memory.timeindex.get_config_manager", lambda: fake_config_manager)
    monkeypatch.setattr(
        "memory.timeindex.create_engine",
        lambda _connection_string: created_engines.pop(0),
    )

    manager = TimeIndexedMemory(recent_history_manager=None)
    monkeypatch.setattr(manager, "_assert_timeindex_writable", lambda _lanlan_name: None)
    monkeypatch.setattr(
        manager,
        "_ensure_tables_exist_with",
        lambda _engine, _connection_string, _lanlan_name: ensure_calls.append((_lanlan_name, _engine)),
    )
    monkeypatch.setattr(
        manager,
        "_check_and_migrate_schema",
        lambda _engine, _lanlan_name: migrate_calls.append((_lanlan_name, _engine)),
    )

    # First initialization resolves old_db_path through time_store and caches the engine.
    assert manager._ensure_engine_exists("测试角色") is True
    assert manager.engines["测试角色"] is old_engine
    assert os.path.normcase(str(manager.db_paths["测试角色"])) == os.path.normcase(str(old_db_path))
    assert old_engine.dispose_calls == 0

    # Simulate memory_dir drift: time_store now points to new_db_path.
    current_time_store["测试角色"] = str(new_db_path)

    # Second _ensure_engine_exists: cache hit but expected changed; dispose and rebuild.
    assert manager._ensure_engine_exists("测试角色") is True
    assert old_engine.dispose_calls == 1
    assert manager.engines["测试角色"] is new_engine
    assert os.path.normcase(str(manager.db_paths["测试角色"])) == os.path.normcase(str(new_db_path))
    # New engine performs full writable initialization (ensuring the new file has its schema).
    assert ensure_calls[-1] == ("测试角色", new_engine)
    assert migrate_calls[-1] == ("测试角色", new_engine)


def test_timeindexed_short_circuits_when_memory_dir_unchanged(monkeypatch, tmp_path):
    """Symmetric case: drift detection must not disturb matching cached/expected paths; a cache hit
    still short-circuits without rebuilding the engine.
    """  # noqa: DOCSTRING_CJK
    from memory.timeindex import TimeIndexedMemory

    class _DummyEngine:
        def __init__(self):
            self.dispose_calls = 0

        def dispose(self):
            self.dispose_calls += 1

    db_path = (tmp_path / "测试角色" / "time_indexed.db").resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_text("", encoding="utf-8")

    engine = _DummyEngine()
    created_engines = [engine]
    create_calls: list = []
    ensure_calls: list = []
    migrate_calls: list = []

    fake_config_manager = SimpleNamespace(
        get_character_data=lambda: ({}, {}, {}, {}, {}, {}, {"测试角色": str(db_path)}, {}, {}),
    )
    monkeypatch.setattr("memory.timeindex.get_config_manager", lambda: fake_config_manager)

    def _fake_create_engine(connection_string):
        create_calls.append(connection_string)
        return created_engines.pop(0)

    monkeypatch.setattr("memory.timeindex.create_engine", _fake_create_engine)

    manager = TimeIndexedMemory(recent_history_manager=None)
    monkeypatch.setattr(manager, "_assert_timeindex_writable", lambda _lanlan_name: None)
    monkeypatch.setattr(
        manager,
        "_ensure_tables_exist_with",
        lambda _engine, _connection_string, _lanlan_name: ensure_calls.append(_lanlan_name),
    )
    monkeypatch.setattr(
        manager,
        "_check_and_migrate_schema",
        lambda _engine, _lanlan_name: migrate_calls.append(_lanlan_name),
    )

    assert manager._ensure_engine_exists("测试角色") is True
    assert manager._ensure_engine_exists("测试角色") is True
    assert manager._ensure_engine_exists("测试角色") is True
    # Only the first call creates and bootstraps the engine; later calls short-circuit.
    assert len(create_calls) == 1
    assert ensure_calls == ["测试角色"]
    assert migrate_calls == ["测试角色"]
    assert engine.dispose_calls == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publishing_an_identity_lifts_sidecar_retirement(tmp_path):
    """Creating a character is the explicit "this identity is live" event.

    A name deleted earlier in the process stays retired, and a freshly created
    profile has no memory/<name>/ yet -- so without this lift the sidecar writers
    would drop its startup greeting and early proactive decisions instead of
    creating the directory, and they would stay dropped until some unrelated
    memory writer happened to make the directory.
    """
    from utils.character_memory import (
        asave_characters_with_recent_activation,
        retire_character_runtime_caches,
    )

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        async def asave_characters(self, _characters):
            return None

    config = _Config()
    with _isolated_sidecar_stores(tmp_path) as stores:
        retire_character_runtime_caches("Reborn")
        assert all("Reborn" in store._retired for store in stores)

        await asave_characters_with_recent_activation(
            config, {"猫娘": {"Reborn": {}}}, "Reborn",
        )

        assert all("Reborn" not in store._retired for store in stores), (
            "publishing an identity must reactivate its sidecar storage"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_rolled_back_delete_reactivates_the_sidecar_stores(tmp_path):
    """A restored character is live again, so its retirement must be lifted.

    The delete path retires the name in every sidecar store BEFORE removing
    anything. If the operation then rolls back -- a failed memory-server reload,
    a cancellation, maintenance mode -- the files and characters.json come back
    through save_characters, which never reaches the activation helper that
    lifts retirement. A character that had no memory directory yet would then
    keep dropping its startup greeting and anti-repeat decisions, because a
    retired name is refused the lazy directory creation every sibling writer
    gets.
    """
    from main_routers.characters_router import crud
    from utils.character_memory import retire_character_runtime_caches

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        def save_characters(self, _characters, **_kwargs):
            return None

        def save_character_tombstones_state(self, _state):
            return None

    with _isolated_sidecar_stores(tmp_path) as stores:
        retire_character_runtime_caches("Restored")
        assert all("Restored" in store._retired for store in stores)

        with (
            patch.object(crud, "get_initialize_character_data",
                         return_value=AsyncMock()),
            patch.object(crud, "notify_memory_server_reload",
                         AsyncMock(return_value=True)),
        ):
            errors = await crud._rollback_character_operation(
                _Config(),
                characters_snapshot={"猫娘": {"Restored": {}}},
                memory_snapshot_records=[],
                restored_live_character_names=("Restored",),
                reason="test rollback",
            )

        assert errors == "", errors
        assert all("Restored" not in store._retired for store in stores), (
            "a rolled-back delete left the live character retired"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_failed_restore_leaves_the_character_retired(tmp_path):
    """The lift is scoped to a restore that actually succeeded.

    If characters.json could not be put back, the name is NOT live again --
    lifting retirement there would let a decision staged mid-delete recreate the
    directory that was just removed, which is the orphan the retirement exists
    to prevent.
    """
    from main_routers.characters_router import crud
    from utils.character_memory import retire_character_runtime_caches

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        def save_characters(self, _characters, **_kwargs):
            raise OSError("disk full")

        def save_character_tombstones_state(self, _state):
            return None

    with _isolated_sidecar_stores(tmp_path) as stores:
        retire_character_runtime_caches("Doomed")

        with (
            patch.object(crud, "get_initialize_character_data",
                         return_value=AsyncMock()),
            patch.object(crud, "notify_memory_server_reload",
                         AsyncMock(return_value=True)),
        ):
            errors = await crud._rollback_character_operation(
                _Config(),
                characters_snapshot={"猫娘": {"Doomed": {}}},
                memory_snapshot_records=[],
                restored_live_character_names=("Doomed",),
                reason="test rollback",
            )

        assert "characters restore failed" in errors
        assert all("Doomed" in store._retired for store in stores), (
            "retirement was lifted for a character that was never restored"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_rollback_before_retirement_does_not_evict(tmp_path):
    """Eviction is not a harmless no-op on a name that was never retired.

    The rollback block is shared with failures that happen before the storage
    op ran. Evicting there pops the cache AND advances the sequence fence, so a
    decision recorded while the operation was in flight is destroyed rather
    than merely delayed -- it never reaches disk and it is gone from memory.
    The route passes an EMPTY tuple until the retiring op has returned.
    """
    import memory.anti_repeat_effects as effects_module
    from main_routers.characters_router import crud

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        def save_characters(self, _characters, **_kwargs):
            return None

        def save_character_tombstones_state(self, _state):
            return None

    previous = effects_module._GLOBAL_STORE
    try:
        store = effects_module.AntiRepeatEffectStore()
        store._config_manager = _Config()
        effects_module._GLOBAL_STORE = store
        (tmp_path / "Busy").mkdir()
        store.record_decision(
            "Busy",
            effects_module.AntiRepeatDecision(
                source="proactive",
                reasons=("bm25",),
                action="block",
                outcome="blocked_initial",
            ),
            now=1_700_000_000.0,
        )
        assert "Busy" in store._cache

        with (
            patch.object(crud, "get_initialize_character_data",
                         return_value=AsyncMock()),
            patch.object(crud, "notify_memory_server_reload",
                         AsyncMock(return_value=True)),
        ):
            await crud._rollback_character_operation(
                _Config(),
                characters_snapshot={"猫娘": {"Busy": {}}},
                memory_snapshot_records=[],
                restored_live_character_names=(),
                reason="rollback before the storage op ran",
            )

        assert "Busy" in store._cache, (
            "a rollback that retired nothing still evicted the live cache"
        )
    finally:
        effects_module._GLOBAL_STORE = previous


@pytest.mark.unit
@pytest.mark.asyncio
async def test_early_delete_failure_tells_the_rollback_nothing_was_retired(tmp_path):
    """The CALL SITE must pass an empty tuple, not just the helper honour one.

    Cancelling during the release happens before delete_character_memory_storage
    has retired anything, so the rollback must not evict: eviction pops the
    cache and advances the sequence fence, destroying a decision recorded while
    the operation was in flight.
    """
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["DeleteMe"] = {"昵称": "DeleteMe"}
        cm.save_characters(characters, bypass_write_fence=True)
        release_started = asyncio.Event()
        finish_release = asyncio.Event()
        rollback = AsyncMock(return_value="")

        async def _release(*_args, **_kwargs):
            release_started.set()
            await finish_release.wait()
            return True

        with patch.object(
            crud, "release_memory_server_character", side_effect=_release,
        ), patch.object(crud, "_rollback_character_operation", rollback):
            operation = asyncio.create_task(crud.delete_catgirl("DeleteMe"))
            await asyncio.wait_for(release_started.wait(), timeout=3)
            operation.cancel()
            await asyncio.sleep(0.05)
            finish_release.set()
            with pytest.raises(asyncio.CancelledError):
                await operation

    assert rollback.await_args.kwargs["restored_live_character_names"] == (), (
        "a rollback from before the storage op claimed a name had been retired"
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_rollback_restores_both_sides_of_the_retirement(tmp_path):
    """A rolled-back rename restores the source AND un-does the target.

    The storage op retires the source name and EVICTS the target, lifting any
    retirement an earlier delete of that same name had installed. Undoing the
    rename makes the target not-live again, so it has to go back to retired --
    otherwise a late sidecar flush recreates its directory for an identity that
    does not exist.
    """
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["OldName"] = {"昵称": "OldName"}
        cm.save_characters(characters, bypass_write_fence=True)
        rollback = AsyncMock(return_value="")

        request = SimpleNamespace(
            json=AsyncMock(return_value={"new_name": "NewName"}),
        )
        with patch.object(
            crud, "notify_memory_server_reload", AsyncMock(return_value=False),
        ), patch.object(
            crud, "release_memory_server_character", AsyncMock(return_value=True),
        ), patch.object(crud, "_rollback_character_operation", rollback):
            response = await crud.rename_catgirl("OldName", request)

    assert rollback.await_args is not None, (
        "the route never reached the rollback: %s" % getattr(response, "body", response)
    )

    kwargs = rollback.await_args.kwargs
    assert kwargs["restored_live_character_names"] == ("OldName",)
    assert kwargs["reretired_absent_character_names"] == ("NewName",), (
        "the rename target stayed live after the rename was undone"
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_the_rollback_actually_re_retires_the_absent_name(tmp_path):
    """The helper must DO the re-retirement, not merely accept the list.

    Paired with the call-site test that pins which names are passed: this one
    pins that they take effect, so the two together fail if either half is
    removed.
    """
    from main_routers.characters_router import crud

    class _Config:
        memory_dir = tmp_path
        project_memory_dir = tmp_path

        def save_characters(self, _characters, **_kwargs):
            return None

        def save_character_tombstones_state(self, _state):
            return None

    with _isolated_sidecar_stores(tmp_path) as stores:
        assert all("Gone" not in store._retired for store in stores)

        with (
            patch.object(crud, "get_initialize_character_data",
                         return_value=AsyncMock()),
            patch.object(crud, "notify_memory_server_reload",
                         AsyncMock(return_value=True)),
        ):
            await crud._rollback_character_operation(
                _Config(),
                characters_snapshot={"猫娘": {"Back": {}}},
                memory_snapshot_records=[],
                restored_live_character_names=("Back",),
                reretired_absent_character_names=("Gone",),
                reason="rename rollback",
            )

        assert all("Gone" in store._retired for store in stores), (
            "the undone rename target was left live in a sidecar store"
        )
        assert all("Back" not in store._retired for store in stores)


def _seed_source_character_registry(cm, name: str = "Source") -> None:
    cm.save_characters(
        {
            "当前猫娘": name,
            "猫娘": {name: {"_reserved": {"character_id": "character_" + "1" * 32}}},
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )


@pytest.mark.unit
def test_a_failed_rename_restores_the_cache_lifecycle(tmp_path):
    """A raise partway through must not strand either name.

    The helper retires the source and evicts the target as its first act. If a
    file move then raises, the caller never fills its rollback tuples -- it
    fills them from this function RETURNING -- so without an inverse here the
    live source stays retired (every later sidecar write dropped, since a
    retired name never creates its directory) and the absent target stays
    reactivated (a late write can recreate an identity never committed).
    """
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    _seed_source_character_registry(cm)
    with _isolated_sidecar_stores(tmp_path) as stores:
        # The target name was deleted earlier, so it is retired.
        character_memory.retire_character_runtime_caches("Target")

        def _boom(*_args, **_kwargs):
            raise OSError("cross-device move")

        with patch.object(character_memory, "activate_recent_paths", _boom):
            with pytest.raises(OSError):
                character_memory.rename_character_memory_storage(
                    cm, "Source", "Target",
                )

        assert all("Source" not in store._retired for store in stores), (
            "the live source was left retired after a failed rename"
        )
        assert all("Target" in store._retired for store in stores), (
            "the uncommitted target was left reactivated after a failed rename"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_raising_delete_still_tells_the_rollback_it_retired(tmp_path):
    """The storage helper retires as its first act, so a raise still retired.

    The rollback restores the files and the config entry, making the name live
    again -- and a live name left retired drops every later sidecar write. The
    route therefore has to record the retirement on the raise, not only on the
    return.
    """
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Boom"] = {"昵称": "Boom"}
        cm.save_characters(characters, bypass_write_fence=True)
        rollback = AsyncMock(return_value="")

        def _boom(*_args, **_kwargs):
            raise OSError("file in use")

        with patch.object(
            crud, "release_memory_server_character", AsyncMock(return_value=True),
        ), patch.object(
            crud, "delete_character_memory_storage", _boom,
        ), patch.object(crud, "_rollback_character_operation", rollback):
            response = await crud.delete_catgirl("Boom")

    assert rollback.await_args is not None, (
        "the route never reached the rollback: %s" % getattr(response, "body", response)
    )
    assert rollback.await_args.kwargs["restored_live_character_names"] == ("Boom",), (
        "a delete that raised after retiring told the rollback nothing was retired"
    )


@pytest.mark.unit
def test_sidecar_isolation_does_not_touch_the_process_singletons(tmp_path):
    """The helper must swap instances, not mutate the shared ones.

    Saving the module globals and restoring the same references leaves any
    ``_cache`` / ``_retired`` mutation in place, so a name another test also
    uses gets silently dropped and the suite turns order-dependent. This pins
    the property directly: what the helper yields is NOT the process singleton,
    and writing through it leaves the singleton untouched.
    """
    import memory.anti_repeat as anti_repeat_module
    import memory.anti_repeat_effects as effects_module
    import memory.startup_greeting_history as greeting_module

    outer = (
        effects_module.get_anti_repeat_effect_store(),
        anti_repeat_module.get_anti_repeat_corpus(),
        greeting_module.get_startup_greeting_history(),
    )
    outer_retired = [set(store._retired) for store in outer]
    outer_cached = [set(store._cache) for store in outer]

    with _isolated_sidecar_stores(tmp_path) as stores:
        assert all(
            inner is not shared for inner, shared in zip(stores, outer)
        ), "the helper handed back the process singletons"
        for store in stores:
            store._retired.add("PollutionCanary")
            store._cache["PollutionCanary"] = {}

    assert [set(store._retired) for store in outer] == outer_retired
    assert [set(store._cache) for store in outer] == outer_cached
    assert effects_module._GLOBAL_STORE is outer[0]
    assert anti_repeat_module._GLOBAL_CORPUS is outer[1]
    assert greeting_module._GLOBAL_HISTORY is outer[2]


def test_every_selectable_legacy_root_file_is_also_migrated(tmp_path):
    """A name the panel offers has to have its history moved where readers look.

    Every reader looks in ``memory/<name>/``, and the startup migration is
    the only thing that puts a pre-layout file there. Its map was a second
    copy that had fallen three entries behind the rename path's -- the
    dotted database and both archive files -- so those characters kept a
    history nothing could reach.

    Driven off the DECODER's patterns rather than the migration map, so a
    name the decoder recognises but the migration cannot move fails here.
    Each runs in its own root because two of the patterns share a
    destination. The unconfigured arm is the one that used to be skipped.
    """
    import memory as memory_pkg
    from memory import (
        _LEGACY_ROOT_ENTRY_PATTERNS,
        _legacy_root_entry_owner as legacy_root_entry_owner,
    )

    # Directories are not decoded at all -- see
    # ``test_the_migration_never_moves_a_directory`` -- so the pattern
    # table is already files only.
    file_patterns = list(_LEGACY_ROOT_ENTRY_PATTERNS)
    assert file_patterns, "no selectable file patterns -- the test is inert"

    for index, pattern in enumerate(file_patterns):
        root = tmp_path / f"root{index}"
        root.mkdir()
        legacy = root / pattern.replace("{name}", "Carol")
        legacy.write_text("legacy", encoding="utf-8")

        assert legacy_root_entry_owner(legacy.name) == "Carol", (
            f"the selector does not decode {legacy.name} -- this pattern is "
            "not actually offerable, so the loop is testing the wrong thing"
        )

        # EMPTY names: an owner absent from characters.json is exactly the
        # case the migration used to skip, leaving the file flat forever.
        memory_pkg.migrate_to_character_dirs(str(root), [])

        target = memory_pkg._MIGRATION_MAP.get(pattern)
        assert target is not None, (
            f"{pattern} is offered as Carol's history but the startup "
            "migration has no rule for it"
        )
        moved = root / "Carol" / target
        assert moved.exists(), f"{pattern} was offered but never migrated"
        assert not legacy.exists(), f"{pattern} was copied, not moved"


@pytest.mark.unit
def test_a_rename_fences_the_target_against_its_deleted_identity(tmp_path):
    """A previously deleted target stays fenced until the rename publishes.

    The helper used to EVICT the target as its first act, which lifts the
    retirement left by an earlier delete. Anything still holding that name
    -- an in-flight proactive turn, a session bound to it before the delete
    -- was then free to write for the duration of the move, and both
    outcomes were bad. Its flush creates memory/<target>/, so
    _merge_directories hits its colliding-child pre-flight and raises,
    aborting the rename and stranding an orphan directory; or it stages
    first and flushes after the move, and since staging copies the WHOLE
    payload rather than a delta, the merged history is replaced by that one
    record.

    Retiring instead holds the name shut for the window -- a retired name
    never creates a directory -- and the lift moves to the end, where the
    rename has actually committed.

    The lift has to be the EVICTING one. Publication drops the cache, and
    that is what makes the next write re-read the merged file instead of
    flushing whatever was staged during the window over the top of it.
    """
    import json

    import memory.anti_repeat_effects as effects_module
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    _seed_source_character_registry(cm)
    memory_root = Path(cm.memory_dir)

    def detected(path):
        if not path.exists():
            return 0
        payload = json.loads(path.read_text(encoding="utf-8"))
        return sum(
            bucket["counters"]["detected"]
            for bucket in payload["daily_buckets"].values()
        )

    def days(path):
        """Which day buckets are on disk -- the IDENTITY of the content.

        Counting alone cannot tell the merged history from the same number
        of late writes replacing it: staging copies the whole payload, so a
        replacement can carry an identical entry count. The source records
        and the injected ones are deliberately a day apart.
        """
        if not path.exists():
            return set()
        payload = json.loads(path.read_text(encoding="utf-8"))
        return set(payload["daily_buckets"])

    with _isolated_sidecar_stores(memory_root) as (store, corpus, greeting):
        # The fixture hands the stores a SimpleNamespace carrying only
        # memory_dir, while the write path reads app_docs_dir -- and the
        # store swallows the AttributeError, so nothing reaches disk and
        # every assertion below would pass over a file that was never
        # written. Rebind to the real config manager, and prove it took.
        for sidecar in (store, corpus, greeting):
            sidecar._config_manager = cm

        decision = effects_module.AntiRepeatDecision(
            source="proactive",
            reasons=("bm25",),
            action="block",
            outcome="blocked_initial",
        )

        (memory_root / "Source").mkdir(parents=True, exist_ok=True)
        for tick in range(4):
            store.record_decision(
                "Source", decision, now=1_700_000_000.0 + tick * 60
            )
        source_file = memory_root / "Source" / "anti_repeat_effects.json"
        assert detected(source_file) == 4, (
            "the source history never reached disk, so this test would be "
            "asserting over a file that does not exist"
        )

        # The target name was deleted earlier, so it is retired and has no
        # directory of its own.
        character_memory.retire_character_runtime_caches("Target")
        assert not (memory_root / "Target").exists()

        # A turn belonging to the DELETED target identity is still running
        # and records inside the window -- after the lifecycle calls, before
        # the move.
        real_merge = character_memory._merge_directories
        fired = []

        def _record_inside_the_window(source_dir, target_dir):
            # ONCE, and before any root has been merged. There are two
            # memory roots, so this hook runs twice; letting it write on the
            # second pass would be testing something else entirely, because
            # by then the first merge has created the directory and a
            # retired name is allowed to write into one that exists. This
            # test pins the window BEFORE the directory exists, which is the
            # half retirement can cover on its own; the pass after it is
            # what the write fence covers, and
            # ``test_the_rename_fence_covers_the_whole_merge`` pins that.
            if not fired:
                fired.append(True)
                store.record_decision(
                    "Target", decision, now=1_700_100_000.0
                )
            return real_merge(source_dir, target_dir)

        with patch.object(
            character_memory, "_merge_directories", _record_inside_the_window
        ):
            result = character_memory.rename_character_memory_storage(
                cm, "Source", "Target",
            )

        assert fired, "the in-window write never happened"
        assert result["exists_after"]
        target_file = memory_root / "Target" / "anti_repeat_effects.json"
        assert detected(target_file) == 4, (
            "the renamed character lost its merged history to a write from "
            "the identity that used to own the name"
        )
        assert days(target_file) == {"2023-11-14"}, (
            "the entry COUNT survived but the content did not -- a whole-"
            "payload write replaced the merged history with its own"
        )

        # The dual, so the fix cannot pass by stranding the target retired:
        # publication lifts it, and the next write appends to the merged
        # file rather than replacing it.
        assert "Target" not in store._retired
        store.record_decision("Target", decision, now=1_700_200_000.0)
        assert detected(target_file) == 5, (
            "after publication the target either could not write at all, or "
            "flushed a stale cache over the merged file"
        )
        assert days(target_file) == {"2023-11-14", "2023-11-17"}, (
            "the post-publication write replaced the merged history rather "
            "than adding to it"
        )


@pytest.mark.unit
def test_the_rename_fence_covers_the_whole_merge(tmp_path):
    """Retirement stops short of the moment the merge creates the directory.

    A retired name may not CREATE its directory but may write into one that
    exists, so the first merge opens the door for everything after it: a
    write from the identity that used to own the name lands on the history
    just moved in, and staging copies the whole payload, so it replaces it.
    Measured before the fence: four merged entries became two.

    The injected write therefore fires on EVERY merge call, not just the
    first -- there are two memory roots, and the second one is the pass that
    used to get through.
    """
    import json

    import memory.anti_repeat_effects as effects_module
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    _seed_source_character_registry(cm)
    memory_root = Path(cm.memory_dir)

    def detected(path):
        if not path.exists():
            return 0
        payload = json.loads(path.read_text(encoding="utf-8"))
        return sum(
            bucket["counters"]["detected"]
            for bucket in payload["daily_buckets"].values()
        )

    def days(path):
        """Which day buckets are on disk -- the IDENTITY of the content.

        Counting alone cannot tell the merged history from the same number
        of late writes replacing it: staging copies the whole payload, so a
        replacement can carry an identical entry count. The source records
        and the injected ones are deliberately a day apart.
        """
        if not path.exists():
            return set()
        payload = json.loads(path.read_text(encoding="utf-8"))
        return set(payload["daily_buckets"])

    with _isolated_sidecar_stores(memory_root) as (store, corpus, greeting):
        for sidecar in (store, corpus, greeting):
            sidecar._config_manager = cm

        decision = effects_module.AntiRepeatDecision(
            source="proactive",
            reasons=("bm25",),
            action="block",
            outcome="blocked_initial",
        )
        (memory_root / "Source").mkdir(parents=True, exist_ok=True)
        for tick in range(4):
            store.record_decision(
                "Source", decision, now=1_700_000_000.0 + tick * 60
            )
        assert detected(memory_root / "Source" / "anti_repeat_effects.json") == 4

        character_memory.retire_character_runtime_caches("Target")

        real_merge = character_memory._merge_directories
        calls = []

        def _record_on_every_pass(source_dir, target_dir):
            calls.append(True)
            store.record_decision(
                "Target", decision, now=1_700_100_000.0 + len(calls)
            )
            return real_merge(source_dir, target_dir)

        with patch.object(
            character_memory, "_merge_directories", _record_on_every_pass
        ):
            character_memory.rename_character_memory_storage(
                cm, "Source", "Target",
            )

        assert len(calls) > 1, (
            "only one merge pass ran, so the pass this test exists for "
            "never happened"
        )
        target_file = memory_root / "Target" / "anti_repeat_effects.json"
        assert detected(target_file) == 4, (
            "a write after the merge created the directory replaced the "
            "history that had just been moved into it"
        )
        assert days(target_file) == {"2023-11-14"}, (
            "the entry COUNT survived but the content did not -- a whole-"
            "payload write replaced the merged history with its own"
        )

        # And the fence is down afterwards, so the character still persists.
        store.record_decision("Target", decision, now=1_700_200_000.0)
        assert detected(target_file) == 5
        assert days(target_file) == {"2023-11-14", "2023-11-17"}, (
            "the post-publication write replaced the merged history rather "
            "than adding to it"
        )


@pytest.mark.unit
def test_a_failed_rename_releases_the_write_fence(tmp_path):
    """A fence that survived a raise would silence the character for good.

    It is process-wide and has no expiry, so a leak is permanent: every
    later sidecar write for that name returns None and the character stops
    persisting, with nothing on disk to show why. That is worse than the
    write the fence exists to stop, which is why the release is in a
    ``finally`` rather than after the last statement of the try.

    Asserted through behaviour and not only the flag: the name is retired by
    the rollback, so this lifts that the way a later publication would and
    then checks a real write lands.
    """
    import json

    import memory.anti_repeat_effects as effects_module
    import utils.character_memory as character_memory
    from utils.character_memory import is_character_write_fenced

    cm = _make_config_manager(tmp_path)
    _seed_source_character_registry(cm)
    memory_root = Path(cm.memory_dir)

    with _isolated_sidecar_stores(memory_root) as (store, corpus, greeting):
        for sidecar in (store, corpus, greeting):
            sidecar._config_manager = cm
        (memory_root / "Source").mkdir(parents=True, exist_ok=True)

        def _boom(*_args, **_kwargs):
            raise OSError("cross-device move")

        with patch.object(character_memory, "_merge_directories", _boom):
            with pytest.raises(OSError):
                character_memory.rename_character_memory_storage(
                    cm, "Source", "Target",
                )

        assert not is_character_write_fenced("Target"), (
            "the fence survived the failure and would silence this name for "
            "the life of the process"
        )

        # Behaviour, not just the flag: lift the rollback's retirement the
        # way a later publication would, and a real write has to land.
        character_memory.evict_character_runtime_caches("Target")
        decision = effects_module.AntiRepeatDecision(
            source="proactive",
            reasons=("bm25",),
            action="block",
            outcome="blocked_initial",
        )
        store.record_decision("Target", decision, now=1_700_300_000.0)
        target_file = memory_root / "Target" / "anti_repeat_effects.json"
        assert target_file.exists(), (
            "the character could not persist after a failed rename"
        )
        payload = json.loads(target_file.read_text(encoding="utf-8"))
        assert sum(
            bucket["counters"]["detected"]
            for bucket in payload["daily_buckets"].values()
        ) == 1


@pytest.mark.unit
def test_a_late_source_write_does_not_leave_the_old_directory_behind(tmp_path):
    """The source needs the fence for the same reason the target does.

    Retirement refuses to CREATE a directory but permits writing into one
    that exists -- and the source directory exists for the whole merge. On
    the child-by-child path a write for the old name can recreate a file
    after the children are moved and before ``_merge_directories`` rmdir()s
    the source. That rmdir swallows its failure, so the rename reports
    success while memory/<old_name>/ survives with content and the
    renamed-away identity still looks like it has memory.

    The target must already exist, or the merge takes the whole-directory
    move instead and never reaches the rmdir at all.
    """
    import memory.anti_repeat_effects as effects_module
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    _seed_source_character_registry(cm)
    memory_root = Path(cm.memory_dir)

    with _isolated_sidecar_stores(memory_root) as (store, corpus, greeting):
        for sidecar in (store, corpus, greeting):
            sidecar._config_manager = cm

        decision = effects_module.AntiRepeatDecision(
            source="proactive",
            reasons=("bm25",),
            action="block",
            outcome="blocked_initial",
        )

        # The source carries one file, and the TARGET already exists with a
        # non-colliding one, which is what forces the child-by-child path.
        (memory_root / "Source").mkdir(parents=True)
        (memory_root / "Source" / "facts.json").write_text(
            "[1]", encoding="utf-8"
        )
        (memory_root / "Target").mkdir()
        (memory_root / "Target" / "persona.json").write_text(
            "[2]", encoding="utf-8"
        )

        real_move = character_memory._move_path
        fired = []

        def _write_for_the_old_name_after_the_move(source_path, target_path):
            moved = real_move(source_path, target_path)
            if not fired:
                fired.append(True)
                # The old identity is still in flight and records now --
                # after its children moved, before the rmdir.
                store.record_decision(
                    "Source", decision, now=1_700_000_000.0
                )
            return moved

        with patch.object(
            character_memory, "_move_path", _write_for_the_old_name_after_the_move
        ):
            character_memory.rename_character_memory_storage(
                cm, "Source", "Target",
            )

        assert fired, "the in-flight write never happened"
        assert not (memory_root / "Source").exists(), (
            "the renamed-away identity kept a directory, so it still looks "
            "like it has memory: %s"
            % sorted(
                q.name for q in (memory_root / "Source").iterdir()
            )
        )
        # The dual: the rename still did its job.
        assert (memory_root / "Target" / "facts.json").read_text(
            encoding="utf-8"
        ) == "[1]"
        assert (memory_root / "Target" / "persona.json").read_text(
            encoding="utf-8"
        ) == "[2]"

        # The fence has to come DOWN for the source too. After the rename it
        # is retired, so its writes are refused for that reason alone and a
        # leak hides -- until the name is rescued back, when a fence still up
        # would silence it for the life of the process.
        from utils.character_memory import is_character_write_fenced

        assert not is_character_write_fenced("Source")
        character_memory.evict_character_runtime_caches("Source")
        (memory_root / "Source").mkdir(exist_ok=True)
        store.record_decision("Source", decision, now=1_700_100_000.0)
        assert (
            memory_root / "Source" / "anti_repeat_effects.json"
        ).exists(), (
            "a rescued source name could not persist -- the rename left its "
            "write fence up"
        )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("restored_names", [("Restored",), ()],
                         ids=["retired-something", "retired-nothing"])
async def test_a_stale_flush_cannot_overwrite_what_the_rollback_just_restored(
    tmp_path, restored_names,
):
    """Retirement does not cover the window the restore opens.

    A retired name may write into a directory that already exists -- it only
    refuses to CREATE one. The rollback recreates memory/<name>/ while the name
    is still retired, and the ``save_characters`` after it is a real await, so a
    snapshot staged before the delete lands on the freshly restored file and
    replaces the whole history with the single decision it was holding.

    The flush is invoked through ``_flush_snapshot`` directly, which is where
    the detached path (``flush_staged_detached`` -> ``aflush_staged`` ->
    ``to_thread``) ends up, so the ordering is deterministic rather than racing
    a worker thread.

    Both arms of the parametrization matter. "retired-nothing" is what
    every caller passes when the storage op raised before retiring
    anything -- the commonest way this rollback is reached -- and scoping
    the fence to the lifecycle tuples made it inert on exactly that path.
    """
    import shutil

    import memory.anti_repeat_effects as effects_module
    from main_routers.characters_router import crud
    from utils.character_memory import (
        is_character_write_fenced,
        retire_character_runtime_caches,
    )

    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    memory_root = Path(cm.memory_dir)

    with _isolated_sidecar_stores(memory_root) as (store, corpus, greeting):
        for sidecar_store in (store, corpus, greeting):
            sidecar_store._config_manager = cm

        decision = effects_module.AntiRepeatDecision(
            source="proactive",
            reasons=("bm25",),
            action="block",
            outcome="blocked_initial",
        )
        sidecar = memory_root / "Restored" / effects_module._SIDECAR_FILENAME

        (memory_root / "Restored").mkdir(parents=True)
        for tick in range(3):
            store.record_decision(
                "Restored", decision, now=1_700_000_000.0 + tick,
            )
        restored_bytes = sidecar.read_bytes()

        # The delete, in the order delete_character_memory_storage uses.
        retire_character_runtime_caches("Restored")
        shutil.rmtree(memory_root / "Restored")

        # A turn already in flight stages now. The cache was dropped and there
        # is no file to read, so this snapshot carries ONE decision -- which is
        # what makes it destructive rather than merely redundant.
        staged = store.stage_decision(
            "Restored", decision, now=1_700_000_009.0,
        )
        assert staged is not None

        def _restore(_records):
            (memory_root / "Restored").mkdir(parents=True)
            sidecar.write_bytes(restored_bytes)

        flushed = []

        def _save_characters(_characters, **_kwargs):
            # Inside the await, after the restore and before the lifecycle
            # calls -- exactly where a detached flush lands.
            store._flush_snapshot(*staged)
            flushed.append(True)

        with (
            patch.object(cm, "save_characters", _save_characters),
            patch.object(crud, "_restore_snapshot_paths", _restore),
            patch.object(
                crud, "get_initialize_character_data", return_value=AsyncMock()
            ),
            patch.object(
                crud, "notify_memory_server_reload", AsyncMock(return_value=True)
            ),
        ):
            errors = await crud._rollback_character_operation(
                cm,
                characters_snapshot={"CAT": {"Restored": {}}},
                memory_snapshot_records=[],
                restored_live_character_names=restored_names,
                fenced_character_names=("Restored",),
                reason="restore then lifecycle",
            )

        assert flushed, "the stale flush never ran, so this proves nothing"
        assert sidecar.read_bytes() == restored_bytes, (
            "a snapshot staged before the delete overwrote the restored history"
        )
        # The rollback still did its job, and did not report the refusal as a
        # failure of its own.
        assert errors == "", errors

        # The fence comes down again, so persistence resumes right after.
        # Without this the guard would also pass if the fence LEAKED, which the
        # fence's own docstring calls worse than the write it prevents.
        assert not is_character_write_fenced("Restored")
        store.record_decision("Restored", decision, now=1_700_000_020.0)
        assert sidecar.read_bytes() != restored_bytes, (
            "writes never resumed after the rollback -- the fence leaked"
        )


@contextmanager
def _theater_preflight_crud(tmp_path):
    """A real config manager with one extra character "Old" and a fresh crud module."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    with patch("utils.config_manager._config_manager", cm):
        yield cm, _init_theater_preflight_crud(cm)


def _init_theater_preflight_crud(cm):
    async def _noop(*_args, **_kwargs):
        return None

    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=cm,
        initialize_character_data=_noop,
        switch_current_catgirl_fast=_noop,
        init_one_catgirl=_noop,
        remove_one_catgirl=_noop,
    )
    crud = reload_module("main_routers.characters_router.crud")
    characters = cm.load_characters()
    characters.setdefault("猫娘", {})["Old"] = {
        "昵称": "Old", "_reserved": {"character_id": "character_" + "0" * 32},
    }
    cm.save_characters(characters, bypass_write_fence=True)
    return crud


def _corrupt_public_archive(cm, crud):
    root = crud.theater_root(cm)
    path = root / "numeric_v2" / "public_archives" / f"{'e' * 64}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{broken-json")
    return root, path


async def _run_character_operation(crud, operation):
    if operation == "rename":
        return await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    return await crud.delete_catgirl("Old")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["rename", "delete"])
async def test_character_preflight_repairs_an_unrelated_corrupt_theater_file_once(tmp_path, operation):
    """Another character's unparseable file no longer blocks rename/delete until the theater is opened."""
    with _theater_preflight_crud(tmp_path) as (cm, crud):
        root, corrupt = _corrupt_public_archive(cm, crud)
        maintain = crud.maintain_numeric_v2_storage_once
        calls = []

        def counted(*args, **kwargs):
            calls.append(threading.get_ident())
            return maintain(*args, **kwargs)

        # The preflight passed once the operation reaches its backup step.
        with patch.object(crud, "maintain_numeric_v2_storage_once", side_effect=counted), patch.object(
            crud, "_create_character_operation_backup_dir", side_effect=OSError("stop after preflight"),
        ), patch.object(
            crud, "release_memory_server_character", AsyncMock(return_value=True),
        ), pytest.raises(OSError, match="stop after preflight"):
            await _run_character_operation(crud, operation)

    assert len(calls) == 1 and calls[0] != threading.get_ident()
    assert not corrupt.exists()
    quarantined = list((root / "numeric_v2" / "quarantine_public_archives").glob("*.json"))
    assert [path.read_bytes() for path in quarantined] == [b"{broken-json"]
    assert "Old" in cm.load_characters()["猫娘"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["os_error", "wrapped_os_error"])
async def test_character_preflight_never_repairs_a_transient_read_failure(tmp_path, failure):
    from services.theater.numeric_v2_archive import NumericV2ArchiveError

    if failure == "os_error":
        error = PermissionError("locked by antivirus")
    else:
        error = NumericV2ArchiveError("numeric_end_receipt_read_failed")
        error.__cause__ = PermissionError("locked by antivirus")
    with _theater_preflight_crud(tmp_path) as (_cm, crud), patch.object(
        crud, "maintain_numeric_v2_storage_once",
    ) as maintain, patch.object(crud, "list_numeric_v2_sessions", side_effect=error), patch.object(
        crud, "release_memory_server_character", AsyncMock(return_value=True),
    ):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    assert response.status_code == 500
    maintain.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_preflight_reports_the_file_when_repair_is_unavailable(tmp_path):
    with _theater_preflight_crud(tmp_path) as (cm, crud):
        _root, corrupt = _corrupt_public_archive(cm, crud)
        with patch.object(
            crud, "numeric_v2_character_ids", side_effect=ValueError("numeric_character_config_unavailable"),
        ), patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)):
            response = await crud.delete_catgirl("Old")

    assert response.status_code == 500
    assert json.loads(response.body)["theater_file"] == f"numeric_v2/public_archives/{corrupt.name}"
    assert corrupt.read_bytes() == b"{broken-json"
    assert "Old" in cm.load_characters()["猫娘"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_preflight_without_theater_data_skips_maintenance(tmp_path):
    with _theater_preflight_crud(tmp_path) as (cm, crud), patch.object(
        crud, "maintain_numeric_v2_storage_once",
    ) as maintain, patch.object(
        crud, "_create_character_operation_backup_dir", side_effect=OSError("stop after preflight"),
    ), patch.object(
        crud, "release_memory_server_character", AsyncMock(return_value=True),
    ), pytest.raises(OSError, match="stop after preflight"):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    maintain.assert_not_called()
    assert not (crud.theater_root(cm) / "numeric_v2").exists()


@pytest.mark.unit
def test_characters_file_signature_costs_one_stat(tmp_path):
    """The cached read path validates the cache with a single stat syscall."""
    from utils.config_manager.characters import _characters_file_signature

    path = tmp_path / "characters.json"
    path.write_text("{}", encoding="utf-8")
    real_stat = os.stat
    with patch.object(os, "stat", wraps=real_stat) as stat:
        signature = _characters_file_signature(str(path))
    assert stat.call_count == 1
    expected = real_stat(path)
    assert signature == (expected.st_mtime_ns, expected.st_size)
    with pytest.raises(FileNotFoundError):
        _characters_file_signature(str(tmp_path / "missing.json"))


@pytest.mark.unit
def test_characters_cache_sees_rewrite_that_keeps_the_same_mtime(tmp_path):
    """A rewrite landing in the same timestamp tick must not be served from cache.

    Windows updates mtimes coarsely, so a quick external rewrite (cloud sync,
    another process, a test restoring bytes) can leave ``os.path.getmtime``
    unchanged; keying the cache on the float mtime alone kept returning the
    previous content.
    """
    cm = _make_config_manager(tmp_path)
    cm.save_characters(
        {
            "当前猫娘": "A",
            "猫娘": {"A": {"_reserved": {"character_id": "character_" + "1" * 32}}},
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )
    config_path = Path(cm.get_config_path("characters.json"))
    first = cm.load_characters()
    assert set(first["猫娘"]) == {"A"}
    before = os.stat(config_path)

    rewritten = json.loads(config_path.read_text(encoding="utf-8"))
    rewritten["猫娘"]["Bee"] = {"_reserved": {"character_id": "character_" + "2" * 32}}
    config_path.write_text(json.dumps(rewritten, ensure_ascii=False), encoding="utf-8")
    # Simulate the coarse timestamp: the new content keeps the old mtime.
    os.utime(config_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.path.getmtime(config_path) == before.st_mtime

    assert set(cm.load_characters()["猫娘"]) == {"A", "Bee"}


@pytest.mark.unit
def test_f0064_samefile_case_only_rename_and_collision_guards(tmp_path, monkeypatch):
    """F0064: case-only rename uses two-step rename, rewrites pending, and guards co-owned deletes/renames."""
    import utils.character_memory as character_memory
    import utils.recent_file as recent_file

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    cm.save_characters(
        {
            "当前猫娘": "neko",
            "猫娘": {
                "neko": {"_reserved": {"character_id": "character_" + "1" * 32}},
                "other": {"_reserved": {"character_id": "character_" + "2" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    neko_dir = memory_root / "neko"
    neko_dir.mkdir(parents=True)
    (neko_dir / "facts.json").write_text('["fact"]', encoding="utf-8")
    recent_path = neko_dir / "recent.json"
    recent_path.write_text(
        json.dumps([{"type": "human", "data": {"content": "neko说：hi", "speaker": "neko"}}]),
        encoding="utf-8",
    )

    # 1. find_character_name_collision detects casefold & Unicode equivalents, respecting exclude_names.
    assert character_memory.find_character_name_collision(cm, "Neko") == "neko"
    assert character_memory.find_character_name_collision(cm, "Neko", exclude_names=("neko",)) is None
    assert (
        character_memory.find_character_name_collision(
            None, "Cafe\u0301", existing_names=["Caf\u00e9"]
        )
        == "Caf\u00e9"
    )

    # 2. Same-path _merge_directories(d, d) is an idempotent no-op.
    assert character_memory._merge_directories(neko_dir, neko_dir) is False
    assert (neko_dir / "facts.json").read_text(encoding="utf-8") == '["fact"]'

    # 3. Cross-character collision: renaming "other" -> "Neko" when "neko" owns memory/neko must raise.
    other_dir = memory_root / "other"
    other_dir.mkdir(parents=True)
    (other_dir / "facts.json").write_text('["other"]', encoding="utf-8")
    if os.path.exists(memory_root / "Neko") and os.path.samefile(neko_dir, memory_root / "Neko"):
        with pytest.raises(FileExistsError, match="collides with existing character"):
            character_memory.rename_character_memory_storage(cm, "other", "Neko")
        assert (neko_dir / "facts.json").read_text(encoding="utf-8") == '["fact"]'
    else:
        # On case-sensitive Linux, simulate samefile collision explicitly.
        real_samefile = os.path.samefile

        def fake_samefile(a, b):
            if {Path(a).name, Path(b).name} == {"neko", "Neko"}:
                return True
            return real_samefile(a, b)

        with patch.object(character_memory.os.path, "samefile", fake_samefile):
            with pytest.raises(FileExistsError, match="collides with existing character"):
                character_memory.rename_character_memory_storage(cm, "other", "Neko")

    # 4. Same-character case-only rename "neko" -> "Neko" succeeds and rewrites pending speaker names.
    recent_file.set_recent_pending_unlocked(
        recent_path,
        [{"type": "human", "data": {"speaker": "neko", "content": "neko说：pending"}}],
    )
    result = character_memory.rename_character_memory_storage(cm, "neko", "Neko")
    target_dir = result["runtime_dir"]
    assert target_dir.name == "Neko"
    assert (target_dir / "facts.json").read_text(encoding="utf-8") == '["fact"]'
    target_recent = target_dir / "recent.json"
    rewritten_disk = json.loads(target_recent.read_text(encoding="utf-8"))
    assert rewritten_disk[0]["data"]["speaker"] == "Neko"
    assert rewritten_disk[0]["data"]["content"] == "Neko说：hi"
    rewritten_pending = recent_file.get_recent_pending_unlocked(target_recent)
    assert rewritten_pending == [
        {"type": "human", "data": {"speaker": "Neko", "content": "Neko说：pending"}}
    ]
    recent_file.set_recent_pending_unlocked(target_recent, [])

    # 5. Mocked os.path.samefile two-step rename verification (covers case-sensitive Linux CI as well).
    two_step_src = tmp_path / "case_mock" / "alpha"
    two_step_dst = tmp_path / "case_mock" / "Alpha"
    two_step_src.mkdir(parents=True)
    (two_step_src / "data.txt").write_text("ok", encoding="utf-8")
    real_samefile = os.path.samefile

    def mock_samefile_for_alpha(a, b):
        if {Path(a), Path(b)} == {two_step_src, two_step_dst}:
            return True
        return real_samefile(a, b)

    with patch.object(character_memory.os.path, "samefile", mock_samefile_for_alpha):
        assert character_memory._merge_directories(two_step_src, two_step_dst) is True
    assert two_step_dst.exists()
    assert (two_step_dst / "data.txt").read_text(encoding="utf-8") == "ok"

    # 6. delete_character_memory_storage must NOT delete directory co-owned by another live character.
    cm.save_characters(
        {
            "当前猫娘": "Neko",
            "猫娘": {
                "Neko": {"_reserved": {"character_id": "character_" + "1" * 32}},
                "neko": {"_reserved": {"character_id": "character_" + "3" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )
    alias = memory_root / "neko"
    if not alias.exists():
        alias.symlink_to(target_dir, target_is_directory=True)
    assert alias.samefile(target_dir)
    assert alias in character_memory.list_character_memory_paths(cm, "neko")
    assert character_memory.delete_character_memory_storage(cm, "neko") == []
    assert (target_dir / "facts.json").read_text(encoding="utf-8") == '["fact"]'


@pytest.mark.unit
@pytest.mark.parametrize("seed_in_project_dir", [False, True])
def test_f0064_rename_rejects_casefold_collision_without_runtime_dir_on_disk(
    tmp_path, seed_in_project_dir
):
    """F0064: renaming onto a registered character's case-folded name must raise even without memory_dir/<other>."""
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    project_root = Path(cm.project_memory_dir)
    cm.save_characters(
        {
            "当前猫娘": "neko",
            "猫娘": {
                "neko": {"_reserved": {"character_id": "character_" + "1" * 32}},
                "other": {"_reserved": {"character_id": "character_" + "2" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    if seed_in_project_dir:
        seed_dir = project_root / "neko"
        seed_dir.mkdir(parents=True)
        (seed_dir / "facts.json").write_text('["neko-seed"]', encoding="utf-8")

    assert not (memory_root / "neko").exists()
    other_dir = memory_root / "other"
    other_dir.mkdir(parents=True)
    (other_dir / "facts.json").write_text('["other-data"]', encoding="utf-8")

    with pytest.raises(FileExistsError, match="collides with existing character"):
        character_memory.rename_character_memory_storage(cm, "other", "Neko")

    assert (other_dir / "facts.json").read_text(encoding="utf-8") == '["other-data"]'
    assert not (memory_root / "Neko").exists()
    if seed_in_project_dir:
        assert (project_root / "neko" / "facts.json").read_text(encoding="utf-8") == '["neko-seed"]'


@pytest.mark.unit
@pytest.mark.parametrize(
    ("existing_name", "candidate_name"),
    [
        ("  neko", "Neko"),
        ("  neko  ", "  Neko  "),
        ("  neko  ", "Neko"),
        ("neko ", "Neko"),
        ("neko", "  Neko  "),
    ],
)
@pytest.mark.parametrize("existing_on_disk", [False, True])
def test_f0064_symmetric_whitespace_collision_detection_and_rename_guard(
    tmp_path, existing_name, candidate_name, existing_on_disk
):
    """F0064: whitespace-padded existing and candidate names collide symmetrically."""
    import utils.character_memory as character_memory

    if existing_on_disk and os.name == "nt" and existing_name.endswith(" "):
        pytest.skip("Win32 strips trailing spaces from directory names")

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    cm.save_characters(
        {
            "当前猫娘": existing_name,
            "猫娘": {
                existing_name: {"_reserved": {"character_id": "character_" + "1" * 32}},
                "other": {"_reserved": {"character_id": "character_" + "2" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    if existing_on_disk:
        existing_dir = memory_root / existing_name
        existing_dir.mkdir(parents=True)
        (existing_dir / "facts.json").write_text('["existing-fact"]', encoding="utf-8")

    other_dir = memory_root / "other"
    other_dir.mkdir(parents=True)
    (other_dir / "facts.json").write_text('["other-data"]', encoding="utf-8")

    assert (
        character_memory.find_character_name_collision(
            cm, candidate_name, exclude_names=("other",)
        )
        == existing_name
    )
    assert (
        character_memory.find_character_name_collision(
            None, candidate_name, exclude_names=("other",), existing_names=[existing_name, "other"]
        )
        == existing_name
    )

    with pytest.raises(FileExistsError, match="collides with existing character"):
        character_memory.rename_character_memory_storage(cm, "other", candidate_name)

    assert (other_dir / "facts.json").read_text(encoding="utf-8") == '["other-data"]'
    if existing_on_disk:
        assert (memory_root / existing_name / "facts.json").read_text(encoding="utf-8") == '["existing-fact"]'
    else:
        assert not (memory_root / candidate_name).exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("old_name", "new_name"),
    [
        ("  neko", "  Neko"),
        ("  neko  ", "  Neko  "),
    ],
)
def test_f0064_same_character_whitespace_padded_case_only_rename_succeeds(
    tmp_path, old_name, new_name
):
    """F0064: renaming a whitespace-padded character onto its own case-variant succeeds."""
    import utils.character_memory as character_memory

    if os.name == "nt" and old_name.endswith(" "):
        pytest.skip("Win32 strips trailing spaces from directory names")

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    cm.save_characters(
        {
            "当前猫娘": old_name,
            "猫娘": {
                old_name: {"_reserved": {"character_id": "character_" + "1" * 32}},
                "other": {"_reserved": {"character_id": "character_" + "2" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    old_dir = memory_root / old_name
    old_dir.mkdir(parents=True)
    (old_dir / "facts.json").write_text('["padded-fact"]', encoding="utf-8")

    assert (
        character_memory.find_character_name_collision(
            cm, new_name, exclude_names=(old_name,)
        )
        is None
    )

    result = character_memory.rename_character_memory_storage(cm, old_name, new_name)
    target_dir = result["runtime_dir"]
    assert target_dir.name == new_name
    assert (target_dir / "facts.json").read_text(encoding="utf-8") == '["padded-fact"]'


@pytest.mark.unit
def test_f0064_rename_refuses_shared_source_directory(tmp_path):
    """Renaming a character whose source directory is co-owned by another character must fail."""
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    cm.save_characters(
        {
            "当前猫娘": "Neko",
            "猫娘": {
                "Neko": {"_reserved": {"character_id": "character_" + "1" * 32}},
                "neko": {"_reserved": {"character_id": "character_" + "2" * 32}},
                "other": {"_reserved": {"character_id": "character_" + "3" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    neko_upper = memory_root / "Neko"
    neko_upper.mkdir(parents=True)
    (neko_upper / "facts.json").write_text('["shared-fact"]', encoding="utf-8")
    neko_lower = memory_root / "neko"
    if not neko_lower.exists():
        neko_lower.symlink_to(neko_upper, target_is_directory=True)
    assert neko_lower.samefile(neko_upper)
    assert character_memory.list_character_memory_paths(cm, "neko")

    other_dir = memory_root / "other"
    other_dir.mkdir(parents=True)
    (other_dir / "facts.json").write_text('["other-fact"]', encoding="utf-8")

    with pytest.raises(FileExistsError, match="shared with existing character"):
        character_memory.rename_character_memory_storage(cm, "neko", "NewNeko")

    assert not (memory_root / "NewNeko").exists()
    assert (neko_upper / "facts.json").read_text(encoding="utf-8") == '["shared-fact"]'

    # Unshared character in the same config still renames normally.
    moved = character_memory.rename_character_memory_storage(cm, "other", "OtherNew")
    assert moved["runtime_dir"] == memory_root / "OtherNew"
    assert (memory_root / "OtherNew" / "facts.json").read_text(encoding="utf-8") == '["other-fact"]'


@pytest.mark.unit
@pytest.mark.parametrize(
    "failure_mode",
    [
        "corrupt_json",
        "unreadable",
        "missing",
        "missing_runtime_with_seed",
        "missing_runtime_dirty_default_cache",
    ],
)
def test_f0064_rename_and_delete_fail_closed_when_character_registry_unavailable(
    tmp_path, monkeypatch, failure_mode
):
    """Both rename and delete refuse to proceed when authoritative character config cannot be read."""
    import utils.character_memory as character_memory

    cm = _make_config_manager(tmp_path)
    memory_root = Path(cm.memory_dir)
    cm.save_characters(
        {
            "当前猫娘": "Neko",
            "猫娘": {
                "Neko": {"_reserved": {"character_id": "character_" + "1" * 32}},
                "neko": {"_reserved": {"character_id": "character_" + "2" * 32}},
            },
            "主人": {"昵称": "哥哥"},
        },
        bypass_write_fence=True,
    )

    neko_upper = memory_root / "Neko"
    neko_upper.mkdir(parents=True)
    (neko_upper / "facts.json").write_text('["shared-fact"]', encoding="utf-8")
    neko_lower = memory_root / "neko"
    if not neko_lower.exists():
        neko_lower.symlink_to(neko_upper, target_is_directory=True)
    assert neko_lower.samefile(neko_upper)

    config_path = Path(cm.get_runtime_config_path("characters.json"))
    with cm._characters_cache_lock:
        cm._characters_cache = None
        cm._characters_cache_path = None
        cm._characters_cache_mtime = None
        cm._characters_dirty = False

    if failure_mode == "corrupt_json":
        config_path.write_text("{corrupt", encoding="utf-8")
    elif failure_mode == "missing":
        config_path.unlink()
    elif failure_mode == "missing_runtime_with_seed":
        cm.project_config_dir = tmp_path / "project_seed_config"
        seed_path = cm.project_config_dir / "characters.json"
        seed_path.parent.mkdir(parents=True, exist_ok=True)
        seed_path.write_text(
            json.dumps(
                {
                    "当前猫娘": "SeedOnly",
                    "猫娘": {
                        "SeedOnly": {"_reserved": {"character_id": "character_" + "9" * 32}},
                    },
                    "主人": {"昵称": "哥哥"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        config_path.unlink()
        assert Path(cm.get_config_path("characters.json")) == seed_path
    elif failure_mode == "missing_runtime_dirty_default_cache":
        config_path.unlink()
        with patch.object(cm, "save_characters", side_effect=OSError("readonly")):
            fallback = cm.load_characters()
            assert "当前猫娘" in fallback
        assert cm._characters_dirty is True
        assert cm._characters_cache_mtime is None
        assert not config_path.exists()
    else:
        def _deny_load(*_args, **_kwargs):
            raise PermissionError("characters.json unreadable")

        monkeypatch.setattr(cm, "load_characters", _deny_load)

    expected_exc = (
        FileNotFoundError
        if failure_mode in {"missing_runtime_with_seed", "missing_runtime_dirty_default_cache"}
        else (OSError, ValueError)
    )
    with pytest.raises(expected_exc):
        character_memory.rename_character_memory_storage(cm, "neko", "NewNeko")
    assert not (memory_root / "NewNeko").exists()
    assert (neko_upper / "facts.json").read_text(encoding="utf-8") == '["shared-fact"]'
    if failure_mode in {"missing_runtime_with_seed", "missing_runtime_dirty_default_cache"}:
        assert not config_path.exists()

    with _isolated_sidecar_stores(memory_root) as stores:
        with pytest.raises(expected_exc):
            character_memory.delete_character_memory_storage(cm, "neko")
        assert all("neko" in store._retired for store in stores)
    assert (neko_upper / "facts.json").read_text(encoding="utf-8") == '["shared-fact"]'
    if failure_mode in {"missing_runtime_with_seed", "missing_runtime_dirty_default_cache"}:
        assert not config_path.exists()
    if failure_mode == "missing_runtime_dirty_default_cache":
        assert cm._characters_dirty is True
    # Recent file locks must not be leaked on fail-closed refusal: acquiring again succeeds immediately.
    acquired = threading.Event()

    def _acquire():
        with character_memory.recent_file_locks(
            character_memory.list_character_recent_paths(cm, "neko"),
        ):
            acquired.set()

    locker = threading.Thread(target=_acquire, daemon=True)
    locker.start()
    assert acquired.wait(1.0)
    locker.join(1.0)


@pytest.mark.unit
def test_f0064_same_directory_entry_and_two_step_rename_guards(tmp_path):
    """Distinct hard links and symlinks-to-target must never overwrite or leave temp files."""
    import utils.character_memory as character_memory

    hard_old = tmp_path / "Old.txt"
    hard_new = tmp_path / "New.txt"
    hard_old.write_bytes(b"hard-payload")
    try:
        os.link(hard_old, hard_new)
    except OSError as exc:
        pytest.skip(f"hard links unsupported on this platform: {exc}")

    assert not character_memory._paths_refer_to_same_directory_entry(hard_old, hard_new)
    with pytest.raises(FileExistsError):
        character_memory._two_step_samefile_rename(hard_old, hard_new)
    assert hard_old.read_bytes() == b"hard-payload"
    assert hard_new.read_bytes() == b"hard-payload"
    with pytest.raises(FileExistsError):
        character_memory._move_path(hard_old, hard_new)
    assert not any(p.name.startswith(".neko_rename_") for p in tmp_path.iterdir())

    case_only = tmp_path / "CaseOnly.txt"
    case_only.write_bytes(b"case-payload")
    case_alias = tmp_path / "caseonly.txt"
    if case_alias.exists():
        assert character_memory._paths_refer_to_same_directory_entry(case_only, case_alias)
    else:
        os.link(case_only, case_alias)
        assert not character_memory._paths_refer_to_same_directory_entry(case_only, case_alias)

    target = tmp_path / "Target.txt"
    target.write_bytes(b"real-target")
    link = tmp_path / "Link.txt"
    mid = tmp_path / "Mid.txt"
    other = tmp_path / "OtherLink.txt"
    dangling = tmp_path / "Dangling.txt"
    loop = tmp_path / "Loop.txt"
    try:
        link.symlink_to(target.name)
        mid.symlink_to(link.name)
        other.symlink_to(target.name)
        dangling.symlink_to("Missing.txt")
        loop.symlink_to(loop.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    assert not character_memory._paths_refer_to_same_directory_entry(link, target)
    assert character_memory._symlink_chain_reaches_path(link, target)
    assert character_memory._symlink_chain_reaches_path(mid, target)
    assert not character_memory._symlink_chain_reaches_path(link, other)
    assert not character_memory._symlink_chain_reaches_path(loop, target)

    with pytest.raises(FileExistsError):
        character_memory._move_path(link, target)
    assert link.is_symlink() and not target.is_symlink()
    assert target.read_bytes() == b"real-target"

    with pytest.raises(FileExistsError):
        character_memory._move_path(dangling, tmp_path / "Missing.txt")

    target_dir = tmp_path / "TargetDir"
    target_dir.mkdir()
    (target_dir / "file.txt").write_text("keep", encoding="utf-8")
    link_dir = tmp_path / "LinkDir"
    link_dir.symlink_to(target_dir.name, target_is_directory=True)
    with pytest.raises(FileExistsError):
        character_memory._merge_directories(link_dir, target_dir)
    assert (target_dir / "file.txt").read_text(encoding="utf-8") == "keep"
    assert not any(p.name.startswith(".neko_rename_") for p in tmp_path.iterdir())


@pytest.mark.unit
def test_f0064_same_directory_entry_ignores_zero_inode_scandir_cache(tmp_path, monkeypatch):
    """Windows DirEntry.stat(follow_symlinks=False) can report st_ino=0/st_dev=0; lstat must still match."""
    from types import SimpleNamespace
    import utils.character_memory as character_memory

    case_only = tmp_path / "CaseOnly.txt"
    case_only.write_bytes(b"case-payload")
    case_alias = tmp_path / "caseonly.txt"

    real_scandir = os.scandir
    real_lstat = os.lstat

    def lstat_case_alias(path, *args, **kwargs):
        if Path(path) == case_alias:
            return real_lstat(case_only, *args, **kwargs)
        return real_lstat(path, *args, **kwargs)

    class _ZeroInodeEntry:
        def __init__(self, inner):
            self.name = inner.name
            self.path = inner.path

        def stat(self, *, follow_symlinks=True):
            return SimpleNamespace(st_mode=0o100644, st_ino=0, st_dev=0)

    class _ScandirCtx:
        def __init__(self, path):
            self._inner = real_scandir(path)

        def __enter__(self):
            entries = self._inner.__enter__()
            return [_ZeroInodeEntry(entry) for entry in entries]

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

    monkeypatch.setattr(character_memory.os, "lstat", lstat_case_alias)
    monkeypatch.setattr(character_memory.os, "scandir", _ScandirCtx)

    assert character_memory._paths_refer_to_same_directory_entry(case_only, case_alias)

@pytest.mark.unit
@pytest.mark.asyncio
async def test_current_rename_finalize_failure_does_not_publish_provisional_revision(tmp_path, monkeypatch):
    """A failed rename finalize must roll disk back without ever publishing the new name."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop(*_args, **_kwargs):
        return None

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = reload_module("main_routers.characters_router.crud")
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})["Old"] = {
            "昵称": "Old",
            "_reserved": {"character_id": "character_" + "7" * 32},
        }
        characters["当前猫娘"] = "Old"
        cm.save_characters(characters, bypass_write_fence=True)

        recent = Path(cm.memory_dir) / "Old" / "recent.json"
        recent.parent.mkdir(parents=True, exist_ok=True)
        recent.write_text("[]", encoding="utf-8")

        monkeypatch.setattr(crud, "_catgirl_switch_revision", 4242)
        monkeypatch.setattr(crud, "_catgirl_switch_revision_target", "Old")

        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
            patch.object(
                crud,
                "finalize_character_recent_rename",
                side_effect=OSError("finalize failed"),
            ) as finalize_mock,
        ):
            response = await crud.rename_catgirl(
                "Old",
                _DummyRequest({"new_name": "New"}),
            )

        finalize_mock.assert_called_once()
        assert response.status_code == 500
        persisted = cm.load_characters()
        assert persisted["当前猫娘"] == "Old"
        assert "Old" in persisted["猫娘"]
        assert "New" not in persisted["猫娘"]
        assert crud._catgirl_switch_revision == 4242
        assert crud._catgirl_switch_revision_target == "Old"

