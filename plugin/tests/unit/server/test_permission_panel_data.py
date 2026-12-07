"""Panel / privacy-page data: risk tiers, reconciliation, counts, last use,
privacy groups, the pending list, the grants-reset marker and the decision
routes."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from plugin.core import capability_analysis
from plugin.sdk.shared.permissions import catalog
from plugin.server.application.plugins import call_audit, permission_panel, permission_service
from plugin.server.application.plugins.permission_usage import UsageIndex
from plugin.server.infrastructure.plugin_permissions import (
    GRANTS_RESET,
    LEGACY_DENIED,
    PluginPermissionStore,
    PluginSource,
)
from utils import language_utils

pytestmark = pytest.mark.plugin_unit

MEMORY = "plugin_sdk.main_agent.memory:read"
CONVERSATIONS = "plugin_sdk.main_agent.conversations:read"
PUSH = "plugin_sdk.main_agent.messages:push"
MODELS = "plugin_sdk.models:invoke"
CONNECT = "system.network:connect"
LISTEN = "system.network:listen"
SPAWN = "system.process:spawn"
ENV = "system.env:read"
FS_READ = "system.fs:read"
FS_WRITE = "system.fs:write"
THEME_WRITE = "plugin_sdk.theme.packages:write"

MARKET = PluginSource("market", "abcdef0123456789")
MANUAL = PluginSource("manual")
# One clock for fixed-time indexes and for entries fed to the panel fixture
# (whose store and index use the real time): fixed when the module loads.
NOW = datetime.now(timezone.utc).replace(microsecond=0)


class ConfigManager:
    def __init__(self, root: Path):
        self.root = root

    def get_runtime_config_path(self, name):
        return self.root / name

    def save_json_config(self, name, data):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def store(tmp_path):
    return PluginPermissionStore(ConfigManager(tmp_path / "config"))


def _ts(delta: timedelta = timedelta()) -> str:
    return (NOW - delta).isoformat()


def _index(tmp_path, *, created=NOW) -> UsageIndex:
    directory = tmp_path / "audit"
    directory.mkdir(exist_ok=True)
    index = UsageIndex(now=lambda: created, directory=str(directory))
    return index


# ---------------------------------------------------------------------------
# 1. Risk tiers: one table
# ---------------------------------------------------------------------------


def test_every_permission_has_the_tier_of_the_requirement():
    assert dict(catalog.PERMISSION_TIERS) == {
        CONNECT: "high",
        SPAWN: "high",
        FS_WRITE: "high",
        ENV: "high",
        MEMORY: "high",
        CONVERSATIONS: "high",
        "plugin_sdk.messenger.channel:bridge": "high",
        "plugin_sdk.theme.packages:write": "high",
        FS_READ: "medium",
        PUSH: "medium",
        LISTEN: "low",
        MODELS: "low",
    }
    assert catalog.RISK_TIERS == ("high", "medium", "low", "safe")


@pytest.mark.parametrize(
    ("tier", "count", "collapsed"),
    [("high", 9, False), ("medium", 3, False), ("medium", 4, True), ("low", 0, False), ("low", 4, True)],
)
def test_high_tier_never_folds_others_fold_above_three(tier, count, collapsed):
    assert catalog.tier_collapsed(tier, count) is collapsed


def test_native_loader_is_the_high_risk_blind_spot_in_both_places():
    assert dict(catalog.BLIND_SPOT_TIERS) == {"native_loader": "high"}
    assert capability_analysis.HIGH_RISK_BLIND_SPOT_TYPES == frozenset({"native_loader"})


def test_catalog_payload_is_what_the_ui_reads():
    payload = permission_panel.catalog()
    tiers = {row["tier"]: row for row in payload["tiers"]}
    assert tiers["high"]["always_expanded"] is True and tiers["high"]["collapse_over"] is None
    assert tiers["medium"]["collapse_over"] == 3
    assert tiers["safe"]["listed"] is False
    assert payload["permissions"][ENV] == {
        "tier": "high", "enforced": False, "lock": False, "privacy_group": "process_env",
    }
    groups = {row["group"]: row for row in payload["privacy_groups"]}
    assert groups["memory"]["partial_block"] and groups["conversations"]["partial_block"] and groups["listen"]["partial_block"]
    assert not any(row["partial_block"] for key, row in groups.items() if key not in ("memory", "conversations", "listen"))
    assert groups["process_env"]["permissions"] == [SPAWN, ENV]
    assert groups["fs_read"]["tier"] == "medium" and groups["models"]["tier"] == "low"


# ---------------------------------------------------------------------------
# Grants-reset marker
# ---------------------------------------------------------------------------


def test_source_change_that_drops_decisions_marks_a_reset(store):
    store.decide("x", MEMORY, "granted", source=MARKET)

    record = store.sync_source("x", MANUAL)

    assert record[GRANTS_RESET]["reason"] == "source_changed"
    assert record[GRANTS_RESET]["at"] == record["source_changed_at"]


def test_source_change_without_decisions_is_no_reset(store):
    store.sync_source("x", MARKET)  # no record: nothing to bind
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.clear("x", MEMORY)

    record = store.sync_source("x", MANUAL)

    assert GRANTS_RESET not in record


def test_view_shows_the_reset_before_it_is_persisted(store):
    store.decide("x", MEMORY, "granted", source=MARKET)

    assert GRANTS_RESET in store.view("x", MANUAL)
    assert GRANTS_RESET not in store.read("x")


@pytest.mark.parametrize("act", ["decide", "clear", "legacy"])
def test_next_decision_clears_the_reset(store, act):
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.decide("x", CONNECT, "granted", source=MARKET)
    store.sync_source("x", MANUAL)
    store.decide("x", CONNECT, "granted", source=MANUAL)  # put one back to clear
    store.sync_source("x", MARKET)
    assert GRANTS_RESET in store.read("x")

    if act == "decide":
        store.decide("x", FS_READ, "denied", source=MARKET)
    elif act == "clear":
        store.decide("x", FS_READ, "denied", source=MARKET)
        store.sync_source("x", MANUAL)
        assert GRANTS_RESET in store.read("x")
        store.clear("x", MEMORY)  # nothing stored: no write, marker stays
        assert GRANTS_RESET in store.read("x")
        store.decide("x", MEMORY, "granted", source=MANUAL)
        store.clear("x", MEMORY)
    else:
        store.apply_legacy_decision("x", "approved", ["memory.read"], source=MARKET)

    assert GRANTS_RESET not in store.read("x")


def test_drop_grants_keeps_a_record_holding_only_the_reset(store):
    store.decide("x", MEMORY, "granted", source=MARKET)

    store.drop_grants("x")

    record = store.read("x")
    assert record["permissions"] == {}
    assert record[GRANTS_RESET]["reason"] == "source_changed"


def test_drop_grants_of_an_empty_record_still_removes_it(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.clear("x", MEMORY)

    store.drop_grants("x")

    assert store.read("x") == {}


# ---------------------------------------------------------------------------
# 4. Last use from the call audit
# ---------------------------------------------------------------------------


def _decision(plugin, capability, *, verdict="allow", enforcing=False, reason=None, ts=None, origin="ui_action",
              flags=(), blocked_by=None, call_id=None):
    if verdict == "would_deny" and blocked_by is None:
        blocked_by = [plugin]
    return {
        "ts": ts or _ts(), "kind": "decision", "plugin": plugin, "capability": capability,
        "verdict": verdict, "enforcing": enforcing, "reason": reason, "origin_kind": origin, "flags": list(flags),
        "blocked_by": blocked_by or [], "chain": [plugin], "call_id": call_id,
    }


def _system_use(plugin, capability, *, target="api.example.com", verdict="allow", enforcing=False, reason=None, ts=None):
    return {
        "ts": ts or _ts(), "kind": "system_use", "plugin": plugin, "capability": capability, "target": target,
        "verdict": verdict, "enforcing": enforcing, "reason": reason, "flags": ["plugin_reported"],
    }


def test_outcomes_tell_would_block_from_blocked(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(hours=2))))
    index.observe(_decision("a", CONNECT, verdict="would_deny", enforcing=True, reason="denied"))
    index.observe(_decision("a", MODELS))

    assert index.last_use("a", MEMORY).outcome == "would_block"
    assert index.last_use("a", CONNECT).outcome == "blocked"
    assert index.last_use("a", MODELS).outcome == "allowed"
    # A refused use is no use: it neither counts nor is the last effective one.
    assert index.count("a", CONNECT, 7) == 0
    assert index.last_effective_use("a", CONNECT) is None


def test_system_use_and_legacy_names_are_indexed(tmp_path):
    index = _index(tmp_path)
    index.observe(_system_use("a", CONNECT, ts=_ts(timedelta(minutes=5))))
    index.observe(_system_use("a", FS_READ, target="<data>/x"))
    index.observe(_decision("b", "memory.read"))

    assert index.last_use("a", CONNECT).target == "api.example.com"
    assert index.last_use("a", FS_READ).target is None  # only network targets are kept
    assert index.last_use("b", MEMORY) is not None


def test_allow_summary_counts_go_to_the_called_plugin_with_the_call_origin(tmp_path):
    index = _index(tmp_path)
    index.observe({"ts": _ts(), "kind": "forward", "call_id": "c1", "origin_kind": "chat_tool", "target": "a"})
    index.observe({"ts": _ts(), "kind": "allow_summary", "call_id": "c1", "target": "a", "counts": {MEMORY: 3, "bogus": 2}})

    use = index.last_use("a", MEMORY)
    assert use.origin_kind == "chat_tool"
    assert index.count("a", MEMORY, 7) == 3
    assert index.plugins_using([MEMORY]) == {"a"}


def test_unattributed_decision_has_no_origin(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, flags=["unattributed"]))
    assert index.last_use("a", MEMORY).origin_kind is None


def test_counts_cover_the_requested_days_only(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=1))))
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=6))))
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=8))))

    assert index.count("a", MEMORY, 7) == 2
    assert index.count("a", MEMORY, 30) == 3


def test_files_are_read_once_and_only_for_entries_before_the_index(tmp_path):
    index = _index(tmp_path)
    old = _decision("a", MEMORY, ts=_ts(timedelta(days=40)))
    # Written to the file after the index was created: it arrives through the
    # observer as well, so the file copy must not count twice.
    live = _decision("a", MEMORY, ts=_ts(timedelta(seconds=-1)))
    lines = [json.dumps(old), "not json", json.dumps(live)]
    (tmp_path / "audit" / "call_audit.jsonl.1").write_text(
        json.dumps({"ts": _ts(timedelta(days=50)), "kind": "usage_coverage_start"}) + "\n"
        + json.dumps(_decision("a", CONNECT, ts=_ts(timedelta(days=49)))) + "\n"
    )
    (tmp_path / "audit" / "call_audit.jsonl").write_text("\n".join(lines) + "\n")
    index.observe(live)

    assert index.history_since() == NOW - timedelta(days=50)
    assert index.count("a", MEMORY, 1) == 1
    assert index.covers_days(30) is True
    (tmp_path / "audit" / "call_audit.jsonl").write_text(json.dumps(_decision("z", MEMORY, ts=_ts(timedelta(days=2)))))
    assert index.plugins_using([MEMORY]) == {"a"}  # not read again


def test_refused_uses_are_collected(tmp_path):
    index = _index(tmp_path)
    index.observe(_system_use("a", SPAWN, verdict="would_deny", reason="undecided", ts=_ts(timedelta(hours=1))))
    index.observe(_system_use("a", SPAWN, verdict="would_deny", reason="undecided"))
    index.observe(_system_use("a", FS_WRITE))

    assert index.refused_uses() == {("a", SPAWN): (NOW, 2, False)}


def test_a_chain_refusal_counts_for_the_caller_that_lacked_it(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("b", MEMORY, verdict="would_deny", reason="caller_chain", blocked_by=["a"]))

    assert index.refused_uses() == {("a", MEMORY): (NOW, 1, False)}
    assert index.last_use("b", MEMORY).outcome == "would_block"


def test_allowed_decision_inside_a_call_is_not_counted_twice(tmp_path):
    index = _index(tmp_path)
    index.observe({"ts": _ts(), "kind": "forward", "call_id": "c1", "origin_kind": "chat_tool", "target": "a"})
    index.observe(_decision("a", MEMORY, flags=["consent_unavailable"], call_id="c1"))
    index.observe({"ts": _ts(), "kind": "allow_summary", "call_id": "c1", "target": "a", "counts": {MEMORY: 1}})
    index.observe(_decision("a", MEMORY, flags=["unattributed"]))

    assert index.count("a", MEMORY, 1) == 2


def test_recent_keeps_the_newest_and_is_sorted(tmp_path):
    index = _index(tmp_path)
    for minute in range(120):
        index.observe(_decision("a", MEMORY, ts=_ts(timedelta(minutes=minute))))
    recent = index.recent([MEMORY])
    assert len(recent) == 50
    assert recent[0].at == NOW and recent[-1].at == NOW - timedelta(minutes=49)


def test_call_audit_feeds_observers(monkeypatch):
    seen = []
    call_audit.add_observer(seen.append)
    monkeypatch.setattr(call_audit, "_audit_logger_locked", lambda: None)
    try:
        call_audit.record({"kind": "decision", "plugin": "a", "capability": MEMORY})
    finally:
        call_audit.remove_observer(seen.append)
    assert seen and seen[0]["plugin"] == "a" and "ts" in seen[0]


def test_a_failing_observer_does_not_break_recording(monkeypatch):
    def broken(_entry):
        raise RuntimeError("boom")

    call_audit.add_observer(broken)
    monkeypatch.setattr(call_audit, "_audit_logger_locked", lambda: None)
    try:
        call_audit.record({"kind": "decision", "plugin": "a", "capability": MEMORY})
    finally:
        call_audit.remove_observer(broken)


# ---------------------------------------------------------------------------
# Panel, pending list and privacy page
# ---------------------------------------------------------------------------


MANIFEST = """
[plugin]
id = "{pid}"
version = "1.0"

