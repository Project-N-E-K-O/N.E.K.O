import json

import pytest

from utils.seven_day_tutorial_state import (
    SevenDayTutorialStateConflict,
    get_seven_day_tutorial_state_response,
    replace_seven_day_tutorial_state,
)


class _ConfigManager:
    def __init__(self, config_dir):
        self.config_dir = config_dir

    def get_config_path(self, filename):
        return str(self.config_dir / filename)


@pytest.mark.unit
def test_seven_day_state_is_uninitialized_before_first_browser_migration(tmp_path):
    response = get_seven_day_tutorial_state_response(
        config_manager=_ConfigManager(tmp_path)
    )

    assert response["ok"] is True
    assert response["initialized"] is False
    assert response["revision"] == 0
    assert response["state"] is None


@pytest.mark.unit
def test_completed_legacy_home_tutorial_is_migrated_once(tmp_path):
    manager = _ConfigManager(tmp_path)
    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({
        "home_tutorial_completed": True,
        "first_seen_at": 1782864000000,
    }))

    response = get_seven_day_tutorial_state_response(config_manager=manager)

    assert response["initialized"] is True
    assert response["revision"] == 1
    assert response["state"]["completedRounds"] == [1]
    assert response["state"]["firstSeenDate"] == "2026-07-01"
    assert response["state"]["autoStopped"] is True
    assert response["state"]["legacyTutorialSettled"] is True

    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({
        "home_tutorial_completed": False,
    }))
    reloaded = get_seven_day_tutorial_state_response(config_manager=manager)
    assert reloaded == response


@pytest.mark.unit
@pytest.mark.parametrize("suppression", (
    {"never_remind": True},
    {"status": "never"},
))
def test_legacy_never_remind_suppresses_new_days(tmp_path, suppression):
    manager = _ConfigManager(tmp_path)
    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({
        **suppression,
        "home_tutorial_completed": False,
    }))

    response = get_seven_day_tutorial_state_response(config_manager=manager)

    assert response["initialized"] is True
    assert response["revision"] == 1
    assert response["state"]["completedRounds"] == []
    assert response["state"]["skippedRounds"] == list(range(1, 8))
    assert response["state"]["autoStopped"] is True


@pytest.mark.unit
@pytest.mark.parametrize("completed, expected_completed", (
    (False, []),
    (True, [1]),
))
def test_legacy_existing_user_suppresses_new_days(
    tmp_path,
    completed,
    expected_completed,
):
    manager = _ConfigManager(tmp_path)
    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({
        "user_cohort": "existing",
        "home_tutorial_completed": completed,
    }))

    response = get_seven_day_tutorial_state_response(config_manager=manager)

    assert response["initialized"] is True
    assert response["revision"] == 1
    assert response["state"]["completedRounds"] == expected_completed
    expected_skipped = list(range(2 if completed else 1, 8))
    assert response["state"]["skippedRounds"] == expected_skipped
    assert response["state"]["autoStopped"] is True


@pytest.mark.unit
def test_legacy_migration_settlement_survives_subsequent_replacement(tmp_path):
    manager = _ConfigManager(tmp_path)
    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({
        "user_cohort": "existing",
        "home_tutorial_completed": False,
    }))

    migrated = get_seven_day_tutorial_state_response(config_manager=manager)
    assert migrated["settledByLegacyMigration"] is True

    saved = replace_seven_day_tutorial_state(
        migrated["state"],
        expected_revision=migrated["revision"],
        config_manager=manager,
    )

    assert saved["settledByLegacyMigration"] is True
    raw = json.loads((tmp_path / "seven_day_tutorial_state.json").read_text())
    assert raw["settledByLegacyMigration"] is True
    assert get_seven_day_tutorial_state_response(config_manager=manager) == {
        "ok": True,
        **saved,
    }


@pytest.mark.unit
def test_first_browser_state_becomes_authoritative_and_survives_new_origin(tmp_path):
    manager = _ConfigManager(tmp_path)
    saved = replace_seven_day_tutorial_state(
        {
            "version": 2,
            "firstSeenDate": "2026-07-01",
            "completedRounds": [1, 2],
            "skippedRounds": [3],
        },
        expected_revision=0,
        config_manager=manager,
    )

    assert saved["initialized"] is True
    assert saved["revision"] == 1
    assert saved["state"]["completedRounds"] == [1, 2]
    assert saved["state"]["skippedRounds"] == [3]

    reloaded = get_seven_day_tutorial_state_response(config_manager=manager)
    assert reloaded == {"ok": True, **saved}


@pytest.mark.unit
def test_replacement_is_normalized_and_revision_is_monotonic(tmp_path):
    manager = _ConfigManager(tmp_path)
    first = replace_seven_day_tutorial_state(
        {
            "firstSeenDate": "not-a-date",
            "completedRounds": [1, 1, 16, "2"],
            "skippedRounds": [1, 3],
            "lastAutoShownRound": 99,
        },
        expected_revision=0,
        config_manager=manager,
    )
    second = replace_seven_day_tutorial_state(
        first["state"],
        expected_revision=first["revision"],
        config_manager=manager,
    )

    assert first["state"]["completedRounds"] == [1, 2]
    assert first["state"]["skippedRounds"] == [3]
    assert first["state"]["lastAutoShownRound"] is None
    assert second["revision"] == 2

    raw = json.loads((tmp_path / "seven_day_tutorial_state.json").read_text())
    assert raw["revision"] == 2


@pytest.mark.unit
def test_replacement_rejects_non_object_state(tmp_path):
    with pytest.raises(ValueError, match="state must be an object"):
        replace_seven_day_tutorial_state(
            [],
            expected_revision=0,
            config_manager=_ConfigManager(tmp_path),
        )


@pytest.mark.unit
def test_replacement_rejects_non_integer_revision(tmp_path):
    with pytest.raises(ValueError, match="expectedRevision must be a non-negative integer"):
        replace_seven_day_tutorial_state(
            {},
            expected_revision=0.5,
            config_manager=_ConfigManager(tmp_path),
        )


@pytest.mark.unit
def test_replacement_rejects_a_stale_revision_without_overwriting(tmp_path):
    manager = _ConfigManager(tmp_path)
    first = replace_seven_day_tutorial_state(
        {"completedRounds": [1], "updatedAt": "2026-07-01T00:00:00.000Z"},
        expected_revision=0,
        config_manager=manager,
    )

    with pytest.raises(SevenDayTutorialStateConflict) as conflict:
        replace_seven_day_tutorial_state(
            {"completedRounds": [], "updatedAt": "2026-06-30T00:00:00.000Z"},
            expected_revision=0,
            config_manager=manager,
        )

    assert conflict.value.current_store == first
    assert get_seven_day_tutorial_state_response(config_manager=manager) == {
        "ok": True,
        **first,
    }


@pytest.mark.unit
@pytest.mark.parametrize("complete, skipped, stopped", (
    ([1, 2, 3, 4, 5, 6, 7], [], True),
    ([1, 3, 7], [2, 4, 5, 6], True),
    ([], [1, 2, 3, 4, 5, 6, 7], True),
    ([1, 2, 4, 5, 6, 7], [], False),
))
def test_existing_seven_day_progress_is_migrated_on_read_without_writing(tmp_path, complete, skipped, stopped):
    manager = _ConfigManager(tmp_path)
    state = {
        "version": 2, "completedRounds": complete, "skippedRounds": skipped,
        "firstSeenDate": "2026-01-02", "lastAutoShownDate": "2026-01-08",
        "lastAutoShownRound": 7, "lastAutoReservationId": "saved",
    }
    old_file = tmp_path / "seven_day_tutorial_state.json"
    before = json.dumps({"revision": 19, "initialized": True, "state": state}).encode()
    old_file.write_bytes(before)
    result = get_seven_day_tutorial_state_response(config_manager=manager)

    assert old_file.read_bytes() == before
    assert result["revision"] == 19
    assert result["state"]["version"] == 3
    assert result["state"]["autoStopped"] is stopped
    assert result["state"]["legacyTutorialSettled"] is stopped
    for field in state.keys() - {"version"}:
        assert result["state"][field] == state[field]


@pytest.mark.unit
@pytest.mark.parametrize("legacy_marker, past_reset, expected_stopped", (
    (True, False, True),
    (True, True, False),
    (False, False, False),
))
def test_old_single_day_replay_keeps_suppression_until_explicit_restart(
    tmp_path, legacy_marker, past_reset, expected_stopped,
):
    history = [{"day": "all"}] if past_reset else []
    history.append({"day": 4, "source": "memory_browser_reset_select"})
    state = {
        "version": 2, "manualResetRound": 4, "resetHistory": history,
        "skippedRounds": [1, 2, 3, 5, 6, 7],
    }
    (tmp_path / "seven_day_tutorial_state.json").write_text(json.dumps({
        "initialized": True, "revision": 2, "state": state,
        "settledByLegacyMigration": legacy_marker,
    }))
    migrated = get_seven_day_tutorial_state_response(config_manager=_ConfigManager(tmp_path))["state"]
    assert migrated["autoStopped"] is expected_stopped
    assert migrated["legacyTutorialSettled"] is legacy_marker
    assert migrated["manualResetRound"] == 4


@pytest.mark.unit
def test_stopping_new_tutorial_is_not_legacy_migration(tmp_path):
    manager = _ConfigManager(tmp_path)
    replace_seven_day_tutorial_state(
        {"version": 3, "autoStopped": True, "firstSeenDate": "2026-01-01"},
        expected_revision=0, config_manager=manager,
    )
    state = get_seven_day_tutorial_state_response(config_manager=manager)["state"]
    assert state["autoStopped"] is True
    assert state["legacyTutorialSettled"] is False