[permissions.require]
"system.network:connect" = {{ reason = "download", hosts = ["api.example.com"] }}
"system.fs:read" = {{ reason = {{ en = "import", zh-CN = "导入" }} }}

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = {{ reason = "city", background = true, background_reason = "daily" }}
"plugin_sdk.main_agent.messages:push" = {{ reason = "send" }}
"""


def _finding(file, line, basis="resolved_call"):
    return {"file": file, "line": line, "method": "m", "basis": basis}


_KEYS = {perm.replace(".", "_").replace(":", "__"): perm for perm in catalog.PERMISSION_IDS}


def _report(**permissions):
    return {
        "status": "completed",
        "_analyzer_version": 8,
        "analyzed_at": _ts(),
        "permissions": {_KEYS[key]: value for key, value in permissions.items()},
        "blind_spots": [{"type": "native_loader", "file": "core/compat.py", "line": 7}],
        "blind_spot_files": [{"file": "core/compat.py", "count": 1, "types": {"native_loader": 1}, "high_risk": True}],
        "not_analyzed": [
            {"reason": "test", "file": "tests"},
            {"reason": "frontend", "file": "ui/a.vue"},
            {"reason": "vendor", "file": None, "omitted": 5},  # a list cut short
            {"reason": "budget_exceeded", "file": None},  # scan-wide, not a file
        ],
    }


class Env:
    def __init__(self, monkeypatch, tmp_path, store):
        self.tmp_path = tmp_path
        self.store = store
        self.metas: dict[str, dict] = {}
        self.reports: dict[str, dict] = {}
        self.index = _index(tmp_path, created=datetime.now(timezone.utc))
        monkeypatch.setattr(permission_service, "permission_store", store)
        monkeypatch.setattr(permission_service, "current_source", lambda pid: self.sources.get(pid))
        monkeypatch.setattr(permission_panel, "_plugin_metas", lambda: {k: dict(v) for k, v in self.metas.items()})
        monkeypatch.setattr(
            permission_panel, "read_report",
            lambda pid, root, version, verify_revision=True: self.reports.get(pid, {"status": "unavailable"}),
        )
        monkeypatch.setattr(permission_panel, "usage_index", self.index)
        monkeypatch.setattr(permission_panel, "_checks_off", lambda: False)
        monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "locks" / ".plugin-operation.lock"))
        monkeypatch.setattr(permission_panel, "_manifest_cache", {})
        self.sources: dict[str, PluginSource] = {}

    def plugin(self, pid, manifest=MANIFEST, report=None, name=None):
        root = self.tmp_path / "plugins" / pid
        root.mkdir(parents=True, exist_ok=True)
        if manifest is not None:
            (root / "plugin.toml").write_text(manifest.format(pid=pid), encoding="utf-8")
        self.metas[pid] = {"config_path": str(root / "plugin.toml"), "version": "1.0", "name": name or pid}
        if report is not None:
            self.reports[pid] = report


def _app_language(monkeypatch, language):
    """Set the app language without touching the per-request override."""
    monkeypatch.setattr(language_utils, "_global_language_initialized", True)
    monkeypatch.setattr(language_utils, "_global_language", language.split("-")[0])
    monkeypatch.setattr(language_utils, "_global_language_full", language)


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    # A panel read without a locale uses the app language: fixed, not the machine's.
    _app_language(monkeypatch, "en")
    return Env(monkeypatch, tmp_path, store)


def _weather(env):
    env.plugin(
        "weather",
        report=_report(
            system_network__connect={"declared": "require", "findings": [_finding("api.py", 18), _finding("geo.py", 9)], "basis": "resolved_call"},
            system_fs__read={"declared": "require", "findings": [], "basis": "declared_only"},
            plugin_sdk_main_agent_memory__read={"declared": "ask", "findings": [_finding("profile.py", 31)], "basis": "resolved_call"},
            system_env__read={"declared": None, "findings": [_finding("config.py", 12, "resolved_reference"), _finding("config.py", 13, "resolved_reference")], "basis": "resolved_reference"},
            system_fs__write={"declared": None, "findings": [_finding("cache.py", 3, "suffix_match")], "basis": "suffix_match"},
        ),
    )


def test_panel_reconciles_declaration_and_scan(env):
    _weather(env)
    env.sources["weather"] = MARKET
    env.store.decide("weather", CONNECT, "granted", source=MARKET)
    env.store.decide("weather", FS_READ, "granted", source=MARKET)
    env.store.decide("weather", MEMORY, "granted", condition="anytime", source=MARKET)

    panel = permission_panel.plugin_panel("weather", index=env.index, locale="en")

    rows = {row["permission"]: row for row in panel["rows"]}
    assert rows[CONNECT]["reconcile"] == "matched"
    assert rows[ENV]["reconcile"] == "undeclared"
    assert rows[FS_READ]["reconcile"] == "unscanned"
    assert rows[PUSH]["reconcile"] == "unscanned"
    assert rows[CONNECT]["scan"] == {"files": 2, "sites": 2, "basis": "resolved_call", "possible_only": False}
    assert rows[FS_WRITE]["scan"]["possible_only"] is True
    assert rows[CONNECT]["declared"]["hosts"] == ["api.example.com"]
    assert rows[FS_READ]["declared"]["reason"] == "import"
    assert rows[MEMORY]["condition"] == "anytime" and rows[MEMORY]["condition_basis"] == "plugin_reported"
    assert rows[PUSH]["enforced"] is False
    # Ordered by tier, then by catalogue order.
    assert [row["tier"] for row in panel["rows"]] == sorted(
        (row["tier"] for row in panel["rows"]), key=catalog.tier_rank
    )
    assert panel["counts"] == {"total": 6, "granted": 3, "denied": 0, "undecided": 3, "undeclared_found": 2}
    assert {t["tier"]: (t["count"], t["collapsed"]) for t in panel["tiers"]} == {
        "high": (4, False), "medium": (2, False), "low": (0, False),
    }
    assert panel["source"] == {"channel": "market", "fingerprint8": "abcdef01", "confirmed": True}


def test_panel_without_finished_scan_says_so(env):
    env.plugin("p", report={"status": "running"})
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[CONNECT]["reconcile"] == "scan_pending"
    assert rows[CONNECT]["scan"] is None


def test_panel_user_view_has_blind_spots_by_file_without_lines(env):
    _weather(env)
    panel = permission_panel.plugin_panel("weather", index=env.index)

    assert panel["blind_spots"] == {
        "files": [{"file": "core/compat.py", "count": 1, "types": {"native_loader": 1}, "high_risk": True}],
        "counted": 1,
        "not_analyzed_files": 7,
    }
    assert "line" not in json.dumps(panel["blind_spots"])
    assert panel["developer"]["blind_spots"] == [{"type": "native_loader", "file": "core/compat.py", "line": 7}]
    assert panel["developer"]["findings"][ENV][0]["line"] == 12
    assert set(panel["developer"]["manifest_permissions"]) == {"require", "ask"}


def test_panel_marks_legacy_approvals_and_resets(env):
    env.plugin("old", manifest=None, report=_report(
        plugin_sdk_main_agent_memory__read={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.store.apply_legacy_decision("old", "approved", ["memory.read"], source=MARKET)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("old", index=env.index)["rows"]}
    assert rows[MEMORY]["legacy_any"] is True
    assert permission_panel.plugin_panel("old", index=env.index)["grants_reset"] is None

    env.sources["old"] = MANUAL
    panel = permission_panel.plugin_panel("old", index=env.index)
    assert panel["grants_reset"]["reason"] == "source_changed"
    assert panel["counts"]["granted"] == 0


def test_panel_last_used_and_unused_30_days(env, monkeypatch):
    _weather(env)
    env.store.decide("weather", CONNECT, "granted", source=MARKET)
    env.store.decide("weather", FS_READ, "granted", source=MARKET)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    record = env.store.read("weather")
    for entry in record["permissions"].values():
        entry["decided_at"] = old
    env.store.restore("weather", record)
    now = datetime.now(timezone.utc)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_system_use("weather", CONNECT, ts=(now - timedelta(days=2)).isoformat()))

    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[CONNECT]["last_used"]["outcome"] == "allowed"
    assert rows[CONNECT]["unused_30d"] is False
    assert rows[FS_READ]["unused_30d"] is True
    assert rows[ENV]["unused_30d"] is None  # not granted


def test_unused_is_unknown_while_the_history_is_short(env):
    _weather(env)
    env.store.decide("weather", FS_READ, "granted", source=MARKET)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[FS_READ]["unused_30d"] is None


def test_pending_list(env):
    _weather(env)  # declared, nothing decided -> to confirm
    env.plugin("upgraded", report=_report())
    env.store.decide("upgraded", MEMORY, "granted", source=MARKET)
    env.plugin("legacy", manifest="[plugin]\nid='legacy'\n", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.index.observe(_system_use("legacy", SPAWN, verdict="would_deny", reason="undecided"))

    result = permission_panel.pending(index=env.index)

    assert result["to_confirm"] == [{"plugin_id": "weather", "items": [CONNECT, FS_WRITE, ENV, FS_READ]}]
    assert result["upgraded"] == [{"plugin_id": "upgraded", "items": [CONNECT, FS_READ]}]
    assert result["inferred"] == [{"plugin_id": "legacy", "permission": SPAWN}]
    assert [(row["plugin_id"], row["permission"], row["count"]) for row in result["first_use"]] == [("legacy", SPAWN, 1)]


def _undeclared(env, pid="legacy", manifest="[plugin]\nid='{pid}'\n", **found):
    env.plugin(pid, manifest=manifest, report=_report(
        **{key: {"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"} for key in found}
    ))


def test_undeclared_high_tier_items_are_asked_before_a_start(env):
    _undeclared(
        env,
        system_fs__write=True, system_process__spawn=True, system_fs__read=True,
        plugin_sdk_main_agent_messages__push=True, plugin_sdk_models__invoke=True,
    )

    result = permission_panel.pending(index=env.index)

    assert result["inferred_high"] == [{"plugin_id": "legacy", "items": [FS_WRITE, SPAWN]}]
    # The privacy page lists every inferred item as before, and asks nothing more.
    assert sorted(row["permission"] for row in result["inferred"]) == sorted([FS_WRITE, SPAWN, FS_READ, PUSH, MODELS])
    assert result["to_confirm"] == [] and result["upgraded"] == []

    env.store.decide("legacy", SPAWN, "granted")
    assert permission_panel.pending(index=env.index)["inferred_high"] == [{"plugin_id": "legacy", "items": [FS_WRITE]}]
    env.store.decide("legacy", FS_WRITE, "denied")
    result = permission_panel.pending(index=env.index)
    assert result["inferred_high"] == []
    assert sorted(row["permission"] for row in result["inferred"]) == sorted([FS_READ, PUSH, MODELS])


def test_undeclared_with_no_manifest_is_asked_too(env):
    _undeclared(env, manifest=None, system_env__read=True)
    assert permission_panel.pending(index=env.index)["inferred_high"] == [{"plugin_id": "legacy", "items": [ENV]}]


def test_undeclared_medium_and_low_items_are_not_asked_before_a_start(env):
    _undeclared(env, system_fs__read=True, plugin_sdk_main_agent_messages__push=True, system_network__listen=True)

    result = permission_panel.pending(index=env.index)

    assert result["inferred_high"] == []
    assert sorted(row["permission"] for row in result["inferred"]) == sorted([FS_READ, PUSH, LISTEN])


def test_declared_plugins_are_not_in_the_inferred_start_list(env):
    _weather(env)  # declared: its undeclared high items are asked in to_confirm
    env.plugin("upgraded", report=_report())
    env.store.decide("upgraded", MEMORY, "granted", source=MARKET)

    result = permission_panel.pending(index=env.index)

    assert result["inferred_high"] == []
    assert result["to_confirm"] == [{"plugin_id": "weather", "items": [CONNECT, FS_WRITE, ENV, FS_READ]}]
    assert result["upgraded"] == [{"plugin_id": "upgraded", "items": [CONNECT, FS_READ]}]
    assert result["inferred"] == []


def test_inferred_start_list_is_not_counted_on_the_privacy_page(env):
    _undeclared(env, system_fs__write=True, system_fs__read=True)

    overview = permission_panel.privacy_overview(index=env.index)

    assert overview["pending"] == {"to_confirm": 0, "upgraded": 0, "inferred": 2, "first_use": 0}


def test_first_use_is_dropped_once_decided(env):
    env.plugin("legacy", manifest=None, report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.index.observe(_system_use("legacy", SPAWN, verdict="would_deny", reason="undecided"))
    env.store.decide("legacy", SPAWN, "denied")
    assert permission_panel.pending(index=env.index)["first_use"] == []


def test_privacy_overview_groups_and_combinations(env):
    _weather(env)
    env.store.decide("weather", CONNECT, "granted", source=MARKET)
    env.store.decide("weather", MEMORY, "granted", source=MARKET)
    env.plugin("diary", report=_report())
    env.store.decide("diary", MEMORY, "granted", source=MARKET)
    env.index.observe(_decision("diary", MEMORY))

    overview = permission_panel.privacy_overview(index=env.index)

    groups = {row["group"]: row for row in overview["groups"]}
    assert groups["memory"]["plugins"] == 2
    assert groups["memory"]["latest"]["plugin_id"] == "diary"
    assert groups["memory"]["partial_block"] is True
    # Disclosure-only: declaring it is enough to be able to use it.
    assert groups["messages"]["plugins"] == 2
    assert groups["process_env"]["plugins"] == 1  # weather reads env (found), not enforced
    assert groups["network"]["plugins"] == 1
    assert overview["combos"] == [{"plugin_id": "weather", "reads": [MEMORY], "sends": [CONNECT]}]
    assert overview["pending"]["upgraded"] == 2


def test_privacy_group_detail_lists_plugins_and_recent_records(env):
    _weather(env)
    env.store.decide("weather", MEMORY, "granted", condition="anytime", source=MARKET)
    env.store.apply_legacy_decision("weather", "approved", ["memory.read"], source=MARKET)
    env.index.observe(_decision("weather", MEMORY))
    env.index.observe(_decision("translate", MEMORY, verdict="would_deny", reason="not_declared"))

    detail = permission_panel.privacy_group("memory", index=env.index)

    plugins = {row["plugin_id"]: row for row in detail["plugins"]}
    assert plugins["weather"]["has_permission"] is True
    assert plugins["weather"]["items"][0]["uses_7d"] == 1
    assert plugins["translate"]["has_permission"] is False and plugins["translate"]["installed"] is False
    assert [row["outcome"] for row in detail["recent"]] == ["would_block", "allowed"] or [
        row["outcome"] for row in detail["recent"]
    ] == ["allowed", "would_block"]
    assert detail["partial_block"] is True


def test_privacy_group_recent_records_carry_how_many_uses_they_stand_for(env):
    _weather(env)
    env.index.observe(_decision("weather", MEMORY))
    env.index.observe({"ts": _ts(), "kind": "allow_summary", "call_id": "c1", "target": "weather", "counts": {MEMORY: 10}})

    detail = permission_panel.privacy_group("memory", index=env.index)

    assert sorted(row["count"] for row in detail["recent"]) == [1, 10]


def test_unknown_group_and_plugin_are_404(env):
    from plugin.server.domain.errors import ServerDomainError

    with pytest.raises(ServerDomainError) as group:
        permission_panel.privacy_group("nope", index=env.index)
    assert group.value.status_code == 404
    with pytest.raises(ServerDomainError) as plugin:
        permission_panel.plugin_panel("nope", index=env.index)
    assert plugin.value.code == "PLUGIN_NOT_FOUND"


# ---------------------------------------------------------------------------
# Decision routes
# ---------------------------------------------------------------------------


async def _call(method: str, path: str, body=None, params=None):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from plugin.server.infrastructure.mutation_auth import require_plugin_token_mutation_access
    from plugin.server.routes import plugin_permissions as routes

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[require_plugin_token_mutation_access] = lambda: None
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        return await client.request(method, path, json=body, params=params)


@pytest.mark.asyncio
async def test_put_and_delete_decide_one_permission(env):
    _weather(env)

    put = await _call("PUT", f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "granted"})
    assert put.status_code == 200, put.text
    rows = {row["permission"]: row for row in put.json()["rows"]}
    assert rows[CONNECT]["state"] == "granted" and rows[CONNECT]["condition"] == "in_use"

    deleted = await _call("DELETE", f"/plugin-permissions/plugins/weather/permissions/{CONNECT}")
    assert deleted.status_code == 200
    assert {row["permission"]: row for row in deleted.json()["rows"]}[CONNECT]["state"] == "undecided"


@pytest.mark.asyncio
async def test_anytime_needs_a_declared_background(env):
    _weather(env)

    # An asked permission without ``background = true``.
    refused = await _call(
        "PUT", f"/plugin-permissions/plugins/weather/permissions/{PUSH}", {"state": "granted", "condition": "anytime"}
    )
    assert refused.status_code == 422
    assert refused.headers["X-Error-Code"] == "PERMISSION_BACKGROUND_NOT_DECLARED"

    allowed = await _call(
        "PUT", f"/plugin-permissions/plugins/weather/permissions/{MEMORY}", {"state": "granted", "condition": "anytime"}
    )
    assert allowed.status_code == 200
    # A required permission covers background use; it has no ``background`` key.
    required = await _call(
        "PUT", f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "granted", "condition": "anytime"}
    )
    assert required.status_code == 200, required.text
    assert env.store.read("weather")["permissions"][CONNECT]["condition"] == "anytime"


@pytest.mark.asyncio
async def test_anytime_is_allowed_for_inferred_items(env):
    env.plugin("legacy", manifest=None, report=_report())
    response = await _call(
        "PUT", f"/plugin-permissions/plugins/legacy/permissions/{SPAWN}", {"state": "granted", "condition": "anytime"}
    )
    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        (f"/plugin-permissions/plugins/nope/permissions/{CONNECT}", {"state": "granted"}, 404),
        ("/plugin-permissions/plugins/weather/permissions/bogus", {"state": "granted"}, 404),
        (f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "once"}, 422),
    ],
)
async def test_put_rejects_unknown_input(env, path, body, status):
    _weather(env)
    response = await _call("PUT", path, body)
    assert response.status_code == status
    assert env.store.read("weather") == {}


@pytest.mark.asyncio
async def test_read_routes_respond(env):
    _weather(env)
    for path in ("/plugin-permissions/catalog", "/plugin-permissions/pending", "/plugin-permissions/privacy",
                 "/plugin-permissions/privacy/memory", "/plugin-permissions/plugins/weather/panel",
                 "/plugin-permissions/plugins/weather/audit"):
        response = await _call("GET", path)
        assert response.status_code == 200, (path, response.text)


def test_writes_require_the_token():
    from plugin.server.infrastructure.mutation_auth import require_plugin_token_mutation_access
    from plugin.server.routes import plugin_permissions as routes

    for route in routes.router.routes:
        if route.methods & {"PUT", "DELETE", "POST"}:
            assert any(
                dep.call is require_plugin_token_mutation_access for dep in route.dependant.dependencies
            ), route.path


def test_legacy_denied_record_reads_as_denied_in_the_panel(env):
    env.plugin("d", manifest=None, report=_report(
        plugin_sdk_main_agent_memory__read={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.store.apply_legacy_decision("d", "denied", source=MARKET)
    assert env.store.read("d")[LEGACY_DENIED]
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("d", index=env.index)["rows"]}
    assert rows[MEMORY]["state"] == "denied"


def test_recent_memory_stays_bounded(tmp_path):
    index = _index(tmp_path)
    for minute in range(500):
        index.observe(_decision("a", MEMORY, ts=_ts(timedelta(minutes=minute))))
    assert len(index._recent[MEMORY]) <= 2 * 50


def test_undeclared_non_system_item_needs_confirmation(env):
    env.plugin("p", report=_report(
        plugin_sdk_models__invoke={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    items = permission_panel.pending(index=env.index)["to_confirm"][0]["items"]
    assert MODELS in items
    # A declared ask item that is not a system one is asked on first use instead.
    assert MEMORY not in items


def test_recent_grant_is_not_unused(env):
    _weather(env)
    env.store.decide("weather", FS_READ, "granted", source=MARKET)
    env.index.observe({"ts": (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[FS_READ]["unused_30d"] is False


def test_fs_findings_are_possible_only_even_when_resolved(env):
    env.plugin("p", report=_report(
        system_fs__write={"declared": None, "findings": [_finding("a.py", 1, "resolved_call")], "basis": "resolved_call"},
    ))
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[FS_WRITE]["scan"]["possible_only"] is True


def test_inferred_lists_only_undecided_items(env):
    env.plugin("legacy", manifest=None, report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
        system_network__connect={"declared": None, "findings": [_finding("a.py", 2)], "basis": "resolved_call"},
    ))
    env.store.decide("legacy", CONNECT, "granted")
    assert permission_panel.pending(index=env.index)["inferred"] == [{"plugin_id": "legacy", "permission": SPAWN}]


def test_host_side_first_use_reaches_the_pending_list(env):
    """A real gate entry: reason self_not_approved, never "undecided"."""
    from plugin.server.application.plugins import call_audit, capability_gate

    env.plugin("p", report=_report())
    observed = []
    call_audit.add_observer(observed.append)
    try:
        capability_gate._last_written.clear()
        capability_gate.check("p", None, MEMORY, "MEMORY_QUERY")
    finally:
        call_audit.remove_observer(observed.append)
    decisions = [entry for entry in observed if entry.get("kind") == "decision"]
    assert decisions and decisions[0]["reason"] == "self_not_approved"
    for entry in decisions:
        env.index.observe(entry)

    first_use = permission_panel.pending(index=env.index)["first_use"]
    assert [(row["plugin_id"], row["permission"]) for row in first_use] == [("p", MEMORY)]


def test_first_use_of_an_unseen_permission_is_listed_and_shown(env):
    """Neither declared nor found by the scan (e.g. behind ctypes)."""
    env.plugin("p", report=_report())
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided"))

    assert [row["permission"] for row in permission_panel.pending(index=env.index)["first_use"]] == [SPAWN]
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[SPAWN]["reconcile"] is None and rows[SPAWN]["last_used"]["outcome"] == "would_block"


def test_unattributed_allowed_use_is_audited(monkeypatch):
    from plugin.server.application.plugins import call_audit, capability_gate

    monkeypatch.setattr(capability_gate, "granted_capabilities", lambda _pid: (frozenset({MEMORY}), True))
    observed = []
    call_audit.add_observer(observed.append)
    try:
        capability_gate._last_written.clear()
        decision = capability_gate.check("timer_plugin", None, MEMORY, "MEMORY_QUERY")
        capability_gate.check("timer_plugin", None, MEMORY, "MEMORY_QUERY")  # deduplicated
    finally:
        call_audit.remove_observer(observed.append)
    assert decision.allowed
    entries = [entry for entry in observed if entry.get("kind") == "decision"]
    assert len(entries) == 1
    assert entries[0]["verdict"] == "allow" and "unattributed" in entries[0]["flags"]


def test_reset_only_stub_drops_the_old_source(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.drop_grants("x")
    assert store.read("x")["source"] is None
    # A decision while the new source is unknown survives its first binding.
    store.decide("x", CONNECT, "granted", source=None)
    record = store.sync_source("x", MANUAL)
    assert CONNECT in record["permissions"]


def test_explicit_undecided_entries_are_no_reset(store):
    store.apply_legacy_decision("x", "denied", source=MARKET)
    store.clear("x", MEMORY)  # explicit undecided entry on a legacy_denied record
    record = store.sync_source("x", MANUAL)
    assert GRANTS_RESET not in record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "body"),
    [("PUT", {"state": "granted"}), ("PUT", {"state": "denied"}), ("DELETE", None)],
)
async def test_only_a_grant_route_lifts_a_whole_plugin_denial(env, method, body):
    from plugin.server.application.plugins import consent_service

    _weather(env)
    env.store.apply_legacy_decision("weather", "denied")
    assert consent_service.denied_plugin_ids(["weather"]) == {"weather"}

    response = await _call(method, f"/plugin-permissions/plugins/weather/permissions/{MEMORY}", body)

    assert response.status_code == 200, response.text
    lifted = body == {"state": "granted"}
    assert consent_service.denied_plugin_ids(["weather"]) == (set() if lifted else {"weather"})
    rows = {row["permission"]: row for row in response.json()["rows"]}
    # Only the decided permission changed; the rest of the denial stands.
    assert rows[CONVERSATIONS]["state"] == "denied"
    assert rows[MEMORY]["state"] == (body or {}).get("state", "undecided")


@pytest.mark.asyncio
async def test_refusing_with_anytime_is_not_checked(env):
    _weather(env)
    response = await _call(
        "PUT", f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "denied", "condition": "anytime"}
    )
    assert response.status_code == 200


def test_laundering_allowance_is_counted(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, flags=["possible_laundering"], call_id="c1"))
    assert index.count("a", MEMORY, 1) == 1


@pytest.mark.asyncio
async def test_refusals_before_the_users_choice_leave_the_pending_list(env):
    env.plugin("p", report=_report())
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided"))
    assert permission_panel.pending(index=env.index)["first_use"]

    await _call("PUT", f"/plugin-permissions/plugins/p/permissions/{SPAWN}", {"state": "denied"})
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert permission_panel.pending(index=env.index)["first_use"] == []

    later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=later))
    assert len(permission_panel.pending(index=env.index)["first_use"]) == 1


def test_refusals_older_than_the_stored_decision_are_ignored(env):
    """After a restart the index is rebuilt from the files: the stored
    decision time still hides older refusals."""
    env.plugin("p", report=_report())
    env.index.observe(_decision("p", MEMORY, verdict="would_deny", reason="self_not_approved",
                                ts=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()))
    env.store.apply_legacy_decision("p", "denied", source=MARKET)
    env.store.clear("p", MEMORY)  # explicit undecided entry with a time
    assert permission_panel.pending(index=env.index)["first_use"] == []


@pytest.mark.parametrize(
    ("target", "host"),
    [
        ("api.example.com(93.184.216.34):443", "api.example.com"),
        ("天气.example(1.2.3.4):80", "天气.example"),
        ("averyveryl…(1.2.3.4):443", "averyveryl…"),
        ("93.184.216.34:443", "93.184.216.34"),
        ("[2001:db8::1]:443", "[2001:db8::1]"),
        ("api.example.com", "api.example.com"),
        ("https://api.example.com/path?q=1", None),
        ("api.example.com/path", None),
        ("api.example.com:443/x", None),
        ("a b", None),
        ("<invalid>", None),
        ("", None),
    ],
)
def test_network_target_keeps_the_host_only(target, host):
    from plugin.server.application.plugins.permission_usage import network_host

    assert network_host(target) == host


def test_daily_counts_are_bounded(tmp_path):
    index = _index(tmp_path)
    for day in range(200):
        index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=day))))
    assert len(index._daily[("a", MEMORY)]) <= 32
    assert index.count("a", MEMORY, 30) == 30


def test_indexed_network_target_is_the_host_only(tmp_path):
    index = _index(tmp_path)
    index.observe(_system_use("a", CONNECT, target="api.example.com/secret?token=1"))
    index.observe(_system_use("b", CONNECT, target="api.example.com(1.2.3.4):443"))
    assert index.last_use("a", CONNECT).target is None
    assert [use.target for use in index.recent([CONNECT])] == ["api.example.com", None] or [
        use.target for use in index.recent([CONNECT])
    ] == [None, "api.example.com"]


def test_uses_older_than_the_kept_days_get_no_bucket(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=40))))
    assert ("a", MEMORY) not in index._daily
    assert index.last_use("a", MEMORY) is not None


def test_buckets_are_pruned_as_time_moves_on(tmp_path):
    clock = {"now": NOW}
    index = UsageIndex(now=lambda: clock["now"], directory=str(tmp_path))
    for day in range(31):
        index.observe(_decision("a", MEMORY, ts=(NOW - timedelta(days=day)).isoformat()))
    clock["now"] = NOW + timedelta(days=40)
    for day in range(3):
        index.observe(_decision("a", MEMORY, ts=(clock["now"] - timedelta(days=day)).isoformat()))
    assert len(index._daily[("a", MEMORY)]) <= 32



def test_history_counts_only_from_a_coverage_start(tmp_path):
    """Entries from before complete recording began do not prove 30 days."""
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=60))))
    assert index.history_since() is None and index.covers_days(30) is False

    index.observe({"ts": _ts(timedelta(days=10)), "kind": "usage_coverage_start"})
    assert index.history_since() == NOW - timedelta(days=10)
    assert index.covers_days(30) is False


def test_coverage_start_is_recorded_in_the_audit(monkeypatch):
    from plugin.server.application.plugins import permission_usage

    seen = []
    call_audit.add_observer(seen.append)
    monkeypatch.setattr(call_audit, "_audit_logger_locked", lambda: None)
    try:
        permission_usage.record_coverage_start()
    finally:
        call_audit.remove_observer(seen.append)
    assert [entry["kind"] for entry in seen] == ["usage_coverage_start"]


def test_latest_is_the_newest_use_not_a_refused_attempt(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(hours=1))))
    index.observe(_decision("b", MEMORY, verdict="would_deny", enforcing=True, reason="self_not_approved"))
    assert index.latest([MEMORY]).plugin_id == "a"


def test_cleared_permission_keeps_old_refusals_out_after_a_restart(env):
    env.plugin("p", report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.store.decide("p", SPAWN, "granted")
    env.store.clear("p", SPAWN)
    # Rebuilt from the files after a restart: the refusal is seen again.
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert permission_panel.pending(index=env.index)["first_use"] == []


def test_master_switch_off_counts_undecided_items_as_usable(env, monkeypatch):
    _weather(env)
    monkeypatch.setattr(permission_panel, "_checks_off", lambda: True)
    overview = permission_panel.privacy_overview(index=env.index)
    groups = {row["group"]: row["plugins"] for row in overview["groups"]}
    assert groups["memory"] == 1 and groups["network"] == 1
    assert overview["combos"] == [{"plugin_id": "weather", "reads": [MEMORY], "sends": [CONNECT]}]


@pytest.mark.parametrize(
    ("status", "reconcile"),
    [("queued", "scan_pending"), ("running", "scan_pending"), ("failed", "scan_unavailable"),
     ("unavailable", "scan_unavailable")],
)
def test_declared_rows_without_a_finished_scan(env, status, reconcile):
    env.plugin("p", report={"status": status})
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[CONNECT]["reconcile"] == reconcile


def test_panel_verifies_the_scan_and_queues_a_stale_one(env, monkeypatch):
    env.plugin("p")
    calls, scheduled = [], []

    def read_report(pid, root, version, verify_revision=True):
        calls.append(verify_revision)
        return {"status": "queued"} if scheduled else {"status": "unavailable"}

    monkeypatch.setattr(permission_panel, "read_report", read_report)
    monkeypatch.setattr(permission_panel, "schedule_analysis", scheduled.append)

    panel = permission_panel.plugin_panel("p", index=env.index)

    assert calls == [True, False] and scheduled == ["p"]
    assert panel["analysis"]["status"] == "queued"
    calls.clear()
    permission_panel.privacy_overview(index=env.index)
    assert calls == [False]  # the all-plugin views do not walk every tree


@pytest.mark.asyncio
async def test_disclosure_only_permission_cannot_be_refused(env):
    _weather(env)
    refused = await _call("PUT", f"/plugin-permissions/plugins/weather/permissions/{PUSH}", {"state": "denied"})
    assert refused.status_code == 422
    assert refused.headers["X-Error-Code"] == "PERMISSION_NOT_REFUSABLE"
    assert env.store.read("weather") == {}
    granted = await _call("PUT", f"/plugin-permissions/plugins/weather/permissions/{PUSH}", {"state": "granted"})
    assert granted.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_busy_operation_lock_answers_in_the_module_error_shape(env, monkeypatch, method):
    from plugin.server.application.plugins.operation_lock import PluginOperationBusy
    from plugin.server.routes import plugin_permissions as routes

    async def busy(*_args, **_kwargs):
        raise PluginOperationBusy()

    monkeypatch.setattr(routes, "_decide" if method == "PUT" else "_clear", busy)
    _weather(env)
    response = await _call(method, f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "granted"})
    assert response.status_code == 409
    assert response.headers["X-Error-Code"] == "PLUGIN_OPERATION_BUSY"
    assert response.json()["detail"]["code"] == "PLUGIN_OPERATION_BUSY"
    assert response.json()["detail"]["details"] == {}


def test_a_changed_source_is_asked_in_full_like_a_new_plugin(env):
    _weather(env)
    env.sources["weather"] = MARKET
    env.store.decide("weather", CONNECT, "granted", source=MARKET)
    env.store.sync_source("weather", PluginSource("market", "other-market-id"))

    result = permission_panel.pending(index=env.index)

    assert [row["plugin_id"] for row in result["to_confirm"]] == ["weather"]
    assert result["upgraded"] == []
    assert permission_panel.plugin_panel("weather", index=env.index)["grants_reset"]["reason"] == "source_changed"


def test_a_whole_plugin_denial_covers_permissions_set_back_to_undecided(env):
    env.plugin("p", manifest=None, report=_report(
        plugin_sdk_main_agent_memory__read={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
        plugin_sdk_main_agent_conversations__read={"declared": None, "findings": [_finding("a.py", 2)], "basis": "resolved_call"},
    ))
    env.store.decide("p", MEMORY, "granted")
    env.store.decide("p", SPAWN, "granted")
    env.store.clear("p", MEMORY)
    env.store.clear("p", SPAWN)

    env.store.apply_legacy_decision("p", "denied")

    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[MEMORY]["state"] == "denied" and rows[CONVERSATIONS]["state"] == "denied"
    # Outside what the dialog decides: the user's own choice stays.
    assert env.store.read("p")["permissions"][SPAWN]["state"] == "undecided"


def test_refusals_from_before_a_source_change_stay_answered_after_a_restart(env):
    env.plugin("p", report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.store.decide("p", SPAWN, "granted", source=PluginSource("market", "m-1"))
    env.store.sync_source("p", PluginSource("market", "m-2"))
    env.sources["p"] = PluginSource("market", "m-2")
    # Rebuilt from the files after a restart: the old code's refusal.
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert permission_panel.pending(index=env.index)["first_use"] == []

    later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=later))
    assert [row["permission"] for row in permission_panel.pending(index=env.index)["first_use"]] == [SPAWN]


def test_a_withdrawn_whole_plugin_denial_keeps_earlier_refusals_answered(env):
    env.plugin("p", manifest=None, report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.store.decide("p", MEMORY, "granted")
    env.store.clear("p", MEMORY)
    env.store.apply_legacy_decision("p", "denied")
    env.store.apply_legacy_decision("p", None)  # revoked: undecided again
    env.index.observe(_decision("p", MEMORY, verdict="would_deny", reason="self_not_approved", ts=before))
    assert permission_panel.pending(index=env.index)["first_use"] == []


def test_a_legacy_decision_time_does_not_answer_other_permissions(env):
    env.plugin("p", manifest=None, report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.store.apply_legacy_decision("p", "approved", ["memory.read"])
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert [row["permission"] for row in permission_panel.pending(index=env.index)["first_use"]] == [SPAWN]


def test_an_unsaved_reset_shows_no_moving_time(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    first = store.view("x", MANUAL)[GRANTS_RESET]
    assert first == {"at": None, "reason": "source_changed"}
    assert store.view("x", MANUAL)[GRANTS_RESET] == first
    assert permission_panel._grants_reset(store.view("x", MANUAL)) == first


def test_clearing_a_permission_a_whole_plugin_denial_does_not_cover_writes_nothing(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.sync_source("x", MANUAL)  # reset
    store.apply_legacy_decision("x", "denied", source=MANUAL)
    store.decide("x", CONNECT, "granted", source=MANUAL)
    store.sync_source("x", MARKET)  # reset again
    before = store.read("x")
    assert GRANTS_RESET in before

    store.clear("x", FS_READ, source=MARKET)  # no legacy name: undecided already

    assert store.read("x") == before


def test_forgetting_a_refusal_does_not_read_the_audit_files(tmp_path):
    index = _index(tmp_path)
    index.forget_refused("a", MEMORY)
    assert index._seeded is False


def test_a_reset_with_a_kept_denial_is_still_asked_in_full(env):
    _weather(env)
    env.store.apply_legacy_decision("weather", "denied", source=MARKET)
    env.store.decide("weather", SPAWN, "granted", source=MARKET)
    env.sources["weather"] = MANUAL
    env.store.sync_source("weather", MANUAL)  # keeps legacy_denied, resets the rest
    result = permission_panel.pending(index=env.index)
    assert [row["plugin_id"] for row in result["to_confirm"]] == ["weather"]
    assert result["upgraded"] == []


def test_an_approval_answers_only_what_it_granted(env):
    env.plugin("p", manifest=None, report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.index.observe(_decision("p", CONVERSATIONS, verdict="would_deny", reason="self_not_approved", ts=before))
    env.store.apply_legacy_decision("p", "approved", ["memory.read"])
    assert [row["permission"] for row in permission_panel.pending(index=env.index)["first_use"]] == [CONVERSATIONS]


def test_an_unsaved_source_change_does_not_move_the_cutoff(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    assert "source_changed_at" not in store.view("x", MANUAL)
    store.sync_source("x", MANUAL)
    saved = store.read("x")["source_changed_at"]
    store.decide("x", MEMORY, "granted", source=MANUAL)
    assert store.view("x", MARKET)["source_changed_at"] == saved


def test_dropping_grants_keeps_a_cutoff_for_the_old_code(env):
    env.plugin("p", report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.store.decide("p", SPAWN, "granted")
    env.store.drop_grants("p")
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert permission_panel.pending(index=env.index)["first_use"] == []


def test_clearing_after_a_source_change_applies_it_first(env):
    """A legacy denial kept over a source change: the cleared item reads
    undecided under the new source, and the change is saved."""
    env.plugin("p", manifest=None, report=_report(
        plugin_sdk_main_agent_memory__read={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.sources["p"] = MARKET
    env.store.apply_legacy_decision("p", "denied", source=MARKET)
    env.store.decide("p", MEMORY, "granted", source=MARKET)
    env.store.clear("p", MEMORY, source=MARKET)  # explicit undecided entry
    env.store.decide("p", SPAWN, "granted", source=MARKET)
    env.sources["p"] = MANUAL  # not started yet from the new source
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[MEMORY]["state"] == "denied"  # the kept denial, under the new source

    record = env.store.clear("p", MEMORY, source=MANUAL)

    assert record["source"] == MANUAL.to_dict()
    assert SPAWN not in record["permissions"]  # the old source's grant is gone
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("p", index=env.index)["rows"]}
    assert rows[MEMORY]["state"] == "undecided"
    assert env.store.read("p")["source"] == MANUAL.to_dict()


def test_a_clear_that_changes_nothing_still_writes_nothing_under_the_same_source(store):
    store.decide("x", MEMORY, "granted", source=MARKET)
    store.clear("x", MEMORY, source=MARKET)
    before = store.read("x")
    assert store.clear("x", MEMORY, source=MARKET) == before
    assert store.read("x") == before


def test_unused_is_unknown_for_permissions_whose_uses_are_not_audited(env):
    from plugin.server.application.plugins import capability_gate

    assert capability_gate.USAGE_AUDITED_PERMISSIONS == {MEMORY, CONVERSATIONS, PUSH, CONNECT, SPAWN, FS_READ, FS_WRITE, THEME_WRITE}
    _weather(env)
    env.store.decide("weather", MODELS, "granted", source=MARKET)
    env.store.decide("weather", FS_READ, "granted", source=MARKET)
    record = env.store.read("weather")
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    for entry in record["permissions"].values():
        entry["decided_at"] = old
    env.store.restore("weather", record)
    env.index.observe({"ts": (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})

    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[MODELS]["unused_30d"] is None and rows[MODELS]["usage_tracked"] is False
    assert rows[FS_READ]["unused_30d"] is True and rows[FS_READ]["usage_tracked"] is True


def test_a_plugin_seen_using_a_disclosure_only_permission_counts_in_the_privacy_page(env):
    env.plugin("quiet", manifest="[plugin]\nid='quiet'\n", report={"status": "unavailable"})
    env.index.observe(_decision("quiet", PUSH))

    groups = {row["group"]: row for row in permission_panel.privacy_overview(index=env.index)["groups"]}
    assert groups["messages"]["plugins"] == 1
    plugins = {row["plugin_id"]: row for row in permission_panel.privacy_group("messages", index=env.index)["plugins"]}
    assert plugins["quiet"]["has_permission"] is True


@contextmanager
def _operation_running_elsewhere():
    """Another plugin operation holds the real operation file lock."""
    from plugin.server.application.plugins.operation_lock import hold_plugin_operation_file_lock

    taken, release = threading.Event(), threading.Event()

    def hold():
        with hold_plugin_operation_file_lock(None):
            taken.set()
            release.wait(10)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert taken.wait(5)
    try:
        yield
    finally:
        release.set()
        thread.join(5)


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setattr(permission_panel, "MANIFEST_LOCK_WAIT", 0.05)


@pytest.mark.asyncio
async def test_all_plugin_views_answer_while_another_operation_holds_the_lock(env, short_wait):
    _weather(env)
    assert permission_panel.pending(index=env.index)["to_confirm"]  # weather read once
    env.plugin("fresh", manifest="[plugin]\nid='fresh'\n", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    env.index.observe(_decision("fresh", PUSH))

    with _operation_running_elsewhere():
        response = await _call("GET", "/plugin-permissions/pending")
        overview = await _call("GET", "/plugin-permissions/privacy")
        detail = await _call("GET", "/plugin-permissions/privacy/messages")
        counted = permission_panel.privacy_overview(index=env.index)

    assert response.status_code == 200, response.text
    result = response.json()
    assert [row["plugin_id"] for row in result["to_confirm"]] == ["weather"]  # its copy read last
    # Not read yet: not taken as "declares nothing", so nothing inferred from the scan.
    assert result["incomplete"] == ["fresh"] and result["inferred"] == []
    assert overview.status_code == 200 and overview.json()["incomplete"] == ["fresh"]
    groups = {row["group"]: row for row in counted["groups"]}
    assert groups["messages"]["plugins"] == 2  # what was seen in use still counts
    assert detail.status_code == 200 and detail.json()["incomplete"] == ["fresh"]


@contextmanager
def _operation_ending_soon(seconds=0.1):
    from plugin.server.application.plugins.operation_lock import hold_plugin_operation_file_lock

    taken = threading.Event()

    def hold():
        with hold_plugin_operation_file_lock(None):
            taken.set()
            threading.Event().wait(seconds)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert taken.wait(5)
    try:
        yield
    finally:
        thread.join(5)


@pytest.mark.parametrize("view", ["pending", "panel"])
def test_a_short_operation_is_waited_for(env, monkeypatch, view):
    monkeypatch.setattr(permission_panel, "MANIFEST_LOCK_WAIT", 5.0)
    _weather(env)
    with _operation_ending_soon():
        if view == "pending":
            assert permission_panel.pending(index=env.index)["incomplete"] == []
        else:
            assert permission_panel.plugin_panel("weather", index=env.index)["manifest"] == "read"


def test_one_busy_read_ends_the_wait_for_the_rest_of_the_request(env, monkeypatch):
    budget = permission_panel._LockBudget(0.01)
    assert budget.wait() == permission_panel._MIN_LOCK_WAIT  # a short rest still waits briefly
    budget.spend(0.2)
    assert budget.wait() == 0.0  # spent: no new wait
    budget = permission_panel._LockBudget(1.0)
    budget.spend(0.4)
    assert budget.wait() == pytest.approx(0.6)
    monkeypatch.setattr(permission_panel, "MANIFEST_LOCK_WAIT", 0.05)
    monkeypatch.setattr(permission_panel, "_MIN_LOCK_WAIT", 0.05)
    for pid in ("a", "b", "c"):
        env.plugin(pid, report=_report())
    waits = []
    real = permission_panel.hold_plugin_operation_file_lock

    def recording(stop, *, timeout=None):
        waits.append(timeout)
        return real(stop, timeout=timeout)

    monkeypatch.setattr(permission_panel, "hold_plugin_operation_file_lock", recording)
    with _operation_running_elsewhere():
        assert permission_panel.pending(index=env.index)["incomplete"] == ["a", "b", "c"]
    assert waits[0] > 0 and waits[1:] == [0.0, 0.0]


def test_a_copy_of_an_earlier_version_is_not_served(env, short_wait):
    _weather(env)
    permission_panel.pending(index=env.index)
    env.metas["weather"]["version"] = "2.0"
    with _operation_running_elsewhere():
        result = permission_panel.pending(index=env.index)
    assert result["incomplete"] == ["weather"] and result["to_confirm"] == []


def test_panel_marks_a_manifest_it_could_not_read(env, short_wait):
    env.plugin("fresh", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    with _operation_running_elsewhere():
        panel = permission_panel.plugin_panel("fresh", index=env.index)
    assert panel["manifest"] == "unavailable" and panel["analysis"]["declarations"] == "unavailable"
    rows = {row["permission"]: row for row in panel["rows"]}
    assert rows[SPAWN]["reconcile"] is None and rows[SPAWN]["declared"] is None
    assert panel["counts"]["undeclared_found"] == 0
    assert permission_panel.plugin_panel("fresh", index=env.index)["manifest"] == "read"


def test_panel_reads_the_manifest_before_it_queues_a_scan(env, monkeypatch):
    order = []
    load = permission_panel._load_manifest
    monkeypatch.setattr(permission_panel, "_load_manifest", lambda root: order.append("manifest") or load(root))
    monkeypatch.setattr(permission_panel, "schedule_analysis", lambda pid: order.append("scan"))
    _weather(env)
    env.reports.pop("weather", None)
    permission_panel.plugin_panel("weather", index=env.index)
    assert order == ["manifest", "scan"]


@pytest.mark.asyncio
async def test_a_decision_reads_the_manifest_under_its_own_lock(env, short_wait):
    _weather(env)
    # Needs the declaration, read inside the decision's operation: busy
    # (409) if the held lock were not reused there.
    refused = await _call("PUT", f"/plugin-permissions/plugins/weather/permissions/{PUSH}",
                          {"state": "granted", "condition": "anytime"})
    assert refused.status_code == 422, refused.text
    granted = await _call("PUT", f"/plugin-permissions/plugins/weather/permissions/{MEMORY}",
                          {"state": "granted", "condition": "anytime"})
    assert granted.status_code == 200, granted.text
    assert granted.json()["manifest"] == "read"


def test_anytime_is_not_allowed_on_an_unread_declaration(env, short_wait):
    from plugin.server.domain.errors import ServerDomainError

    _weather(env)
    with _operation_running_elsewhere(), pytest.raises(ServerDomainError) as caught:
        permission_panel.check_condition_allowed("weather", CONNECT, "granted", "anytime")
    assert caught.value.code == "PLUGIN_MANIFEST_UNAVAILABLE" and caught.value.status_code == 503


@pytest.mark.asyncio
async def test_anytime_is_refused_before_saving_when_the_manifest_cannot_be_opened(env, monkeypatch):
    env.plugin("open", manifest="[plugin]\nid='open'\nversion='1.0'\n", report=_report())
    real_open = Path.open

    def failing_open(self, *args, **kwargs):
        if self.name == "plugin.toml":
            raise PermissionError("in use")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    response = await _call("PUT", f"/plugin-permissions/plugins/open/permissions/{SPAWN}",
                           {"state": "granted", "condition": "anytime"})
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "PLUGIN_MANIFEST_UNAVAILABLE"
    assert env.store.read("open") == {}
    # The views say so instead of reading "declares nothing".
    assert permission_panel.pending(index=env.index)["incomplete"] == ["open"]


def test_no_manifest_file_is_an_empty_declaration(tmp_path):
    assert permission_panel._load_manifest(tmp_path) == ({}, "read")


@pytest.mark.parametrize("step", ["stat", "open"])
def test_a_manifest_that_cannot_be_read_now_is_unavailable(tmp_path, monkeypatch, step):
    (tmp_path / "plugin.toml").write_text("[plugin]\nid='x'\n", encoding="utf-8")
    real = getattr(Path, step)

    def failing(self, *args, **kwargs):
        if self.name == "plugin.toml":
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, step, failing)
    assert permission_panel._load_manifest(tmp_path) == ({}, "unavailable")


@pytest.mark.parametrize("shape", ["directory", "damaged", "not_utf8", "oversized", "grown_after_stat"])
def test_a_manifest_the_host_cannot_use_is_unusable(tmp_path, monkeypatch, shape):
    path = tmp_path / "plugin.toml"
    if shape == "directory":
        path.mkdir()
    elif shape == "damaged":
        path.write_bytes(b"[plugin\nid=")
    elif shape == "not_utf8":
        path.write_bytes(b"\xff\xfe[plugin]")
    else:
        # Bytes, not text: the limit is in bytes and text mode would turn
        # each newline into two on Windows.
        content = b"[plugin]\nid='x'\n"
        monkeypatch.setattr(permission_panel, "_MAX_MANIFEST_BYTES", len(content))
        path.write_bytes(content + (b"#" * 40 if shape == "oversized" else b""))
        if shape == "grown_after_stat":
            assert path.stat().st_size == len(content)  # within the limit at the stat
            real_open = Path.open

            def growing_open(self, *args, **kwargs):
                if self.name == "plugin.toml":
                    with real_open(self, "ab") as stream:
                        stream.write(b"#" * 40)
                return real_open(self, *args, **kwargs)

            monkeypatch.setattr(Path, "open", growing_open)
    assert permission_panel._load_manifest(tmp_path) == ({}, "unusable")


def test_a_manifest_exactly_at_the_limit_is_read(tmp_path, monkeypatch):
    content = b"[plugin]\nid='x'\n"
    monkeypatch.setattr(permission_panel, "_MAX_MANIFEST_BYTES", len(content))
    (tmp_path / "plugin.toml").write_bytes(content)
    assert permission_panel._load_manifest(tmp_path) == ({"plugin": {"id": "x"}}, "read")


def test_an_unusable_manifest_still_shows_what_the_scan_found(env, monkeypatch):
    monkeypatch.setattr(permission_panel, "_MAX_MANIFEST_BYTES", 16)
    env.plugin("big", manifest="[plugin]\nid='big'\n" + "#" * 40 + "\n", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    result = permission_panel.pending(index=env.index)
    assert result["inferred"] == [{"plugin_id": "big", "permission": SPAWN}]
    assert result["incomplete"] == []
    panel = permission_panel.plugin_panel("big", index=env.index)
    assert panel["manifest"] == "unusable" and panel["analysis"]["declarations"] == "unusable"
    assert panel["counts"]["undeclared_found"] == 1


@pytest.mark.asyncio
async def test_anytime_is_refused_on_an_unusable_manifest(env):
    env.plugin("broken", manifest="[plugin\nid=", report=_report())
    response = await _call("PUT", f"/plugin-permissions/plugins/broken/permissions/{SPAWN}",
                           {"state": "granted", "condition": "anytime"})
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "PLUGIN_MANIFEST_UNUSABLE"
    assert env.store.read("broken") == {}
    allowed = await _call("PUT", f"/plugin-permissions/plugins/broken/permissions/{SPAWN}", {"state": "granted"})
    assert allowed.status_code == 200, allowed.text


def test_a_failed_read_drops_the_copy(env, short_wait):
    _weather(env)
    permission_panel.pending(index=env.index)
    (Path(env.metas["weather"]["config_path"])).write_text("[plugin\nid=", encoding="utf-8")
    assert permission_panel.pending(index=env.index)["incomplete"] == []  # read, unusable
    with _operation_running_elsewhere():
        assert permission_panel.pending(index=env.index)["incomplete"] == ["weather"]


def test_time_waited_for_the_lock_is_taken_from_the_budget(env, monkeypatch):
    from contextlib import contextmanager as _cm

    clock = {"now": 100.0}

    class Clock:
        @staticmethod
        def monotonic():
            return clock["now"]

    @_cm
    def lock(_stop, *, timeout=None):
        clock["now"] += 0.7  # the wait before the lock was granted
        yield

    monkeypatch.setattr(permission_panel, "time", Clock)
    monkeypatch.setattr(permission_panel, "hold_plugin_operation_file_lock", lock)
    _weather(env)
    budget = permission_panel._LockBudget(2.0)
    _manifest, status = permission_panel._read_manifest(Path(env.metas["weather"]["config_path"]).parent, "1.0", budget)
    assert status == "read" and budget.wait() == pytest.approx(1.3)


def test_views_answer_when_the_lock_file_cannot_be_opened(env, monkeypatch):
    _weather(env)
    assert permission_panel.pending(index=env.index)["to_confirm"]  # read once
    blocker = env.tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(blocker / ".plugin-operation.lock"))
    env.plugin("fresh", report=_report())
    result = permission_panel.pending(index=env.index)
    assert [row["plugin_id"] for row in result["to_confirm"]] == ["weather"]  # its copy read last
    assert result["incomplete"] == ["fresh"]


def test_the_copy_is_kept_under_the_version_the_file_states(env, short_wait):
    _weather(env)
    env.metas["weather"]["version"] = "0.9"  # the registry has not caught up with an update yet
    permission_panel.pending(index=env.index)
    with _operation_running_elsewhere():
        assert permission_panel.pending(index=env.index)["incomplete"] == ["weather"]
    env.metas["weather"]["version"] = "1.0"
    with _operation_running_elsewhere():
        assert permission_panel.pending(index=env.index)["incomplete"] == []


def test_a_changed_response_does_not_change_the_copy(env, short_wait):
    _weather(env)
    permission_panel.plugin_panel("weather", index=env.index)["developer"]["manifest_permissions"].clear()
    with _operation_running_elsewhere():
        panel = permission_panel.plugin_panel("weather", index=env.index)
    assert panel["manifest"] == "cached"
    assert panel["developer"]["manifest_permissions"]["require"]
    panel["developer"]["manifest_permissions"].clear()
    with _operation_running_elsewhere():
        assert permission_panel.plugin_panel("weather", index=env.index)["developer"]["manifest_permissions"]


def test_usage_tracked_is_in_the_privacy_group_items(env):
    _weather(env)
    env.store.decide("weather", MEMORY, "granted", source=MARKET)
    env.index.observe(_decision("gone", MEMORY))
    detail = permission_panel.privacy_group("memory", index=env.index)
    items = {row["plugin_id"]: row["items"][0] for row in detail["plugins"]}
    assert items["weather"]["usage_tracked"] is True and items["gone"]["usage_tracked"] is True
    env.plugin("writer", manifest='[plugin]\nid="writer"\n[permissions.ask]\n"plugin_sdk.models:invoke" = {{ reason = "x" }}\n',
               report=_report())
    models = {row["plugin_id"]: row for row in permission_panel.privacy_group("models", index=env.index)["plugins"]}
    assert [(item["permission"], item["usage_tracked"]) for item in models["writer"]["items"]] == [(MODELS, False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_a_saved_decision_returns_its_panel_while_another_operation_runs(env, monkeypatch, method):
    from contextlib import contextmanager

    from plugin.server.application.plugins.operation_lock import PluginOperationBusy
    from plugin.server.routes import plugin_permissions as routes

    @contextmanager
    def lock(_stop, *, timeout=None):
        # Busy once the decision's own operation has ended.
        if not env.inside:
            raise PluginOperationBusy()
        yield

    def wrap(operation):
        async def run(*args, **kwargs):
            env.inside = True
            try:
                return await operation(*args, **kwargs)
            finally:
                env.inside = False
        return run

    env.inside = False
    monkeypatch.setattr(permission_panel, "hold_plugin_operation_file_lock", lock)
    name = "_decide" if method == "PUT" else "_clear"
    monkeypatch.setattr(routes, name, wrap(getattr(routes, name)))
    _weather(env)
    response = await _call(method, f"/plugin-permissions/plugins/weather/permissions/{CONNECT}", {"state": "granted"})
    assert response.status_code == 200, response.text
    assert any(row["permission"] == CONNECT for row in response.json()["rows"])


def test_a_failed_lock_release_keeps_the_read(env, monkeypatch):
    class Lock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            raise OSError("release failed")

    monkeypatch.setattr(permission_panel, "hold_plugin_operation_file_lock", lambda _stop, *, timeout=None: Lock())
    _weather(env)
    budget = permission_panel._LockBudget(2.0)
    manifest, status = permission_panel._read_manifest(Path(env.metas["weather"]["config_path"]).parent, "1.0", budget)
    assert status == "read" and manifest["plugin"]["id"] == "weather"
    assert budget.blocked is False


def test_a_plugin_without_a_manifest_file_is_kept_under_its_registered_version(env, short_wait):
    env.plugin("bare", manifest=None, report=_report())
    assert permission_panel.plugin_panel("bare", index=env.index)["manifest"] == "read"
    with _operation_running_elsewhere():
        assert permission_panel.plugin_panel("bare", index=env.index)["manifest"] == "cached"


def test_first_use_counts_only_refusals_after_the_last_answer(env):
    env.plugin("legacy", manifest=None, report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    now = datetime.now(timezone.utc)
    for minutes in (30, 20, 10):  # before the answer, as rebuilt from the audit files
        env.index.observe(_system_use("legacy", SPAWN, verdict="would_deny", reason="undecided",
                                      ts=(now - timedelta(minutes=minutes)).isoformat()))
    env.store.decide("legacy", SPAWN, "granted")
    env.store.clear("legacy", SPAWN)  # the user answered: back to undecided
    env.index.observe(_system_use("legacy", SPAWN, verdict="would_deny", reason="undecided",
                                  ts=(now + timedelta(minutes=1)).isoformat()))
    rows = permission_panel.pending(index=env.index)["first_use"]
    assert [(row["permission"], row["count"]) for row in rows] == [(SPAWN, 1)]


def test_refusal_batches_stay_bounded_and_keep_the_total(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 3)
    index = _index(tmp_path)
    # 50 and 45 merge first (closest), then 20 and 12.
    for minutes in (50, 45, 30, 20, 12):
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=minutes))))
    assert len(index._refused[("a", MEMORY)]) == 3
    assert index.refused_uses() == {("a", MEMORY): (NOW - timedelta(minutes=12), 5, False)}
    cutoff = NOW - timedelta(minutes=25)
    assert index.refused_uses(after=lambda _p, _q: cutoff) == {("a", MEMORY): (NOW - timedelta(minutes=12), 2, False)}


def test_a_cutoff_inside_a_merged_batch_leaves_the_older_refusals_out(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 3)
    index = _index(tmp_path)
    # Rebuilt in time order; 50 and 45, the closest, merge into one batch spanning them.
    for minutes in (50, 45, 30, 20):
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=minutes))))
    answered = NOW - timedelta(minutes=47)  # inside the merged batch
    # The count is short by the refusal at 45 and says so.
    assert index.refused_uses(after=lambda _p, _q: answered) == {("a", MEMORY): (NOW - timedelta(minutes=20), 2, True)}


def test_a_merged_batch_keeps_its_earliest_refusal_when_history_comes_in_later(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 3)
    index = _index(tmp_path)

    def refuse(minutes):
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=minutes))))

    for minutes in (100, 99, 98, 97, 90):  # live first: 99, 98 and 97 merge
        refuse(minutes)
    refuse(98.5)  # then the audit files: older than the merged batch's end, merged into it
    answered = NOW - timedelta(minutes=98.7)  # after 99, before 98.5
    # The merged batch spans the answer and is left out (a lower bound); the
    # refusal at 99, from before the answer, is never counted.
    assert index.refused_uses(after=lambda _p, _q: answered) == {("a", MEMORY): (NOW - timedelta(minutes=90), 1, True)}


def test_on_equal_gaps_the_newer_batches_merge(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 3)
    index = _index(tmp_path)
    for minutes in (40, 30, 20, 10):  # equal gaps: 20 and 10 merge, 40 and 30 stay apart
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=minutes))))
    answered = NOW - timedelta(minutes=35)
    assert index.refused_uses(after=lambda _p, _q: answered) == {("a", MEMORY): (NOW - timedelta(minutes=10), 3, False)}


def test_refusals_all_merged_across_the_answer_are_still_listed(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 1)
    index = _index(tmp_path)
    for minutes in (30, 20, 10):  # all in one batch
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=minutes))))
    answered = NOW - timedelta(minutes=25)
    # The batch's last refusal is after the answer: at least 1, never "at least 0".
    assert index.refused_uses(after=lambda _p, _q: answered) == {("a", MEMORY): (NOW - timedelta(minutes=10), 1, True)}
    # A batch ending at the answer itself is all from before it: nothing listed.
    assert index.refused_uses(after=lambda _p, _q: NOW - timedelta(minutes=10)) == {}


def test_a_refusal_from_before_the_answer_does_not_swallow_the_later_ones(tmp_path):
    # One refusal from before the answer (read back after a restart) and
    # 1000 after it, far more than REFUSED_BATCHES: all 1000 count.
    index = _index(tmp_path, created=NOW + timedelta(days=1))
    answered = NOW
    index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(hours=1))))
    for second in range(1, 1001):
        index.observe(_decision("a", MEMORY, verdict="would_deny", reason="undecided",
                                ts=_ts(-timedelta(seconds=second))))
    assert index.refused_uses(after=lambda _p, _q: answered) == {
        ("a", MEMORY): (NOW + timedelta(seconds=1000), 1000, False)
    }


def test_first_use_says_when_its_count_is_a_lower_bound(env, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "REFUSED_BATCHES", 3)
    env.plugin("legacy", manifest=None, report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    now = datetime.now(timezone.utc)

    def refuse(delta):
        env.index.observe(_system_use("legacy", SPAWN, verdict="would_deny", reason="undecided",
                                      ts=(now + delta).isoformat()))

    refuse(-timedelta(milliseconds=1))  # just before the answer
    env.store.decide("legacy", SPAWN, "granted")
    env.store.clear("legacy", SPAWN)  # the user answered: back to undecided
    # A burst right after the answer merges with the refusal before it.
    for seconds in (1, 2, 60, 120, 180):
        refuse(timedelta(seconds=seconds))
    rows = permission_panel.pending(index=env.index)["first_use"]
    assert [(row["permission"], row["count_is_lower_bound"]) for row in rows] == [(SPAWN, True)]
    assert rows[0]["count"] < 5


# ---------------------------------------------------------------------------
# Usage summary file: last uses past audit rotation, lost entries
# ---------------------------------------------------------------------------


def _summary_path(tmp_path) -> Path:
    from plugin.server.application.plugins.permission_usage import SUMMARY_FILE

    return tmp_path / "audit" / SUMMARY_FILE


def _granted_long_ago(env, plugin_id, *permissions):
    for permission in permissions:
        env.store.decide(plugin_id, permission, "granted", source=MARKET)
    record = env.store.read(plugin_id)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    for entry in record["permissions"].values():
        entry["decided_at"] = old
    env.store.restore(plugin_id, record)


def _rebuilt(env):
    """A new index over the same directory, as after a restart."""
    index = _index(env.tmp_path, created=datetime.now(timezone.utc))
    env.index = index
    # Env's monkeypatch restores the original at teardown.
    permission_panel.usage_index = index
    return index


def test_the_summary_keeps_last_uses_the_audit_files_no_longer_hold(env):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", CONNECT, FS_READ)
    now = datetime.now(timezone.utc)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat()))
    env.index.observe(_system_use("weather", CONNECT, verdict="would_deny", enforcing=True, reason="denied",
                                  ts=(now - timedelta(days=1)).isoformat()))
    assert env.index.save_summary() is True
    assert env.index.save_summary() is False  # nothing new

    # No audit file at all now (rotated away): the summary alone answers.
    index = _rebuilt(env)
    assert index.last_use_since() == now - timedelta(days=45)
    # Counts and lists only come from the audit files: none are left.
    assert index.history_since() is None
    assert index.summary_loaded is True
    assert index.last_use("weather", CONNECT).outcome == "blocked"
    assert index.last_effective_use("weather", CONNECT).at == now - timedelta(days=3)
    assert index.first_use("weather", CONNECT) == now - timedelta(days=3)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[CONNECT]["unused_30d"] is False
    assert rows[FS_READ]["unused_30d"] is True
    assert rows[CONNECT]["last_used"]["outcome"] == "blocked"
    history = permission_panel.privacy_overview(index=index)["history"]
    assert history == {"since": None, "covers_30d": False,
                       "last_use_since": (now - timedelta(days=45)).isoformat(), "last_use_covers_30d": True}


def test_without_the_summary_the_audit_files_answer_as_before(env):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", CONNECT)
    now = datetime.now(timezone.utc)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat()))
    env.index.save_summary()
    _summary_path(env.tmp_path).unlink()
    index = _rebuilt(env)
    # Nothing in the audit files either: as on main, unknown.
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert index.summary_loaded is False
    assert rows[CONNECT]["unused_30d"] is None and rows[CONNECT]["last_used"] is None


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"\xff\xfe\x00",
        b"[]",
        b'{"schema_version": 0, "plugins": {}}',
        b'{"schema_version": "1", "plugins": {}}',
        b'{"schema_version": true, "plugins": {}}',
        b'{"schema_version": 1, "plugins": []}',
    ],
)
def test_an_unreadable_summary_falls_back_to_the_audit_files(env, content):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", CONNECT)
    now = datetime.now(timezone.utc)
    audit = env.tmp_path / "audit" / "call_audit.jsonl"
    lines = [
        {"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"},
        _system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat()),
    ]
    audit.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    _summary_path(env.tmp_path).write_bytes(content)
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert index.summary_loaded is False
    assert rows[CONNECT]["unused_30d"] is False
    assert rows[CONNECT]["last_used"]["at"] == (now - timedelta(days=3)).isoformat()
    # The next save replaces it with what the index holds.
    assert index.save_summary() is True
    assert json.loads(_summary_path(env.tmp_path).read_text(encoding="utf-8"))["schema_version"] == 1


def test_malformed_summary_items_are_skipped_one_by_one(tmp_path):
    index = _index(tmp_path)
    good = {"last": {"at": _ts(timedelta(days=2)), "outcome": "allowed", "origin_kind": None},
            "last_effective": {"at": _ts(timedelta(days=2)), "outcome": "allowed"}, "first_at": _ts(timedelta(days=9))}
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": "garbage",
        "plugins": {
            "a": {"lost_at": 5, "permissions": {
                MEMORY: good,
                CONNECT: {"last": {"at": "yesterday", "outcome": "allowed"}},
                SPAWN: {"last": {"at": _ts(), "outcome": "maybe"}},
                "no.such:permission": good,
                FS_READ: "x",
            }},
            "": {"permissions": {MEMORY: good}},
            "b": [],
        },
    }), encoding="utf-8")
    assert index.last_use("a", MEMORY).at == NOW - timedelta(days=2)
    assert index.first_use("a", MEMORY) == NOW - timedelta(days=9)
    assert index.last_use("a", CONNECT) is None and index.last_use("a", SPAWN) is None
    assert index.lost_at("a") is None and index.history_since() is None
    assert index.summary_loaded is True


def test_a_save_before_any_query_keeps_the_old_summary(tmp_path):
    first = _index(tmp_path)
    first.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=5))))
    first.save_summary()
    # Next run: a new use, saved before anything read the summary back.
    second = _index(tmp_path)
    second.observe(_decision("b", MEMORY, ts=_ts(timedelta(days=1))))
    assert second._seeded is False
    assert second.save_summary() is True
    plugins = json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["plugins"]
    assert set(plugins) == {"a", "b"}


def test_the_summary_holds_identifiers_times_and_outcomes_only(tmp_path):
    index = _index(tmp_path)
    index.observe(_system_use("a", FS_READ, target="~/Documents/*.txt"))
    index.observe(_system_use("a", CONNECT, target="api.example.com(1.2.3.4):443"))
    index.save_summary()
    text = _summary_path(tmp_path).read_text(encoding="utf-8")
    assert "Documents" not in text and "api.example.com" not in text and "1.2.3.4" not in text


def test_the_saver_saves_in_the_background_and_at_stop(monkeypatch, tmp_path):
    from plugin.server.application.plugins import permission_usage

    index = _index(tmp_path)
    monkeypatch.setattr(permission_usage, "usage_index", index)
    monkeypatch.setattr(permission_usage, "_saver", None)
    index.observe(_decision("a", MEMORY))
    permission_usage.start_summary_saver(interval=0.01)
    try:
        for _ in range(500):
            if _summary_path(tmp_path).exists():
                break
            threading.Event().wait(0.01)
        assert _summary_path(tmp_path).exists()
    finally:
        index.observe(_decision("b", MEMORY))
        permission_usage.stop_summary_saver()
    assert permission_usage._saver is None
    assert "b" in json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["plugins"]


def test_an_unwritable_summary_is_tried_again(tmp_path, monkeypatch):
    import utils.file_utils

    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY))

    def broken(*_args, **_kwargs):
        raise OSError("disk")

    monkeypatch.setattr(utils.file_utils, "atomic_write_json", broken)
    assert index.save_summary() is False
    monkeypatch.undo()
    assert index.save_summary() is True


# Lost entries


def _lost(plugin, ts=None, count=3):
    return {"ts": ts or _ts(), "kind": "system_use_lost", "plugin": plugin, "count": count}


def test_a_recent_loss_makes_unused_unknown_for_system_rows_only(env):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", CONNECT, FS_READ, MEMORY)
    now = datetime.now(timezone.utc)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_system_use("weather", CONNECT, ts=(now - timedelta(days=2)).isoformat()))
    env.index.observe(_lost("weather", ts=(now - timedelta(days=10)).isoformat()))
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[FS_READ]["unused_30d"] is None  # would have been True
    assert rows[CONNECT]["unused_30d"] is False  # a use seen is still a use
    assert rows[MEMORY]["unused_30d"] is True  # not a system.* row
    # The loss is kept across a restart.
    env.index.save_summary()
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[FS_READ]["unused_30d"] is None


def test_a_loss_outside_the_window_or_of_another_plugin_does_not_count(env):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", FS_READ)
    now = datetime.now(timezone.utc)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_lost("weather", ts=(now - timedelta(days=31)).isoformat()))
    env.index.observe(_lost("other"))
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[FS_READ]["unused_30d"] is True


@pytest.fixture
def fresh_rings(monkeypatch):
    """Entries recorded here stay out of the shared rings other tests read."""
    monkeypatch.setattr(call_audit, "_ring", call_audit.deque(maxlen=1000))
    monkeypatch.setattr(call_audit, "_decision_ring", call_audit.deque(maxlen=500))
    monkeypatch.setattr(call_audit, "_system_use_ring", call_audit.deque(maxlen=500))


def _feeding(index):
    """Feed ``index`` from call_audit as the host does, file writes off."""
    call_audit.add_observer(index.observe)
    return index


def _unfeed(index):
    call_audit.remove_observer(index.observe)


@pytest.mark.parametrize(
    "message",
    [
        {"items": [], "dropped": 4},  # the process's queue was full or a send failed
        {"items": [{"permission": FS_READ, "event": "open", "target": "~/*.txt", "verdict": "allow", "flags": []}] * 101},
    ],
)
def test_losses_the_gate_counts_reach_the_index(tmp_path, monkeypatch, fresh_rings, message):
    from plugin.server.application.plugins import capability_gate

    monkeypatch.setattr(capability_gate, "_system_use_budget", {})
    monkeypatch.setattr(call_audit, "_audit_logger_locked", lambda: object.__new__(_NullLog))
    index = _feeding(_index(tmp_path, created=datetime.now(timezone.utc)))
    try:
        capability_gate.record_system_uses("p", message)
    finally:
        _unfeed(index)
    assert index.lost_at("p") is not None


class _NullLog:
    def info(self, *_args, **_kwargs):
        pass


@pytest.mark.parametrize("closed", [False, True])
def test_entries_the_audit_file_does_not_take_are_indexed_not_lost(tmp_path, monkeypatch, fresh_rings, closed):
    """Observers see an entry before it is queued: a full queue, a write
    failure or a closed audit leave it in the index (and the next summary)."""
    def no_writer():
        raise RuntimeError("the writer thread could not start")

    index = _feeding(_index(tmp_path, created=datetime.now(timezone.utc)))
    monkeypatch.setattr(call_audit, "_audit_logger_locked", (lambda: None) if closed else no_writer)
    before = call_audit.dropped
    try:
        call_audit.record(_system_use("p", FS_READ))
    finally:
        _unfeed(index)
    assert call_audit.dropped == before + 1
    assert index.lost_at("p") is None and index.last_use("p", FS_READ) is not None


def test_a_summary_not_readable_now_is_not_overwritten(tmp_path, monkeypatch):
    first = _index(tmp_path)
    first.observe(_decision("old", MEMORY, ts=_ts(timedelta(days=40))))
    first.observe({"ts": _ts(timedelta(days=45)), "kind": "usage_coverage_start"})
    first.save_summary()
    saved = _summary_path(tmp_path).read_bytes()

    index = _index(tmp_path)
    index.observe(_decision("new", MEMORY))
    real_open = open
    fail = {"on": True}

    def locked(path, *args, **kwargs):
        if fail["on"] and str(path).endswith("usage_summary.json"):
            raise PermissionError("locked by another program")
        return real_open(path, *args, **kwargs)

    import builtins

    monkeypatch.setattr(builtins, "open", locked)
    assert index.save_summary() is False
    assert _summary_path(tmp_path).read_bytes() == saved
    # Readable again: merged, then saved with both.
    fail["on"] = False
    assert index.save_summary() is True
    plugins = json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["plugins"]
    assert set(plugins) == {"old", "new"}
    assert index.last_use_since() == NOW - timedelta(days=45)


def test_a_summary_from_a_newer_version_is_kept(tmp_path):
    newer = json.dumps({"schema_version": 2, "plugins": {}, "more": "fields"})
    index = _index(tmp_path)
    _summary_path(tmp_path).write_text(newer, encoding="utf-8")
    index.observe(_decision("a", MEMORY))
    assert index.save_summary() is False
    assert _summary_path(tmp_path).read_text(encoding="utf-8") == newer
    assert index.last_use("a", MEMORY) is not None  # the audit side still works


def test_a_corrupt_summary_is_moved_aside_before_it_is_replaced(tmp_path):
    index = _index(tmp_path)
    _summary_path(tmp_path).write_bytes(b"{not json")
    index.observe(_decision("a", MEMORY))
    assert index.save_summary() is True
    assert (tmp_path / "audit" / "usage_summary.json.bad").read_bytes() == b"{not json"
    assert json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["schema_version"] == 1
    # The next save does not move the good file aside.
    index.observe(_decision("b", MEMORY))
    assert index.save_summary() is True
    assert (tmp_path / "audit" / "usage_summary.json.bad").read_bytes() == b"{not json"


def test_a_save_does_not_wait_for_the_audit_files_being_read(tmp_path, monkeypatch):
    """Shutdown right after start: the final save must not wait for the seed."""
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY))
    started, release = threading.Event(), threading.Event()

    def slow_seed(_path):
        started.set()
        release.wait(5)
        return True  # read in full: no gap to save

    monkeypatch.setattr(index, "_seed_file", slow_seed)
    seeding = threading.Thread(target=index.ensure_seeded)
    seeding.start()
    try:
        assert started.wait(5)
        done = []
        saver = threading.Thread(target=lambda: done.append(index.save_summary()))
        saver.start()
        saver.join(2)
        assert done == [True]
    finally:
        release.set()
        seeding.join(5)


def test_lost_at_is_within_the_kept_days(tmp_path):
    index = _index(tmp_path)
    index.observe(_lost("p", ts=_ts(timedelta(days=40))))
    assert index.lost_at("p") is None
    index.observe(_lost("p", ts=_ts(timedelta(days=2))))
    assert index.lost_at("p") == NOW - timedelta(days=2)


def test_a_use_its_call_also_counts_is_listed_once(tmp_path):
    index = _index(tmp_path)
    entry = _decision("a", MEMORY, call_id="c1", flags=[])
    entry["operation"] = "MEMORY_QUERY"
    index.observe(entry)
    index.observe({"ts": _ts(), "kind": "allow_summary", "target": "a", "call_id": "c1", "counts": {MEMORY: 1}})
    items = permission_panel.plugin_audit("a", index=index)["items"]
    assert [(item["operation"], item["count"]) for item in items] == [("call", 1)]


def test_a_flagged_use_inside_a_call_keeps_its_own_row(tmp_path):
    """The flag shows on that row only; the call's row is listed too."""
    index = _index(tmp_path)
    entry = _decision("a", MEMORY, call_id="c1", flags=["consent_unavailable"])
    entry["operation"] = "MEMORY_QUERY"
    index.observe(entry)
    index.observe({"ts": _ts(), "kind": "allow_summary", "target": "a", "call_id": "c1", "counts": {MEMORY: 1}})
    items = permission_panel.plugin_audit("a", index=index)["items"]
    assert sorted((item["operation"], tuple(item["flags"])) for item in items) == [
        ("MEMORY_QUERY", ("consent_unavailable",)), ("call", ()),
    ]
    assert index.count("a", MEMORY, 1) == 1  # counted once still


def test_a_flagged_use_after_its_call_ended_is_listed(tmp_path):
    """No summary counts a use made after the call ended."""
    index = _index(tmp_path)
    entry = _decision("a", MEMORY, call_id="c1", flags=["consent_unavailable"])
    entry["operation"] = "MEMORY_QUERY"
    index.observe(entry)
    items = permission_panel.plugin_audit("a", index=index)["items"]
    assert [(item["operation"], item["flags"]) for item in items] == [("MEMORY_QUERY", ["consent_unavailable"])]


# ---------------------------------------------------------------------------
# Per-plugin audit list
# ---------------------------------------------------------------------------


def _thread_use(plugin, capability, *, target, handler=None, ts=None):
    entry = _system_use(plugin, capability, target=target, ts=ts)
    entry["flags"] = ["plugin_thread", "plugin_reported"]
    entry["operation"] = "open"
    if handler:
        entry["handler"] = handler
    return entry


def test_audit_list_items_hold_the_operation_target_summary_and_outcome(tmp_path):
    index = _index(tmp_path)
    index.observe(_system_use("a", CONNECT, target="api.example.com(1.2.3.4):443", ts=_ts(timedelta(minutes=4))))
    index.observe(_thread_use("a", FS_READ, target="~/Documents/*.txt", handler="plugin_entry.sync",
                              ts=_ts(timedelta(minutes=3))))
    entry = _decision("a", MEMORY, verdict="would_deny", reason="undecided", ts=_ts(timedelta(minutes=2)),
                      flags=["unattributed", "secret_flag"])
    entry["operation"] = "MEMORY_QUERY"
    index.observe(entry)
    index.observe({"ts": _ts(timedelta(minutes=1)), "kind": "allow_summary", "target": "a", "counts": {MEMORY: 2}})
    index.observe(_system_use("b", CONNECT))

    result = permission_panel.plugin_audit("a", index=index)
    assert result["total"] == 4 and result["next_offset"] is None
    summed, refused, read, connect = result["items"]
    assert connect == {
        "at": _ts(timedelta(minutes=4)), "permission": CONNECT, "operation": None, "target": "api.example.com",
        "outcome": "allowed", "origin_kind": None, "count": 1, "flags": [], "handler": None,
    }
    assert read["target"] == "~/Documents/*.txt" and read["operation"] == "open"
    assert read["flags"] == ["plugin_thread"] and read["handler"] == "plugin_entry.sync"
    assert refused["outcome"] == "would_block" and refused["target"] is None
    assert refused["operation"] == "MEMORY_QUERY" and refused["flags"] == ["unattributed"]
    assert summed["operation"] == "call" and summed["count"] == 2