@pytest.mark.unit
@pytest.mark.parametrize("history", [[], [{"day": 1}], [{"day": "all"}]])
def test_older_progress_cannot_clear_a_stop_without_a_new_full_reset(tmp_path, history):
    manager = _ConfigManager(tmp_path)
    first = replace_seven_day_tutorial_state(
        {"version": 3, "autoStopped": True, "resetHistory": history},
        expected_revision=0, config_manager=manager,
    )
    assert first["state"]["lastFullResetMs"] == 0
    old = {"version": 2, "manualResetRound": 1, "resetHistory": history}
    saved = replace_seven_day_tutorial_state(old, expected_revision=1, config_manager=manager)
    assert saved["state"]["autoStopped"] is True
    old["resetHistory"] = [{"day": "all", "resetAt": "2026-08-01T10:00:00Z"}]
    reset = replace_seven_day_tutorial_state(old, expected_revision=2, config_manager=manager)
    assert reset["state"]["autoStopped"] is False


@pytest.mark.unit
def test_full_reset_time_survives_capped_history_and_older_writers(tmp_path):
    manager = _ConfigManager(tmp_path)
    history = [{"day": "all", "resetAt": "2026-01-01T00:00:00.123Z"}]
    history.extend({"day": 2, "source": "yui15_replay"} for _ in range(20))
    first = replace_seven_day_tutorial_state(
        {"version": 3, "resetHistory": history, "autoStopped": True},
        expected_revision=0, config_manager=manager,
    )
    assert len(first["state"]["resetHistory"]) == 20
    assert first["state"]["lastFullResetMs"] == 1767225600123

    old = {**first["state"], "autoStopped": False}
    del old["lastFullResetMs"]
    replace_seven_day_tutorial_state(old, expected_revision=1, config_manager=manager)
    saved = get_seven_day_tutorial_state_response(config_manager=manager)["state"]
    assert saved["lastFullResetMs"] == 1767225600123
    assert saved["autoStopped"] is True

    reset = replace_seven_day_tutorial_state(
        {**saved, "autoStopped": False, "lastFullResetMs": 1767225600456},
        expected_revision=2, config_manager=manager,
    )
    assert reset["state"]["lastFullResetMs"] == 1767225600456
    assert reset["state"]["autoStopped"] is False


@pytest.mark.unit
def test_new_seventh_day_continues_and_late_round_fields_survive_a_reload(tmp_path):
    manager = _ConfigManager(tmp_path)
    first = replace_seven_day_tutorial_state(
        {"version": 3, "completedRounds": list(range(1, 8))},
        expected_revision=0, config_manager=manager,
    )
    assert first["state"]["autoStopped"] is False
    state = {
        **first["state"],
        "completedRounds": [*range(1, 8), 8, 14, 15],
        "skippedRounds": [8, 9, 16],
        "currentRound": 15,
        "pendingRound": 13,
        "manualResetRound": 13,
        "lastAutoShownRound": 14,
        "lastEndState": {"day": 15, "outcome": "complete", "ended": True},
        "resetHistory": [{"day": 13, "source": "yui15_replay"}],
    }
    saved = replace_seven_day_tutorial_state(state, expected_revision=1, config_manager=manager)
    restored = get_seven_day_tutorial_state_response(config_manager=manager)
    assert restored == {"ok": True, **saved}
    actual = restored["state"]
    for key in ("completedRounds", "currentRound", "pendingRound", "manualResetRound", "lastAutoShownRound"):
        assert actual[key] == state[key]
    assert actual["skippedRounds"] == [9]
    assert actual["lastEndState"]["day"] == 15
    assert actual["lastEndState"]["completed"] is True
    assert actual["resetHistory"][-1]["day"] == 13


@pytest.mark.unit
def test_replaying_a_day_does_not_revoke_suppression_but_full_reset_can(tmp_path):
    manager = _ConfigManager(tmp_path)
    (tmp_path / "tutorial_prompt.json").write_text(json.dumps({"never_remind": True}))
    migrated = get_seven_day_tutorial_state_response(config_manager=manager)
    replay = {
        **migrated["state"], "manualResetRound": 15, "pendingRound": 15,
        "resetHistory": [{"day": 15, "source": "yui15_replay"}],
    }
    saved = replace_seven_day_tutorial_state(replay, expected_revision=1, config_manager=manager)
    assert saved["state"]["autoStopped"] is True
    assert saved["state"]["manualResetRound"] == 15
    assert saved["state"]["skippedRounds"] == list(range(1, 8))

    replace_seven_day_tutorial_state(
        {"version": 3, "autoStopped": False, "manualResetRound": 1, "resetHistory": [{"day": "all"}]},
        expected_revision=2, config_manager=manager,
    )
    restarted = get_seven_day_tutorial_state_response(config_manager=manager)
    assert restarted["state"]["autoStopped"] is False
    assert restarted["state"]["legacyTutorialSettled"] is True
    assert restarted["state"]["completedRounds"] == restarted["state"]["skippedRounds"] == []