def test_audit_list_filters_and_pages(tmp_path):
    index = _index(tmp_path)
    for minute in range(7):
        index.observe(_system_use("a", CONNECT, target=f"h{minute}.example", ts=_ts(timedelta(minutes=minute))))
    index.observe(_system_use("a", SPAWN, target="git", verdict="would_deny", reason="undecided"))
    index.observe(_system_use("a", SPAWN, target="curl", verdict="would_deny", enforcing=True, reason="denied"))

    assert [item["target"] for item in permission_panel.plugin_audit(
        "a", permission=SPAWN, outcome="blocked", index=index)["items"]] == ["curl"]
    first = permission_panel.plugin_audit("a", permission=CONNECT, limit=3, index=index)
    assert [item["target"] for item in first["items"]] == ["h0.example", "h1.example", "h2.example"]
    assert (first["total"], first["next_offset"]) == (7, 3)
    last = permission_panel.plugin_audit("a", permission=CONNECT, offset=6, limit=3, index=index)
    assert [item["target"] for item in last["items"]] == ["h6.example"] and last["next_offset"] is None
    # Limits are clamped.
    assert permission_panel.plugin_audit("a", limit=10_000, index=index)["limit"] == permission_panel.AUDIT_PAGE_MAX
    assert permission_panel.plugin_audit("nobody", index=index)["items"] == []


def test_audit_list_keeps_the_newest_per_permission(tmp_path, monkeypatch):
    from plugin.server.application.plugins import permission_usage

    monkeypatch.setattr(permission_usage, "AUDIT_KEPT", 5)
    index = _index(tmp_path)
    for minute in range(30):
        index.observe(_decision("a", MEMORY, ts=_ts(timedelta(minutes=minute))))
    index.observe(_decision("a", PUSH, ts=_ts(timedelta(days=1))))
    result = permission_panel.plugin_audit("a", index=index)
    memory = [item for item in result["items"] if item["permission"] == MEMORY]
    assert len(memory) == 5 and memory[0]["at"] == _ts()
    assert [item["permission"] for item in result["items"]][-1] == PUSH  # not crowded out
    assert len(index._audit[("a", MEMORY)]) <= 10


def test_audit_list_reads_the_audit_files_and_reports_losses(env):
    now = datetime.now(timezone.utc)
    audit = env.tmp_path / "audit" / "call_audit.jsonl"
    lines = [_system_use("p", FS_WRITE, target="~/x/*.log", ts=(now - timedelta(days=2)).isoformat()),
             _lost("p", ts=(now - timedelta(days=1)).isoformat())]
    audit.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    index = _rebuilt(env)
    result = permission_panel.plugin_audit("p", index=index)
    assert [item["target"] for item in result["items"]] == ["~/x/*.log"]
    assert result["lost_at"] == (now - timedelta(days=1)).isoformat()


@pytest.mark.parametrize(
    ("target", "shown"),
    [("<invalid>", None), ("~/*.txt", "~/*.txt"), ("x" * 201, None), ("a\x1bb", None)],
)
def test_audit_list_target_is_the_audit_target_or_nothing(tmp_path, target, shown):
    index = _index(tmp_path)
    index.observe(_system_use("a", FS_READ, target=target))
    assert permission_panel.plugin_audit("a", index=index)["items"][0]["target"] == shown


@pytest.mark.asyncio
async def test_audit_route(env):
    _weather(env)
    env.index.observe(_system_use("weather", CONNECT))
    env.index.observe(_system_use("weather", SPAWN, target="git", verdict="would_deny", reason="undecided"))
    ok = await _call("GET", f"/plugin-permissions/plugins/weather/audit?permission={SPAWN}&outcome=would_block&limit=5")
    assert ok.status_code == 200, ok.text
    assert [item["target"] for item in ok.json()["items"]] == ["git"]
    # A plugin no longer installed is listed too (as on the privacy page).
    assert (await _call("GET", "/plugin-permissions/plugins/gone/audit")).json()["items"] == []
    assert (await _call("GET", "/plugin-permissions/plugins/weather/audit?permission=bogus")).status_code == 404
    for query in ("outcome=nope", "limit=0", "limit=101", "offset=-1"):
        response = await _call("GET", f"/plugin-permissions/plugins/weather/audit?{query}")
        assert response.status_code == 422, query


def test_audit_route_has_no_write_access_dependency_like_the_other_reads():
    from plugin.server.infrastructure.mutation_auth import require_plugin_mutation_access
    from plugin.server.routes import plugin_permissions as routes

    reads = {route.path: route for route in routes.router.routes if route.methods == {"GET"}}
    audit = reads["/plugin-permissions/plugins/{plugin_id}/audit"]
    panel = reads["/plugin-permissions/plugins/{plugin_id}/panel"]
    deps = lambda route: [dep.call for dep in route.dependant.dependencies]  # noqa: E731
    assert require_plugin_mutation_access not in deps(audit)
    assert [d for d in deps(audit) if d is not None and getattr(d, "__module__", "").startswith("plugin.server")] == [
        d for d in deps(panel) if d is not None and getattr(d, "__module__", "").startswith("plugin.server")
    ]


# ---------------------------------------------------------------------------
# Clearing an item listed as first use; "any time" in the rows
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clearing_an_undecided_item_with_refusals_stores_the_answer(env):
    env.plugin("p", report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert env.store.read("p") == {}  # no record at all yet
    assert permission_panel.pending(index=env.index)["first_use"]

    response = await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert response.status_code == 200, response.text
    entry = env.store.read("p")["permissions"][SPAWN]
    assert entry["state"] == "undecided" and entry["decided_at"] > before
    # Rebuilt from the files after a restart: the refusal stays answered.
    index = _rebuilt(env)
    index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    assert permission_panel.pending(index=index)["first_use"] == []

    # Answered again later: the time moves on.
    later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=later))
    first = entry["decided_at"]
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert env.store.read("p")["permissions"][SPAWN]["decided_at"] > first


@pytest.mark.asyncio
async def test_clearing_again_after_a_restart_does_not_rewrite_the_answer(env):
    env.plugin("p", report=_report())
    before = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    env.index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    answered = env.store.read("p")
    # Rebuilt from the files: the answered refusal is held again, but it is
    # older than the answer, so a second clear changes nothing.
    index = _rebuilt(env)
    index.observe(_system_use("p", SPAWN, verdict="would_deny", reason="undecided", ts=before))
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert env.store.read("p") == answered


@pytest.mark.asyncio
async def test_clearing_an_undecided_item_without_refusals_writes_nothing(env):
    env.plugin("p", report=_report())
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert env.store.read("p") == {}
    env.store.decide("p", MEMORY, "granted")
    before = env.store.read("p")
    await _call("DELETE", f"/plugin-permissions/plugins/p/permissions/{SPAWN}")
    assert env.store.read("p") == before


def test_rows_say_whether_any_time_may_be_chosen(env, monkeypatch, short_wait):
    _weather(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=env.index)["rows"]}
    assert rows[CONNECT]["anytime_allowed"] is True  # required: covers background use
    assert rows[CONNECT]["declared"]["background"] is False  # the manifest's own key, as written
    assert rows[MEMORY]["anytime_allowed"] is True  # asked with background = true
    assert rows[PUSH]["anytime_allowed"] is False  # asked without it
    assert rows[ENV]["anytime_allowed"] is False  # found, not declared by a declaring plugin

    env.plugin("legacy", manifest=None, report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("legacy", index=env.index)["rows"]}
    assert rows[SPAWN]["anytime_allowed"] is True  # no declaration: inferred

    env.plugin("broken", manifest="[plugin\nid=", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("broken", index=env.index)["rows"]}
    assert rows[SPAWN]["anytime_allowed"] is False  # unusable manifest: "while in use" only

    env.plugin("fresh", report=_report(
        system_process__spawn={"declared": None, "findings": [_finding("a.py", 1)], "basis": "resolved_call"},
    ))
    with _operation_running_elsewhere():
        rows = {row["permission"]: row for row in permission_panel.plugin_panel("fresh", index=env.index)["rows"]}
    assert rows[SPAWN]["anytime_allowed"] is None  # not readable now


@pytest.mark.asyncio
async def test_any_time_in_the_rows_matches_what_the_route_accepts(env):
    _weather(env)
    env.plugin("legacy", manifest=None, report=_report())
    env.plugin("broken", manifest="[plugin\nid=", report=_report())
    for plugin_id in ("weather", "legacy", "broken"):
        rows = permission_panel.plugin_panel(plugin_id, index=env.index)["rows"]
        for row in rows:
            if row["permission"] == PUSH and not row["anytime_allowed"]:
                continue  # a disclosure-only permission; also refused for "anytime" below
            response = await _call(
                "PUT", f"/plugin-permissions/plugins/{plugin_id}/permissions/{row['permission']}",
                {"state": "granted", "condition": "anytime"},
            )
            assert (response.status_code == 200) is row["anytime_allowed"], (plugin_id, row["permission"], response.text)


def test_a_summary_item_of_the_wrong_type_hides_nothing_else(tmp_path):
    index = _index(tmp_path)
    good = {"last": {"at": _ts(timedelta(days=2)), "outcome": "allowed"}}
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=40)),
        "plugins": {
            "a": {"permissions": {MEMORY: {"last": {"at": _ts(), "outcome": []}},
                                  CONNECT: {"last": {"at": _ts(), "outcome": {}}}}},
            "b": {"permissions": {MEMORY: good}},
        },
    }), encoding="utf-8")
    assert index.last_use("a", MEMORY) is None and index.last_use("a", CONNECT) is None
    assert index.last_use("b", MEMORY).at == NOW - timedelta(days=2)


def test_a_new_last_effective_use_alone_is_saved(tmp_path):
    index = _index(tmp_path)
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=9))))
    index.observe(_decision("a", MEMORY, verdict="would_deny", enforcing=True, reason="denied", ts=_ts()))
    assert index.save_summary() is True
    # Read back from the audit files later: a use between the first and the
    # last changes only the last one not refused.
    index.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=3))))
    assert index.save_summary() is True
    saved = json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))
    assert saved["plugins"]["a"]["permissions"][MEMORY]["last_effective"]["at"] == _ts(timedelta(days=3))


def test_the_saver_reads_the_audit_files_first(monkeypatch, tmp_path):
    """After a crash the audit files can hold uses newer than the summary:
    they are read at start, before the files can rotate, with no query."""
    from plugin.server.application.plugins import permission_usage

    old = _index(tmp_path)
    old.observe(_decision("a", MEMORY, ts=_ts(timedelta(days=20))))
    old.save_summary()
    audit = tmp_path / "audit" / "call_audit.jsonl"
    audit.write_text(json.dumps(_decision("a", MEMORY, ts=_ts(timedelta(days=1)))) + "\n", encoding="utf-8")
    index = _index(tmp_path)
    monkeypatch.setattr(permission_usage, "usage_index", index)
    monkeypatch.setattr(permission_usage, "_saver", None)
    permission_usage.start_summary_saver(interval=3600)
    try:
        for _ in range(500):
            saved = json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))
            if saved["plugins"]["a"]["permissions"][MEMORY]["last"]["at"] == _ts(timedelta(days=1)):
                break
            threading.Event().wait(0.01)
    finally:
        permission_usage.stop_summary_saver()
    assert index._seeded is True
    saved = json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))
    assert saved["plugins"]["a"]["permissions"][MEMORY]["last"]["at"] == _ts(timedelta(days=1))


def test_a_rotation_waits_for_the_older_files_to_be_read(tmp_path):
    """The audit can rotate before the saver has read the files (a file
    near its size limit at start): the oldest backup is read first."""
    import logging

    directory = tmp_path / "audit"
    directory.mkdir()
    base = directory / "call_audit.jsonl"
    oldest = _decision("a", MEMORY, ts=_ts(timedelta(days=3)))
    (directory / "call_audit.jsonl.1").write_text(json.dumps(oldest) + "\n", encoding="utf-8")
    base.write_text("x" * 200 + "\n", encoding="utf-8")
    index = UsageIndex(now=lambda: NOW, directory=str(directory))
    call_audit.add_rollover_observer(index.ensure_seeded)
    handler = call_audit._AuditFileHandler(str(base), maxBytes=100, backupCount=1, encoding="utf-8", delay=True)
    try:
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, json.dumps(_decision("b", MEMORY)), None, None))
    finally:
        handler.close()
        call_audit.remove_rollover_observer(index.ensure_seeded)
    assert index._seeded is True
    assert index.last_use("a", MEMORY).at == NOW - timedelta(days=3)
    # The backup it was read from is gone now.
    assert "\"a\"" not in (directory / "call_audit.jsonl.1").read_text(encoding="utf-8")


def test_a_failing_rollover_reader_does_not_stop_the_rotation(tmp_path):
    import logging

    def broken():
        raise RuntimeError("boom")

    base = tmp_path / "call_audit.jsonl"
    base.write_text("x" * 200 + "\n", encoding="utf-8")
    call_audit.add_rollover_observer(broken)
    handler = call_audit._AuditFileHandler(str(base), maxBytes=100, backupCount=1, encoding="utf-8", delay=True)
    try:
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, "{}", None, None))
    finally:
        handler.close()
        call_audit.remove_rollover_observer(broken)
    assert (tmp_path / "call_audit.jsonl.1").exists()


def test_the_index_reads_the_files_before_a_rotation():
    from plugin.server.application.plugins import permission_usage

    assert permission_usage.usage_index.ensure_seeded in call_audit._rollover_observers


def test_two_saves_move_a_corrupt_summary_aside_once(tmp_path):
    index = _index(tmp_path)
    _summary_path(tmp_path).write_bytes(b"{not json")
    index.observe(_decision("a", MEMORY))
    assert index._ensure_summary() == "corrupt"
    # A second save that read the state before the first one moved the file.
    original = index._ensure_summary
    index._ensure_summary = lambda: "corrupt"
    try:
        assert index.save_summary() is True
        index.observe(_decision("b", MEMORY))
        assert index.save_summary() is True
    finally:
        index._ensure_summary = original
    assert (tmp_path / "audit" / "usage_summary.json.bad").read_bytes() == b"{not json"
    assert set(json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["plugins"]) == {"a", "b"}


class _FailingStream:
    """An audit file that yields ``lines`` and then fails to read."""

    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        yield from self.lines
        raise OSError("read failed")


def _unreadable(monkeypatch, path, where, lines=()):
    import builtins

    real_open = builtins.open

    def flaky(name, *args, **kwargs):
        if str(name) == str(path):
            if where == "open":
                raise PermissionError("locked")
            return _FailingStream(list(lines))
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky)
    return lambda: monkeypatch.setattr(builtins, "open", real_open)


def _summary_with_an_old_use(env, now):
    _weather(env)
    env.sources["weather"] = MARKET
    _granted_long_ago(env, "weather", CONNECT)
    env.index.observe({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"})
    env.index.observe(_system_use("weather", CONNECT, ts=(now - timedelta(days=40)).isoformat()))
    env.index.save_summary()


@pytest.mark.parametrize("where", ["open", "read", "read_after_one"])
def test_an_audit_file_that_cannot_be_read_makes_coverage_unknown(env, monkeypatch, where):
    """The summary covers 45 days and holds a use 40 days ago; a use 3 days
    ago sits in an audit file that cannot be read now: not "unused"."""
    now = datetime.now(timezone.utc)
    _summary_with_an_old_use(env, now)
    audit = env.tmp_path / "audit" / "call_audit.jsonl"
    recent = json.dumps(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat())) + "\n"
    other = json.dumps(_decision("other", MEMORY, ts=(now - timedelta(days=4)).isoformat())) + "\n"
    audit.write_text(other + recent, encoding="utf-8")
    # "read_after_one": one entry (another plugin's) is read, then the read fails.
    restore = _unreadable(monkeypatch, audit, "open" if where == "open" else "read",
                          [other] if where == "read_after_one" else [])
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[CONNECT]["unused_30d"] is None
    # Covered only since this run started: everything since was seen live.
    assert index.last_use_since() == index._created and index.history_since() is None
    if where == "read_after_one":
        assert index.last_use("other", MEMORY) is not None
    restore()
    index.save_summary(force=True)
    saved = json.loads(_summary_path(env.tmp_path).read_text(encoding="utf-8"))
    assert saved["covered_since"] == (now - timedelta(days=45)).isoformat()
    assert saved["gap_at"] == index._created.isoformat()


def test_a_gap_outlives_the_unread_file_rotating_away(env, monkeypatch):
    """Read fails, the file rotates away before a restart: the next start
    still does not vouch for the time before the gap."""
    now = datetime.now(timezone.utc)
    _summary_with_an_old_use(env, now)
    audit = env.tmp_path / "audit" / "call_audit.jsonl"
    audit.write_text(json.dumps(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat())) + "\n",
                     encoding="utf-8")
    # An older backup that can be read holds an old coverage start.
    (env.tmp_path / "audit" / "call_audit.jsonl.1").write_text(
        json.dumps({"ts": (now - timedelta(days=45)).isoformat(), "kind": "usage_coverage_start"}) + "\n",
        encoding="utf-8")
    restore = _unreadable(monkeypatch, audit, "open")
    first = _rebuilt(env)
    first.ensure_seeded()
    assert first.history_since() == first._created  # counts: not complete before the gap either
    restore()
    first.save_summary()
    audit.unlink()  # rotated away, never read
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[CONNECT]["unused_30d"] is None
    assert index.last_use_since() == first._created


def test_a_gap_stops_mattering_after_thirty_days(tmp_path):
    index = _index(tmp_path)
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": _ts(timedelta(days=31)),
        "plugins": {},
    }), encoding="utf-8")
    assert index.last_use_since() == NOW - timedelta(days=31)
    assert index.last_use_covers_days(30) is True


def test_summary_times_after_now_are_taken_as_now(tmp_path):
    """Saved while the clock was ahead: the coverage and the loss start
    now and age out, instead of staying in the future."""
    index = _index(tmp_path)
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(-timedelta(days=5)), "gap_at": _ts(-timedelta(days=10)),
        "plugins": {"p": {"lost_at": _ts(-timedelta(days=3)), "permissions": {}}},
    }), encoding="utf-8")
    assert index.last_use_since() == NOW
    assert index.last_use_covers_days(30) is False
    assert index.lost_at("p") == NOW
    assert index.save_summary() is True
    later = UsageIndex(now=lambda: NOW + timedelta(days=31), directory=str(tmp_path / "audit"))
    assert later.last_use_since() == NOW
    assert later.last_use_covers_days(30) is True


def test_summary_uses_after_now_are_taken_as_now(tmp_path):
    """A last use saved while the clock was ahead does not outrank the real
    uses that come after it."""
    index = _index(tmp_path)
    future = _ts(-timedelta(days=10))
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=40)), "gap_at": None,
        "plugins": {"a": {"lost_at": None, "permissions": {MEMORY: {
            "last": {"at": future, "outcome": "allowed", "origin_kind": "chat_tool"},
            "last_effective": {"at": future, "outcome": "allowed", "origin_kind": "chat_tool"},
            "first_at": future,
        }}}},
    }), encoding="utf-8")
    assert index.last_use("a", MEMORY).at == NOW
    assert index.last_effective_use("a", MEMORY).at == NOW
    assert index.first_use("a", MEMORY) == NOW
    index.observe(_decision("a", MEMORY, verdict="would_deny", enforcing=True))
    assert index.last_use("a", MEMORY).outcome == "blocked"


def test_a_gap_is_saved_before_the_rotation_goes_on(env, monkeypatch):
    """Read fails at the first rotation, the unread backup is deleted by it,
    and the process dies before any other save: the gap is on disk already."""
    import logging

    now = datetime.now(timezone.utc)
    _summary_with_an_old_use(env, now)
    directory = env.tmp_path / "audit"
    backup = directory / "call_audit.jsonl.1"
    backup.write_text(json.dumps(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat())) + "\n",
                      encoding="utf-8")
    base = directory / "call_audit.jsonl"
    base.write_text("x" * 200 + "\n", encoding="utf-8")
    restore = _unreadable(monkeypatch, backup, "open")
    first = _rebuilt(env)
    call_audit.add_rollover_observer(first.ensure_seeded)
    handler = call_audit._AuditFileHandler(str(base), maxBytes=100, backupCount=1, encoding="utf-8", delay=True)
    try:
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, "{}", None, None))
    finally:
        handler.close()
        call_audit.remove_rollover_observer(first.ensure_seeded)
        restore()
    assert "weather" not in backup.read_text(encoding="utf-8")  # the unread backup is gone
    # No other save: as after a crash here.
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[CONNECT]["unused_30d"] is None
    assert index.last_use_since() == first._created


@pytest.mark.parametrize("summary_fails", ["read", "write"])
def test_a_gap_outlives_a_summary_that_cannot_be_read_or_written(env, monkeypatch, summary_fails):
    """An audit backup cannot be read and, in the same run, the summary
    cannot be read (so it is never written over) or its write fails. The
    rotation deletes the unread backup and the host stops before any other
    save. After the restart (summary readable again) "unused" stays unknown."""
    import builtins
    import logging

    import utils.file_utils as file_utils

    now = datetime.now(timezone.utc)
    _summary_with_an_old_use(env, now)
    directory = env.tmp_path / "audit"
    summary = _summary_path(env.tmp_path)
    backup = directory / "call_audit.jsonl.1"
    backup.write_text(json.dumps(_system_use("weather", CONNECT, ts=(now - timedelta(days=3)).isoformat())) + "\n",
                      encoding="utf-8")
    base = directory / "call_audit.jsonl"
    base.write_text("x" * 200 + "\n", encoding="utf-8")
    locked = {str(backup)} | ({str(summary)} if summary_fails == "read" else set())
    real_open, real_write = builtins.open, file_utils.atomic_write_json

    def flaky_open(name, *args, **kwargs):
        if str(name) in locked:
            raise PermissionError("locked")
        return real_open(name, *args, **kwargs)

    def flaky_write(path, *args, **kwargs):
        if str(path) == str(summary):
            raise OSError("disk busy")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    if summary_fails == "write":
        monkeypatch.setattr(file_utils, "atomic_write_json", flaky_write)
    first = _rebuilt(env)
    call_audit.add_rollover_observer(first.ensure_seeded)
    handler = call_audit._AuditFileHandler(str(base), maxBytes=100, backupCount=1, encoding="utf-8", delay=True)
    try:
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, "{}", None, None))
    finally:
        handler.close()
        call_audit.remove_rollover_observer(first.ensure_seeded)
        monkeypatch.setattr(builtins, "open", real_open)
        monkeypatch.setattr(file_utils, "atomic_write_json", real_write)
    assert "weather" not in backup.read_text(encoding="utf-8")  # the unread backup is gone
    assert summary.exists()  # the old summary is still there, without the gap
    # No other save: the host stopped here. Restart.
    index = _rebuilt(env)
    rows = {row["permission"]: row for row in permission_panel.plugin_panel("weather", index=index)["rows"]}
    assert rows[CONNECT]["unused_30d"] is None
    assert index.last_use_since() == first._created


def test_the_gap_file_is_read_with_the_summary(tmp_path):
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / GAP_FILE).write_text(json.dumps({"gap_at": _ts(timedelta(days=2))}), encoding="utf-8")
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": _ts(timedelta(days=31)),
        "plugins": {},
    }), encoding="utf-8")
    index = _index(tmp_path)
    assert index.last_use_since() == NOW - timedelta(days=2)
    assert index.save_summary() is True  # the summary takes it over
    assert json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["gap_at"] == _ts(timedelta(days=2))


@pytest.mark.parametrize("content", ["not json", "[]", '{"gap_at": "soon"}', "{}"])
def test_a_gap_file_that_is_not_one_is_a_gap_of_its_own(tmp_path, content):
    """Damaged, or a newer build's format: the gap it held is unknown."""
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    gap_file = tmp_path / "audit" / GAP_FILE
    gap_file.write_text(content, encoding="utf-8")
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": None, "plugins": {},
    }), encoding="utf-8")
    index = _index(tmp_path, created=NOW - timedelta(minutes=1))
    assert index.last_use_since() == index._created
    # Moved aside, kept for a look; the gap file now holds this run's start.
    assert (tmp_path / "audit" / (GAP_FILE + ".bad")).read_text(encoding="utf-8") == content
    assert json.loads(gap_file.read_text(encoding="utf-8"))["gap_at"] == index._created.isoformat()


def test_an_oversized_gap_file_is_copied_aside_only_as_far_as_it_was_read(tmp_path):
    from plugin.server.application.plugins.permission_usage import _GAP_MAX_BYTES, GAP_FILE

    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / GAP_FILE).write_bytes(b"x" * (_GAP_MAX_BYTES * 50))
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": None, "plugins": {},
    }), encoding="utf-8")
    index = _index(tmp_path, created=NOW - timedelta(minutes=1))
    assert index.last_use_since() == index._created
    assert (tmp_path / "audit" / (GAP_FILE + ".bad")).stat().st_size == _GAP_MAX_BYTES + 1


def test_an_unusable_gap_file_stays_until_this_runs_gap_replaces_it(tmp_path):
    """The host stops right after the unusable gap file was found, before
    this run's gap is written: the next start still counts a gap."""
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / GAP_FILE).write_text("{}", encoding="utf-8")
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": None, "plugins": {},
    }), encoding="utf-8")
    first = _index(tmp_path, created=NOW - timedelta(minutes=1))
    assert first._load_gap_marker() is False  # stopped here, nothing written
    index = _index(tmp_path)
    assert index.last_use_since() == index._created
    assert index.last_use_covers_days(30) is False


def test_a_gap_file_busy_for_a_moment_is_read_after_a_retry(tmp_path, monkeypatch):
    """Windows reports the file busy (e.g. a scanner) on the first open:
    read on a retry, so the run is not counted as a gap."""
    import builtins
    import errno
    import os

    import utils.file_utils as file_utils
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    gap_file = tmp_path / "audit" / GAP_FILE
    gap_file.write_text(json.dumps({"gap_at": _ts(timedelta(days=2))}), encoding="utf-8")
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": None, "plugins": {},
    }), encoding="utf-8")
    real_open = builtins.open
    busy = {"left": 2}  # two short backoffs (15 ms) before the read works

    def flaky(name, *args, **kwargs):
        if str(name) == str(gap_file) and busy["left"]:
            busy["left"] -= 1
            # As Windows' CRT open() reports a sharing violation: EACCES,
            # no winerror.
            raise PermissionError(errno.EACCES, "Permission denied", str(name))
        return real_open(name, *args, **kwargs)

    class _WindowsOs:
        name = "nt"

        def __getattr__(self, attr):
            return getattr(os, attr)

    monkeypatch.setattr(builtins, "open", flaky)
    monkeypatch.setattr(file_utils, "os", _WindowsOs())
    index = _index(tmp_path, created=NOW - timedelta(minutes=1))
    assert index.last_use_since() == NOW - timedelta(days=2)
    assert busy["left"] == 0


def test_a_gap_file_that_cannot_be_read_is_a_gap_of_its_own(tmp_path, monkeypatch):
    """E.g. locked for a moment at start: the gap it holds is unknown, so
    the run is covered only from its own start, and that is saved."""
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    gap_file = tmp_path / "audit" / GAP_FILE
    gap_file.write_text(json.dumps({"gap_at": _ts(timedelta(days=2))}), encoding="utf-8")
    _summary_path(tmp_path).write_text(json.dumps({
        "schema_version": 1, "covered_since": _ts(timedelta(days=90)), "gap_at": None, "plugins": {},
    }), encoding="utf-8")
    restore = _unreadable(monkeypatch, gap_file, "open")
    index = _index(tmp_path)
    assert index.last_use_since() == index._created
    restore()
    assert json.loads(gap_file.read_text(encoding="utf-8"))["gap_at"] == index._created.isoformat()
    assert json.loads(_summary_path(tmp_path).read_text(encoding="utf-8"))["gap_at"] == index._created.isoformat()


def test_a_gap_file_time_after_now_is_taken_as_now(tmp_path):
    from plugin.server.application.plugins.permission_usage import GAP_FILE

    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / GAP_FILE).write_text(json.dumps({"gap_at": _ts(-timedelta(days=10))}), encoding="utf-8")
    index = _index(tmp_path)
    index.observe({"ts": _ts(timedelta(days=90)), "kind": "usage_coverage_start"})
    assert index.last_use_since() == NOW
    # Written back as now: 31 days later the gap no longer matters.
    assert json.loads((tmp_path / "audit" / GAP_FILE).read_text(encoding="utf-8"))["gap_at"] == NOW.isoformat()
    assert index.save_summary() is True
    later = UsageIndex(now=lambda: NOW + timedelta(days=31), directory=str(tmp_path / "audit"))
    assert later.last_use_since() == NOW
    assert later.last_use_covers_days(30) is True


# ---------------------------------------------------------------------------
# Declared reasons in the display language
# ---------------------------------------------------------------------------


LOCALIZED_MANIFEST = """
[plugin]
id = "{pid}"
version = "1.0"

[permissions.require]
"system.network:connect" = {{ reason = "download", hosts = ["api.example.com"] }}
"system.fs:read" = {{ reason = {{ zh-CN = "导入", en = "import", ja = "インポート" }} }}

[permissions.ask]
"plugin_sdk.main_agent.memory:read" = {{ reason = {{ zh-CN = "城市", en = "city" }}, background = true, background_reason = {{ zh-CN = "每日", en = "daily", ja = "毎日" }} }}
"plugin_sdk.main_agent.messages:push" = {{ reason = {{ ja = "送信", ru = "отправка" }} }}
"""


def _declared(env, pid="localized", locale=None):
    return {
        row["permission"]: row["declared"]
        for row in permission_panel.plugin_panel(pid, index=env.index, locale=locale)["rows"]
        if row["declared"] is not None
    }


@pytest.mark.parametrize(
    ("locale", "fs_read", "memory", "memory_background", "push"),
    [
        # Exact language.
        ("ja", "インポート", "city", "毎日", "送信"),
        ("zh-CN", "导入", "城市", "每日", "送信"),
        # Same base language: zh-TW falls to zh-CN.
        ("zh-TW", "导入", "城市", "每日", "送信"),
        # Missing language: English, then the alphabetically first one.
        ("ko", "import", "city", "daily", "送信"),
        ("ru", "import", "city", "daily", "отправка"),
    ],
)
def test_localized_reasons_resolve_for_the_display_language(
    env, locale, fs_read, memory, memory_background, push
):
    env.plugin("localized", manifest=LOCALIZED_MANIFEST)

    declared = _declared(env, locale=locale)

    assert declared[FS_READ]["reason"] == fs_read
    assert declared[MEMORY]["reason"] == memory
    assert declared[MEMORY]["background_reason"] == memory_background
    assert declared[PUSH]["reason"] == push
    # A plain string is passed on unchanged in every language.
    assert declared[CONNECT]["reason"] == "download"
    assert declared[CONNECT]["background_reason"] is None
    assert declared[MEMORY]["background"] is True and declared[CONNECT]["hosts"] == ["api.example.com"]


def test_plain_string_reasons_are_unchanged(env):
    env.plugin("weather")

    declared = _declared(env, "weather", locale="ja")

    assert declared[MEMORY]["reason"] == "city"
    assert declared[MEMORY]["background_reason"] == "daily"
    assert declared[CONNECT]["reason"] == "download"


def test_without_a_request_language_the_app_language_is_used(env, monkeypatch):
    env.plugin("localized", manifest=LOCALIZED_MANIFEST)
    _app_language(monkeypatch, "zh-CN")

    declared = _declared(env)

    assert declared[FS_READ]["reason"] == "导入"
    assert declared[MEMORY]["background_reason"] == "每日"


def _route_reasons(response):
    assert response.status_code == 200, response.text
    rows = {row["permission"]: row["declared"] for row in response.json()["rows"]}
    return rows[FS_READ]["reason"], rows[MEMORY]["background_reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("ja", ("インポート", "毎日")),
        ("zh-TW", ("导入", "每日")),
        # Normalized as language_context does: a Steam language name, a region.
        ("schinese", ("导入", "每日")),
        ("ja-JP", ("インポート", "毎日")),
        # No parameter, or one that is not a supported language: the app language.
        (None, ("import", "daily")),
        ("xx", ("import", "daily")),
    ],
)
async def test_panel_route_resolves_reasons_for_the_locale_parameter(env, monkeypatch, locale, expected):
    env.plugin("localized", manifest=LOCALIZED_MANIFEST)
    _app_language(monkeypatch, "en")
    params = {"locale": locale} if locale else None

    response = await _call("GET", "/plugin-permissions/plugins/localized/panel", params=params)

    assert _route_reasons(response) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "body"), [("PUT", {"state": "granted"}), ("DELETE", None)])
async def test_decision_routes_return_the_panel_in_the_locale_parameter(env, monkeypatch, method, body):
    # The panel these return replaces the one on screen after Allow, Refuse
    # or Clear, so it must stay in the requested language.
    env.plugin("localized", manifest=LOCALIZED_MANIFEST)
    _app_language(monkeypatch, "en")

    response = await _call(
        method, f"/plugin-permissions/plugins/localized/permissions/{CONNECT}", body, params={"locale": "ja"}
    )

    assert _route_reasons(response) == ("インポート", "毎日")


@pytest.mark.asyncio
async def test_a_save_does_not_fail_when_the_locale_parameter_cannot_be_read(env, monkeypatch):
    # The parameter is read before the save: trouble with it must not lose the answer.
    env.plugin("localized", manifest=LOCALIZED_MANIFEST)
    _app_language(monkeypatch, "ja")

    def broken(_code):
        raise RuntimeError("language table unavailable")

    monkeypatch.setattr(language_utils, "is_supported_language_code", broken)

    response = await _call(
        "PUT", f"/plugin-permissions/plugins/localized/permissions/{CONNECT}", {"state": "granted"}, params={"locale": "ja"}
    )

    assert response.status_code == 200
    assert _route_reasons(response) == ("import", "daily")
    assert next(r for r in response.json()["rows"] if r["permission"] == CONNECT)["state"] == "granted"
