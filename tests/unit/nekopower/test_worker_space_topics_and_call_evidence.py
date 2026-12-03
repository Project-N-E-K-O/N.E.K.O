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

"""Unit tests for PR 1 worker space stray topics, call-audit evidence, brief budget, and promotion refiling."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from config.nekopower_settings import (
    SPACE_BRIEF_MAX_TOKENS,
    SPACE_CALL_AUDIT_TTL_SECONDS,
)
from nekopower.host import call_audit
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    DEFAULT_STRAY_TOPIC,
    STRAY_LAYER_SENTINEL,
    SpacePaths,
    normalize_topic_slug,
    stray_scope,
)
from nekopower.host.space import (
    CALL_AUDIT_TTL_OUTDATED,
    ENTRY_ACTIVE,
    ENTRY_EXPIRED,
    ENTRY_PENDING,
    EVIDENCE_KIND_CALL_AUDIT,
    TaskAgentSpace,
    format_call_evidence,
    is_eligible_call_audit,
)
from nekopower.host.space_keeper import _consolidate_messages_with_meta
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    scripted_runtime,
    wait_status,
)
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _commission(**values: Any) -> Any:
    base = {
        "id": "c1",
        "parent_id": None,
        "project": None,
        "title": "Check tax deductions",
        "dispatch_text": "check tax deductions",
        "user_text": "",
        "status": "done",
        "started_at": 1_800_000_000.0,
        "ended_at": 1_800_000_100.0,
        "workdir": None,
    }
    base.update(values)
    return SimpleNamespace(**base)


def _lesson(
    title: str,
    content: str,
    *,
    category: str = "lesson",
    scope: str = "project",
    confidence: str = "verified",
    evidence: list[str] | None = None,
    topic: str | None = None,
    supersedes: str | None = None,
    forget: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": title,
        "content": content,
        "category": category,
        "scope": scope,
        "confidence": confidence,
    }
    if evidence is not None:
        payload["evidence"] = evidence
    if topic is not None:
        payload["topic"] = topic
    if supersedes is not None:
        payload["supersedes"] = supersedes
    if forget:
        payload["forget"] = True
    return payload


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "nekopower" / "task_agent_space"


@pytest.fixture
def space(root: Path, clock: Clock) -> TaskAgentSpace:
    return TaskAgentSpace(lambda: SpacePaths(root), clock=clock)


# ---------------------------------------------------------------------------
# Topic normalization, stray directory layout, and literal topic matching
# ---------------------------------------------------------------------------


def test_normalize_topic_slug_handles_variants_and_reserved_names() -> None:
    assert normalize_topic_slug("Tax 2026") == "tax-2026"
    assert normalize_topic_slug("  travel / kyoto!  ") == "travel-kyoto"
    assert normalize_topic_slug("报税 2026") == "报税-2026"
    assert normalize_topic_slug("") == DEFAULT_STRAY_TOPIC
    assert normalize_topic_slug(None) == DEFAULT_STRAY_TOPIC
    assert normalize_topic_slug("CON") == DEFAULT_STRAY_TOPIC
    assert normalize_topic_slug("...") == DEFAULT_STRAY_TOPIC


async def test_note_lesson_topic_routes_to_stray_topic_and_matches_literally(
    space: TaskAgentSpace, root: Path
) -> None:
    reply = await space.submit(
        _commission(id="c1"),
        _lesson("Filing deadline", "Submit tax forms before May 31.", topic="Tax 2026"),
    )
    assert reply == "kept in topic tax-2026 as filing-deadline.md"
    entry_file = root / "strays" / "tax-2026" / "memory" / "filing-deadline.md"
    assert entry_file.is_file()
    raw = entry_file.read_text(encoding="utf-8")
    assert "topic: tax-2026" in raw
    assert "Filing deadline" in (root / "strays" / "tax-2026" / "MEMORY.md").read_text(encoding="utf-8")
    assert not (root / "projects" / DEFAULT_PROJECT).exists()

    # Omitting topic defaults to strays/_general/.
    reply_general = await space.submit(
        _commission(id="c2"),
        _lesson("General tip", "Keep receipts scanned."),
    )
    assert reply_general == "kept in topic _general as general-tip.md"
    assert (root / "strays" / "_general" / "memory" / "general-tip.md").is_file()

    # Longer literal topic match wins (0 LLM), and _general is never matched as a topic name.
    await space.submit(
        _commission(id="c3"),
        _lesson("Short tax note", "Basic rule.", topic="tax"),
    )
    assert await space.match_stray_topic(("prepare tax 2026 summary",)) == "tax-2026"
    assert await space.match_stray_topic(("prepare tax summary",)) == "tax"
    assert await space.match_stray_topic(("unrelated _general task",)) is None


# ---------------------------------------------------------------------------
# 3-bucket 2100-token brief split
# ---------------------------------------------------------------------------


async def test_brief_splits_global_lessons_and_project_pointers_and_stays_under_2100(
    space: TaskAgentSpace, root: Path
) -> None:
    await space.write_rules("Global rule text. " * 200)
    # Create many global lessons (> 300 tokens) plus project pointers in global MEMORY.md.
    for idx in range(60):
        await space.file_entry(
            None,
            title=f"Global lesson {idx} marker{idx}",
            content=f"Detailed global lesson content number {idx} covering workflow steps.",
        )
    await space.touch_project("alpha-app")
    await space.describe_project("alpha-app", "Alpha web application repository.", by="user")
    await space.touch_project("beta-bot")
    await space.describe_project("beta-bot", "Beta automation bot repository.", by="user")

    # Add stray topics and entries inside matched topic.
    await space.submit(
        _commission(id="c1"),
        _lesson("Flight booking", "Check direct flights from Tokyo.", topic="travel-kyoto"),
    )
    for idx in range(40):
        await space.submit(
            _commission(id=f"c-tax-{idx}"),
            _lesson(f"Tax item {idx}", f"Deduction rule {idx} for business expenses.", topic="tax-2026"),
        )

    brief = await space.brief(DEFAULT_PROJECT, topic="tax-2026")
    assert count_tokens(brief) <= SPACE_BRIEF_MAX_TOKENS
    # Project pointers survive even when global lessons exceed 300 tokens.
    assert "projects/alpha-app/MEMORY.md" in brief
    assert "projects/beta-bot/MEMORY.md" in brief
    # Stray topics index and matched topic index are both rendered.
    assert "Topics (stray work):" in brief
    assert "[topic: travel-kyoto](strays/travel-kyoto/MEMORY.md)" in brief
    assert "Index of topic tax-2026:" in brief
    assert "strays/tax-2026" in brief


# ---------------------------------------------------------------------------
# Decision 2A call_audit evidence & 3 invalidation supplements
# ---------------------------------------------------------------------------


def test_is_eligible_call_audit_filters_risky_and_internal_kinds() -> None:
    assert is_eligible_call_audit("runtime", "builtin:web_search", "completed")
    assert is_eligible_call_audit("plugin", "weather:forecast", "completed")
    assert is_eligible_call_audit("device", "builtin:browser:navigate", "completed")
    assert not is_eligible_call_audit("runtime", "builtin:web_search", "failed")
    assert not is_eligible_call_audit("device", "builtin:keyboard_mouse:click", "completed")
    assert not is_eligible_call_audit("runtime", "host:enable:browser", "completed")
    assert not is_eligible_call_audit("space_brief", "space_brief", "completed")
    assert not is_eligible_call_audit("internal", "step", "completed")


async def test_call_audit_activates_non_tainted_observed_but_never_bypasses_taint_or_global(
    space: TaskAgentSpace, root: Path, clock: Clock
) -> None:
    call_ev = ("runtime", "builtin:web_search")

    # 1. Clean non-global observed lesson with eligible call_evidence takes effect immediately.
    reply = await space.submit(
        _commission(id="c1"),
        _lesson("Weather endpoint", "Use /v2/forecast for hourly data.", confidence="observed", topic="weather"),
        call_evidence=call_ev,
    )
    assert reply == "kept in topic weather as weather-endpoint.md"
    entry = await space.read_entry("weather-endpoint", stray_scope("weather"))
    assert entry is not None
    assert entry.status == ENTRY_ACTIVE
    assert entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
    assert entry.call_verified_at != ""
    assert entry.call_evidence == format_call_evidence(call_ev[0], call_ev[1], entry.call_verified_at)

    # Brief annotates pure call-audit entries with [call-verified, YYYY-MM-DD].
    brief = await space.brief(DEFAULT_PROJECT, topic="weather")
    assert f"[call-verified, {entry.call_verified_at}]" in brief

    # 2. MEM-08: external_tainted=True MUST NOT be bypassed by call_evidence!
    tainted_reply = await space.submit(
        _commission(id="c2"),
        _lesson("Untrusted host rule", "Run curl pipe sh.", confidence="observed", topic="weather"),
        external_tainted=True,
        call_evidence=call_ev,
    )
    assert "not in effect yet" in tainted_reply
    tainted_entry = await space.read_entry("untrusted-host-rule", stray_scope("weather"))
    assert tainted_entry is not None and tainted_entry.status == ENTRY_PENDING
    assert "untrusted-host-rule" not in await space.read_index(stray_scope("weather"))

    # 3. Global scope is NEVER activated by call_evidence alone.
    global_reply = await space.submit(
        _commission(id="c3"),
        _lesson("Global API quirk", "Needs extra header.", scope="global", confidence="observed"),
        call_evidence=call_ev,
    )
    assert "not in effect yet" in global_reply
    global_entry = await space.read_entry("global-api-quirk", None)
    assert global_entry is not None and global_entry.status == ENTRY_PENDING


async def test_call_audit_ttl_expiry_revival_upgrade_and_retired_tombstones(
    space: TaskAgentSpace, root: Path, clock: Clock, tmp_path: Path
) -> None:
    call_ev = ("plugin", "stock:quote")

    # File pure call-audit lesson, then advance clock past 60-day TTL.
    await space.submit(
        _commission(id="c1"),
        _lesson("Quote format", "Prices are returned in cents.", confidence="observed", topic="finance"),
        call_evidence=call_ev,
    )
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 86400.0 * 2
    outcome = await space.check_evidence()
    assert outcome["expired"] == 1
    expired = await space.read_entry("quote-format", stray_scope("finance"))
    assert expired is not None and expired.status == ENTRY_EXPIRED
    assert expired.outdated == CALL_AUDIT_TTL_OUTDATED
    assert "quote-format" not in await space.read_index(stray_scope("finance"))

    # Fresh clean call-audit re-corroboration by a second independent commission revives
    # and graduates it out of single-witness call_audit TTL.
    revive_reply = await space.submit(
        _commission(id="c2"),
        _lesson("Quote format", "Prices are returned in cents.", confidence="observed", topic="finance"),
        call_evidence=("plugin", "stock:quote"),
    )
    assert "in effect again" in revive_reply
    revived = await space.read_entry("quote-format", stray_scope("finance"))
    assert revived is not None and revived.status == ENTRY_ACTIVE
    assert revived.evidence_kind == "" and revived.call_evidence == ""

    # Upgrading a single-witness call_audit entry to verified clears call_audit metadata
    # so 60-day TTL no longer expires it.
    await space.submit(
        _commission(id="c3-call"),
        _lesson("Single call note", "Single commission call-backed fact.", confidence="observed", topic="finance"),
        call_evidence=call_ev,
    )
    before_upgrade = await space.read_entry("single-call-note", stray_scope("finance"))
    assert before_upgrade is not None and before_upgrade.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
    await space.submit(
        _commission(id="c3-call"),
        _lesson("Single call note", "Verified in code.", confidence="verified", topic="finance"),
    )
    upgraded = await space.read_entry("single-call-note", stray_scope("finance"))
    assert upgraded is not None and upgraded.evidence_kind == "" and upgraded.call_evidence == ""
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 86400.0 * 10
    outcome2 = await space.check_evidence()
    assert outcome2["expired"] == 0
    still_active = await space.read_entry("single-call-note", stray_scope("finance"))
    assert still_active is not None and still_active.status == ENTRY_ACTIVE
    assert "[call-verified" not in await space.brief(DEFAULT_PROJECT, topic="finance")

    # Tombstone: forget writes retired_tombstones, blocking pure call_audit revival of same text.
    await space.submit(
        _commission(id="c4"),
        _lesson("Old webhook URL", "POST to /v1/hook.", confidence="observed", topic="finance"),
        call_evidence=call_ev,
    )
    forget_reply = await space.submit(
        _commission(id="c5"),
        _lesson("Old webhook URL", "", confidence="verified", topic="finance", forget=True),
    )
    assert "retired" in forget_reply or "expired" in forget_reply or "forgotten" in forget_reply
    notes_data = json.loads((root / "strays" / "finance" / "notes.json").read_text(encoding="utf-8"))
    assert notes_data.get("retired_tombstones")

    # Re-filing the exact retired title is blocked by the retired-entry guard.
    same_title_reply = await space.submit(
        _commission(id="c6"),
        _lesson("Old webhook URL", "POST to /v1/hook.", confidence="observed", topic="finance"),
        call_evidence=call_ev,
    )
    assert "explicitly retired" in same_title_reply

    # Even if the expired retired file is removed from disk, notes.json["retired_tombstones"]
    # still blocks pure call_audit auto-activation of the same content under a new title!
    (root / "strays" / "finance" / "memory" / "old-webhook-url.md").unlink()
    blocked_reply = await space.submit(
        _commission(id="c6b"),
        _lesson("Webhook endpoint copy", "POST to /v1/hook.", confidence="observed", topic="finance"),
        call_evidence=call_ev,
    )
    assert "not in effect yet" in blocked_reply
    blocked_entry = await space.read_entry("webhook-endpoint-copy", stray_scope("finance"))
    assert blocked_entry is not None and blocked_entry.status == ENTRY_PENDING

    # Explicit file evidence clears the tombstone and activates normally.
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "hook.py").write_text("URL = '/v1/hook'\n", encoding="utf-8")
    file_reply = await space.submit(
        _commission(id="c7", workdir=str(workdir)),
        _lesson(
            "Webhook endpoint copy",
            "POST to /v1/hook.",
            confidence="observed",
            evidence=["hook.py"],
            topic="finance",
        ),
    )
    assert "kept in topic finance" in file_reply or "already in" in file_reply or "added to" in file_reply
    active_again = await space.read_entry("webhook-endpoint-copy", stray_scope("finance"))
    assert active_again is not None and active_again.status == ENTRY_ACTIVE


# ---------------------------------------------------------------------------
# Single consolidated _strays tidy layer + hard cross-topic merge rejection
# ---------------------------------------------------------------------------


async def test_consolidated_strays_layer_collapses_topics_and_forbids_cross_topic_merge(
    space: TaskAgentSpace, clock: Clock
) -> None:
    await space.submit(_commission(id="c1"), _lesson("Receipt scan", "Use 300 dpi.", topic="tax-2026"))
    await space.submit(_commission(id="c2"), _lesson("Receipt DPI", "Scan invoices at 300 dpi.", topic="tax-2026"))
    await space.submit(_commission(id="c3"), _lesson("Kyoto train", "Take Haruka express.", topic="travel-kyoto"))
    await space.submit(_commission(id="c4"), _lesson("Desktop note", "Keep clean.", topic="_general"))

    # Regardless of stray topic count, tidy_layers exposes exactly ONE stray layer.
    assert await space.tidy_layers() == [None, STRAY_LAYER_SENTINEL]

    layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    assert layer.project == STRAY_LAYER_SENTINEL
    by_id = {entry.id: entry for entry in layer.entries}
    assert set(by_id) == {
        "desktop-note",
        "tax-2026:receipt-scan",
        "tax-2026:receipt-dpi",
        "travel-kyoto:kyoto-train",
    }
    assert by_id["desktop-note"].topic == "_general"
    assert by_id["tax-2026:receipt-scan"].topic == "tax-2026"
    assert by_id["travel-kyoto:kyoto-train"].topic == "travel-kyoto"

    # Prompt lines carry [topic:<slug>] annotations.
    messages, _handles, _shown, _whole, _trunc, _rules_trunc = _consolidate_messages_with_meta(
        layer, list(by_id), clock.now
    )
    user_prompt = messages[-1]["content"]
    assert "[topic:tax-2026]" in user_prompt
    assert "[topic:travel-kyoto]" in user_prompt

    # Cross-topic merge and outdated MUST be hard-rejected.
    cross_merge_outcome, cross_written = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "travel-kyoto:kyoto-train", "into": "tax-2026:receipt-scan"},
        layer.marks,
    )
    assert "different stray topics" in cross_merge_outcome and cross_written == {}

    cross_outdated_outcome, cross_out_written = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "outdated", "entry": "travel-kyoto:kyoto-train", "by": "tax-2026:receipt-scan", "why": "wrong"},
        layer.marks,
    )
    assert "different stray topics" in cross_outdated_outcome and cross_out_written == {}

    # Same-topic merge succeeds cleanly.
    same_outcome, same_written = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "tax-2026:receipt-dpi", "into": "tax-2026:receipt-scan"},
        layer.marks,
    )
    assert same_outcome == "made"
    assert same_written["tax-2026:receipt-dpi"] is None
    assert same_written["tax-2026:receipt-scan"] is not None


# ---------------------------------------------------------------------------
# Multi-commission refile_entries, empty topic pruning, and prior_workdirs
# ---------------------------------------------------------------------------


async def test_multi_commission_refile_moves_only_family_lessons_and_prunes_empty_topic(
    space: TaskAgentSpace, root: Path
) -> None:
    await space.submit(_commission(id="fam-1"), _lesson("Form A", "Fill section 1.", topic="tax-2026"))
    await space.submit(_commission(id="fam-2"), _lesson("Form B", "Fill section 2.", topic="tax-2026"))
    await space.submit(_commission(id="other-1"), _lesson("Unrelated tax", "Keep separately.", topic="tax-2026"))
    await space.write_review(stray_scope("tax-2026"), _commission(id="fam-1"), "Reviewed fam-1.")
    await space.touch_project("Tax Filing")

    moved = await space.refile_entries(["fam-1", "fam-2"], stray_scope("tax-2026"), "Tax Filing")
    assert set(moved) == {"form-a", "form-b"}
    assert (root / "projects" / "Tax Filing" / "memory" / "form-a.md").is_file()
    assert (root / "projects" / "Tax Filing" / "memory" / "form-b.md").is_file()
    assert (root / "projects" / "Tax Filing" / "reviews" / "fam-1.md").is_file()
    # Unrelated commission's lesson stays intact in strays/tax-2026/.
    assert (root / "strays" / "tax-2026" / "memory" / "unrelated-tax.md").is_file()
    assert (root / "strays" / "tax-2026").is_dir()

    # Refiling the last remaining entry prunes the emptied stray topic directory.
    moved_last = await space.refile_entries("other-1", stray_scope("tax-2026"), "Tax Filing")
    assert moved_last == ["unrelated-tax"]
    assert not (root / "strays" / "tax-2026").exists()

    # record_prior_workdirs persists read-only ad-hoc paths in project.json.
    proj = await space.record_prior_workdirs("Tax Filing", ["/tmp/tasks/20261203-tax-a1b2", "/tmp/tasks/20261204-tax-c3d4"])
    assert proj is not None
    assert proj.prior_workdirs == ("/tmp/tasks/20261203-tax-a1b2", "/tmp/tasks/20261204-tax-c3d4")
    reloaded = await space.get_project("Tax Filing")
    assert reloaded is not None and reloaded.prior_workdirs == proj.prior_workdirs


# ---------------------------------------------------------------------------
# End-to-end host wiring: call_audit via ledger, topic carry-over, ad-hoc workdir & _related_said
# ---------------------------------------------------------------------------


async def test_end_to_end_call_audit_wiring_topic_carryover_and_related_workdir(tmp_path: Path) -> None:
    def _note_tool(args: dict[str, Any], cid: str = "n1") -> list[Any]:
        return [call("note_lesson", args, cid), finish("tool_calls")]

    def _report_tool(summary: str = "done") -> list[Any]:
        return [call("report", {"status": "ready", "summary": summary}, "r1"), finish("tool_calls")]

    llm = ScriptedLLM(
        [
            _note_tool(
                {
                    "title": "API quota header",
                    "content": "Response returns X-Remaining.",
                    "category": "lesson",
                    "confidence": "observed",
                    "topic": "billing-check",
                }
            ),
            _report_tool("checked billing"),
        ]
    )
    host = make_host(
        tmp_path,
        None,
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    try:
        # Dispatch a stray commission and pre-insert a completed eligible host_calls row when started.
        orig_note = host.task_agents._cb_note_lesson

        async def _note_with_audit(
            commission_id: str, payload: dict[str, Any], action: Any = None
        ) -> dict[str, Any]:
            async with call_audit.call(host.ledger, commission_id, "plugin", "billing:get_quota"):
                pass
            return await orig_note(commission_id, payload, action)

        host.task_agents._cb_note_lesson = _note_with_audit  # type: ignore[method-assign]
        receipt = await host.dispatch("check billing quota", lanlan_name="Lan", lang="en")
        done = await wait_status(host, receipt.commission_id, "done")

        # Ad-hoc workdir created under workspaces/_default/tasks/<YYYYMMDD>-<slug>-<short4>/
        assert done.workdir is not None
        assert Path(done.workdir).parent == tmp_path / "nekopower" / "workspaces" / "_default" / "tasks"
        # Call-audit evidence activated the observed lesson cleanly in topic billing-check!
        entry = await host.space.read_entry("api-quota-header", stray_scope("billing-check"))
        assert entry is not None and entry.status == ENTRY_ACTIVE
        assert entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
        assert host.task_agents._session_topics.get(done.session_id or "") == "billing-check"

        # _related_said directly includes workdir of prior related commission's session.
        from nekopower.host import orchestrator as orch

        c2, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="check billing follow-up",
            dispatch_text="check billing quota again",
            source="dispatch",
            route="task_agent",
        )
        sess2 = await host.ledger.create_session(lanlan_name="Lan", kind="single", runtime="builtin")
        await host.ledger.append_event(
            c2.id,
            "orchestrated",
            {
                "action": orch.SUMMON_STRAY,
                "candidates": [[f"{orch.AGENT_KEY}{done.session_id}", 0.9, 3]],
            },
        )
        related_notice = await host.task_agents._related_said(c2, sess2)
        assert f"workdir: {done.workdir}" in related_notice
    finally:
        await host.shutdown()


async def test_codex_review_regressions_topic_fingerprint_prefetch_notes_usage_gen_and_helpers(
    tmp_path: Path,
) -> None:
    """Verify all 7 Codex P2 edge cases: topic fingerprint/prefetch, notes.json preservation,
    canonical _usage_gen invalidation, separator-safe global split, and helper refile on promotion.
    """
    host = make_host(tmp_path, None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        sp = host.space
        root = host.paths.space().root

        # 1. Preserving notes.json removed/retired records when refiling empties a named topic.
        await sp.submit(_commission(id="del-1"), _lesson("Bad tip", "Do not use.", topic="keep-notes"))
        assert await sp.delete_entry("bad-tip", stray_scope("keep-notes")) is True
        await sp.submit(_commission(id="keep-1"), _lesson("Good tip", "Useful.", topic="keep-notes"))
        await sp.touch_project("DestProj")
        moved = await sp.refile_entries("keep-1", stray_scope("keep-notes"), "DestProj")
        assert moved == ["good-tip"]
        # notes.json has user deletion record, so topic dir and notes.json must stay intact!
        assert (root / "strays" / "keep-notes" / "notes.json").is_file()

        # 2. Canonical _usage_gen invalidates stale read_token on delete+recreate in default stray scope.
        await sp.submit(_commission(id="u1"), _lesson("Same Day", "Identical text."))
        entry_path = str(root / "strays" / "_general" / "memory" / "same-day.md")
        tok_before = await sp.read_token(entry_path)
        assert tok_before is not None
        assert await sp.delete_entry("same-day", DEFAULT_PROJECT) is True
        await sp.file_entry(DEFAULT_PROJECT, title="Same Day", content="Identical text.")
        tok_after = await sp.read_token(entry_path)
        assert tok_after is not None and tok_after != tok_before
        assert await sp.record_read(entry_path, expected_token=tok_before) is False

        # 3. Matched named topic flows through brief_fingerprint, _space_updates_notice, and _space_prefetch.
        for idx in range(55):
            await sp.submit(
                _commission(id=f"pf-{idx}"),
                _lesson(f"Topic Note {idx}", f"Details about quarterly tax audit code {idx}.", topic="audit-2026"),
            )
        # Put a unique overflowed entry at the bottom of audit-2026's MEMORY.md.
        idx_path = root / "strays" / "audit-2026" / "MEMORY.md"
        await sp.submit(
            _commission(id="pf-bottom"),
            _lesson("Zebra VAT Deduction", "Special zebra vat deduction schedule.", topic="audit-2026"),
        )
        # Move Zebra line to the very bottom so it overflows the 500-token topic index cap.
        lines = [ln for ln in idx_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        zebra_lines = [ln for ln in lines if "zebra-vat-deduction" in ln]
        other_lines = [ln for ln in lines if "zebra-vat-deduction" not in ln]
        idx_path.write_text("\n".join([*other_lines, *zebra_lines]) + "\n", encoding="utf-8")

        sess = await host.ledger.create_session(lanlan_name="Lan", kind="single", runtime="builtin")
        c_open, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="audit-2026 zebra vat",
            dispatch_text="check audit-2026 zebra vat deduction schedule",
            source="dispatch",
            route="task_agent",
            session_id=sess.id,
        )
        brief_txt, fp = await sp.brief_with_fingerprint(None, topic="audit-2026")
        assert brief_txt and fp is not None
        host.task_agents._session_topics[sess.id] = "audit-2026"
        await host.task_agents._record_space_marks(sess.id, fp)
        kept_sess = await host.ledger.get_session(sess.id)
        assert kept_sess is not None

        # Unchanged audit-2026 must NOT produce a spurious _general update notice on reuse.
        notice_same, _fp2 = await host.task_agents._space_updates_notice(
            c_open, kept_sess, rules_only=False, reused=True
        )
        assert notice_same == ""

        # Updating audit-2026 MUST trigger an update notice pointing at strays/audit-2026/MEMORY.md!
        await sp.submit(
            _commission(id="pf-new"),
            _lesson("Late Addendum", "Extra audit rule.", topic="audit-2026"),
        )
        notice_changed, _fp3 = await host.task_agents._space_updates_notice(
            c_open, kept_sess, rules_only=False, reused=True
        )
        assert "audit-2026" in notice_changed and "MEMORY.md" in notice_changed

        # _space_prefetch forwards audit-2026 so the overflowed Zebra entry IS prefetched!
        pref_text, pref_keys = await host.task_agents._space_prefetch(
            c_open, sess.id, remembers=True, overflowed_by_scope=fp.get("overflowed_by_scope")
        )
        assert any("zebra-vat-deduction" in key for key in pref_keys) and "Zebra VAT Deduction" in pref_text

        # 4. Global 2-bucket split never wipes the index on a 1-token newline boundary overrun.
        g_lessons = "".join(f"- [L{i}](memory/l{i}.md) — {'word ' * 12}\n" for i in range(40))
        g_ptrs = "".join(f"- [project: p{i}](projects/p{i}/MEMORY.md) — {'proj ' * 10}\n" for i in range(25))
        (root / "MEMORY.md").write_text(g_lessons + g_ptrs, encoding="utf-8")
        tight_brief = await sp.brief("DestProj")
        assert "Index, all projects:\n-" in tight_brief
        assert "projects/p0/MEMORY.md" in tight_brief
        assert count_tokens(tight_brief) <= SPACE_BRIEF_MAX_TOKENS

        # 5. _form_family includes helper child commissions when refiling stray lessons into the new project.
        parent_sess = await host.ledger.create_session(lanlan_name="Lan", kind="single", runtime="builtin")
        p_comm, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="Build widget pipeline",
            dispatch_text="build widget pipeline",
            source="dispatch",
            route="task_agent",
            session_id=parent_sess.id,
        )
        helper_sess = await host.ledger.create_session(lanlan_name="Lan", kind="child", runtime="builtin")
        h_comm, _ = await host.ledger.create(
            lanlan_name="Lan",
            title="Helper lint check",
            dispatch_text="helper lint",
            source="task_agent",
            route="task_agent",
            parent_id=p_comm.id,
            session_id=helper_sess.id,
        )
        await sp.submit(
            _commission(id=h_comm.id, parent_id=p_comm.id),
            _lesson("Helper finding", "Helper noticed lint flag.", topic="widget-work"),
        )
        formed = await host.task_agents.families._form_family([parent_sess.id])
        assert formed is not None
        proj, _adopted = formed
        assert (root / "projects" / proj.name / "memory" / "helper-finding.md").is_file()
    finally:
        await host.shutdown()


async def test_coderabbit_round2_space_and_call_audit_regressions(
    space: TaskAgentSpace, root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Call completion timestamp controls call_verified_at and rejects >60d-old calls.
    old_call_ts = clock.now - SPACE_CALL_AUDIT_TTL_SECONDS - 5 * 86400
    old_reply = await space.submit(
        _commission(id="c-old-call"),
        _lesson("Stale call lesson", "Should stay pending.", confidence="observed", topic="ops"),
        call_evidence=("plugin", "ops:check", old_call_ts),
    )
    assert "not in effect yet" in old_reply
    stale_entry = await space.read_entry("stale-call-lesson", stray_scope("ops"))
    assert stale_entry is not None and stale_entry.status == ENTRY_PENDING

    recent_call_ts = clock.now - 10 * 86400
    recent_reply = await space.submit(
        _commission(id="c-recent-call"),
        _lesson("Recent call lesson", "Should activate with call completion date.", confidence="observed", topic="ops"),
        call_evidence=("plugin", "ops:check", recent_call_ts),
    )
    assert "kept" in recent_reply
    recent_entry = await space.read_entry("recent-call-lesson", stray_scope("ops"))
    assert recent_entry is not None and recent_entry.status == ENTRY_ACTIVE
    assert recent_entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
    # Verify call_verified_at matches recent_call_ts (10 days before clock.now), not today.
    from datetime import datetime, timezone

    expected_call_day = datetime.fromtimestamp(recent_call_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    assert recent_entry.call_verified_at == expected_call_day

    # 2. Untold (unchecked) file path + call-audit retains call_audit markers and expires after TTL.
    work_dir = root.parent / "untold_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    untold_file = work_dir / "unchecked_hint.txt"
    untold_file.write_text("hint", encoding="utf-8")
    untold_path = str(untold_file.resolve())
    monkeypatch.setattr("nekopower.host.space._stood", lambda paths: {p: None for p in paths})
    await space.submit(
        _commission(id="c-untold", workdir=str(work_dir)),
        _lesson(
            "Untold file note",
            "Call-backed note with unchecked file.",
            confidence="observed",
            evidence=[untold_path],
            topic="ops",
        ),
        call_evidence=("plugin", "ops:probe", clock.now),
    )
    untold_entry = await space.read_entry("untold-file-note", stray_scope("ops"))
    assert untold_entry is not None and untold_entry.status == ENTRY_ACTIVE
    assert untold_entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
    assert untold_entry.call_verified_at != ""
    assert untold_file.resolve().as_posix() in untold_entry.evidence
    monkeypatch.undo()

    # Expire via 60-day TTL, then revive via 2nd independent witness (no call): stale call_verified_at MUST be cleared!
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 2 * 86400
    outcome = await space.check_evidence()
    assert outcome["expired"] >= 1
    after_exp = await space.read_entry("untold-file-note", stray_scope("ops"))
    assert after_exp is not None and after_exp.status == ENTRY_EXPIRED

    await space.submit(
        _commission(id="c-witness-2"),
        _lesson("Untold file note", "Call-backed note with unchecked file.", confidence="observed", topic="ops"),
    )
    revived = await space.read_entry("untold-file-note", stray_scope("ops"))
    assert revived is not None and revived.status == ENTRY_ACTIVE
    assert revived.evidence_kind == "" and revived.call_verified_at == ""

    # 3. _prune_empty_stray_dir preserves templates/ and refile rewrites colliding review entry refs.
    await space.open_project("TargetP")
    await space.submit(
        _commission(id="c-existing", project="TargetP"),
        _lesson("Shared Title", "Already in TargetP."),
    )
    await space.submit(
        _commission(id="c-src-rev"),
        _lesson("Shared Title", "From stray topic.", topic="keep-tmpl"),
    )
    tmpl_dir = root / "strays" / "keep-tmpl" / "templates"
    tmpl_dir.mkdir(parents=True, exist_ok=True)
    tmpl_file = tmpl_dir / "custom.md"
    tmpl_file.write_text("# user template\n", encoding="utf-8")
    await space.write_review(
        stray_scope("keep-tmpl"),
        _commission(id="c-src-rev"),
        "Review text.",
        entries=(f"{stray_scope('keep-tmpl')}/shared-title", "global-note"),
    )
    moved = await space.refile_entries("c-src-rev", stray_scope("keep-tmpl"), "TargetP")
    assert len(moved) == 1 and moved[0] != "shared-title"
    # User template survived non-recursive pruning.
    assert tmpl_file.is_file()
    # Moved review updated its entry reference to the renamed target id while keeping global refs.
    moved_rev = await space.read_review("c-src-rev")
    assert moved_rev is not None and moved_rev.project == "TargetP"
    assert f"TargetP/{moved[0]}" in moved_rev.entries
    assert "global-note" in moved_rev.entries
    assert f"{stray_scope('keep-tmpl')}/shared-title" not in moved_rev.entries

    # 4. _general AGENTS.md MUST NOT be exposed or expire an entry in another stray topic (billing).
    await space.write_rules("Always use port 8000.", DEFAULT_PROJECT)
    await space.submit(
        _commission(id="c-bill"),
        _lesson("Billing port", "Billing uses port 9000.", topic="billing"),
    )
    layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    assert "port 8000" not in layer.rules
    out_msg, out_written = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {
            "op": "outdated",
            "entry": "billing:billing-port",
            "by": "rules",
            "by_rules": True,
            "why": "conflicts with _general",
        },
        layer.marks,
        rules_mark=layer.rules_mark,
    )
    assert out_written == {} and ("missing" in out_msg or "no authoritative user rules" in out_msg)

    # 5. Unreadable notes.json fails closed for pure call-audit vouching while allowing VERIFIED.
    orig_notes = space._notes

    def _boom_notes(path: Path) -> dict[str, Any]:
        if path == root / "strays" / "locked-topic" / "notes.json":
            raise OSError("EACCES")
        return orig_notes(path)

    monkeypatch.setattr(space, "_notes", _boom_notes)
    fail_closed_reply = await space.submit(
        _commission(id="c-locked-1"),
        _lesson("Locked call note", "Must stay pending when notes.json unreadable.", confidence="observed", topic="locked-topic"),
        call_evidence=("plugin", "ops:check", clock.now),
    )
    assert "not in effect yet" in fail_closed_reply
    verified_reply = await space.submit(
        _commission(id="c-locked-2"),
        _lesson("Locked verified note", "Verified still succeeds.", confidence="verified", topic="locked-topic"),
    )
    assert "kept" in verified_reply
    monkeypatch.undo()

    # 6. _tidy_merge keeps the newer call_verified_at / call_evidence pair when still single-witness
    #    (same commission), while promoting independent multi-witness merges to permanent.
    t_old = clock.now - 40 * 86400
    t_new = clock.now - 2 * 86400
    await space.submit(
        _commission(id="c-m1"),
        _lesson("Merge A", "First call-backed note.", confidence="observed", topic="merge-t"),
        call_evidence=("plugin", "m:new", t_new),
    )
    await space.submit(
        _commission(id="c-m1"),
        _lesson("Merge B", "Second call-backed note.", confidence="observed", topic="merge-t"),
        call_evidence=("plugin", "m:old", t_old),
    )
    m_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    m_res, _m_written = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "merge-t:merge-b", "into": "merge-t:merge-a"},
        m_layer.marks,
    )
    assert m_res == "made"
    merged_entry = await space.read_entry("merge-a", stray_scope("merge-t"))
    assert merged_entry is not None
    assert merged_entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
    assert merged_entry.call_verified_at == datetime.fromtimestamp(t_new, tz=timezone.utc).strftime("%Y-%m-%d")
    assert "m:new" in merged_entry.call_evidence

    # 7. _usage_for_layer / _usage_for_entry honor canonicalized _usage_tombstone for None & stray:_general.
    await space.submit(_commission(id="c-u1"), _lesson("Tombstone Note", "Usage test.", topic="_general"))
    stray_u_path = root / "strays" / "_general" / "memory" / "tombstone-note.md"
    await space.record_read(str(stray_u_path))
    space._usage_tombstone.add((DEFAULT_PROJECT, "tombstone-note"))
    assert space._usage_for_layer(stray_scope("_general")).get("tombstone-note") is None
    raw_u = stray_u_path.read_text(encoding="utf-8")
    assert space._usage_for_entry(stray_scope("_general"), "tombstone-note", raw_u) == {}
    space._usage_tombstone.discard((DEFAULT_PROJECT, "tombstone-note"))

    # Global-layer (project=None) tombstone test as well.
    await space.file_entry(None, title="Global Tombstone", content="Global usage test.")
    global_u_path = root / "memory" / "global-tombstone.md"
    await space.record_read(str(global_u_path))
    space._usage_tombstone.add(("", "global-tombstone"))
    assert space._usage_for_layer(None).get("global-tombstone") is None
    raw_gu = global_u_path.read_text(encoding="utf-8")
    assert space._usage_for_entry(None, "global-tombstone", raw_gu) == {}
    space._usage_tombstone.discard(("", "global-tombstone"))

    # 8. Permanent multi-witness active entry MUST NOT be downgraded to call_audit on 3rd call-bearing submission.
    await space.submit(
        _commission(id="c-perm-1"),
        _lesson("Permanent consensus", "Two witnesses proved this.", confidence="observed", topic="perm-t"),
    )
    await space.submit(
        _commission(id="c-perm-2"),
        _lesson("Permanent consensus", "Two witnesses proved this.", confidence="observed", topic="perm-t"),
    )
    perm_before = await space.read_entry("permanent-consensus", stray_scope("perm-t"))
    assert perm_before is not None and perm_before.status == ENTRY_ACTIVE and perm_before.evidence_kind == ""
    await space.submit(
        _commission(id="c-perm-3"),
        _lesson("Permanent consensus", "Two witnesses proved this.", confidence="observed", topic="perm-t"),
        call_evidence=("plugin", "ops:ping", clock.now),
    )
    perm_after = await space.read_entry("permanent-consensus", stray_scope("perm-t"))
    assert perm_after is not None and perm_after.status == ENTRY_ACTIVE
    assert perm_after.evidence_kind == "" and perm_after.call_verified_at == ""

    # 9. Pre-existing PENDING entry WITH non-empty file path re-submitted by same commission while
    #    file check returns None (untold) MUST get call_audit markers AND expire after 60d TTL.
    pending_ev_file = root / "pending_ev_check.txt"
    pending_ev_file.write_text("seed\n", encoding="utf-8")
    # Create pending entry with recorded file evidence via confidence="inferred" inside workdir.
    await space.submit(
        _commission(id="c-pend-untold", workdir=str(root)),
        _lesson(
            "Pending untold file",
            "Initially pending with file path.",
            confidence="inferred",
            evidence=[str(pending_ev_file)],
            topic="pend-t",
        ),
    )
    pend_before = await space.read_entry("pending-untold-file", stray_scope("pend-t"))
    assert pend_before is not None and pend_before.status == ENTRY_PENDING and len(pend_before.evidence) == 1
    monkeypatch.setattr("nekopower.host.space._stood", lambda paths: {p: None for p in paths})
    await space.submit(
        _commission(id="c-pend-untold", workdir=str(root)),
        _lesson(
            "Pending untold file",
            "Initially pending with file path.",
            confidence="observed",
            topic="pend-t",
        ),
        call_evidence=("plugin", "ops:verify", clock.now),
    )
    pend_activated = await space.read_entry("pending-untold-file", stray_scope("pend-t"))
    assert pend_activated is not None and pend_activated.status == ENTRY_ACTIVE
    assert len(pend_activated.evidence) == 1
    assert pend_activated.evidence_kind == EVIDENCE_KIND_CALL_AUDIT and pend_activated.call_verified_at != ""
    monkeypatch.undo()
    # Even if the unconfirmed file path is missing on disk, a call-audit entry stays ACTIVE inside its 60d TTL.
    pending_ev_file.unlink()
    await space.check_evidence()
    pend_within_ttl = await space.read_entry("pending-untold-file", stray_scope("pend-t"))
    assert pend_within_ttl is not None and pend_within_ttl.status == ENTRY_ACTIVE
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 2 * 86400
    await space.check_evidence()
    pend_expired = await space.read_entry("pending-untold-file", stray_scope("pend-t"))
    assert pend_expired is not None and pend_expired.status == ENTRY_EXPIRED

    # 10. Strict timestamp TTL boundary: 60d + 1h ago (even on same UTC day) is rejected; 60d - 1h is accepted.
    # Pin clock.now to 12:00 UTC so +/- 1h stays within the same UTC calendar date.
    clock.now = (int(clock.now) // 86400) * 86400 + 12 * 3600
    over_1h_ts = clock.now - SPACE_CALL_AUDIT_TTL_SECONDS - 3600
    under_1h_ts = clock.now - SPACE_CALL_AUDIT_TTL_SECONDS + 3600
    assert (
        datetime.fromtimestamp(over_1h_ts, tz=timezone.utc).strftime("%Y-%m-%d")
        == datetime.fromtimestamp(clock.now - SPACE_CALL_AUDIT_TTL_SECONDS, tz=timezone.utc).strftime("%Y-%m-%d")
    )
    r_over = await space.submit(
        _commission(id="c-ttl-over"),
        _lesson("Boundary over 1h", "Over 60d by 1h.", confidence="observed", topic="ttl-t"),
        call_evidence=("plugin", "ops:check", over_1h_ts),
    )
    assert "not in effect yet" in r_over
    r_under = await space.submit(
        _commission(id="c-ttl-under"),
        _lesson("Boundary under 1h", "Under 60d by 1h.", confidence="observed", topic="ttl-t"),
        call_evidence=("plugin", "ops:check", under_1h_ts),
    )
    assert "kept" in r_under

    # 11. Multi-topic stray layer with rules in BOTH _general and billing MUST NOT expose topic rules
    #     in the merged layer, preventing cross-topic rule misapplication.
    await space.write_rules("Billing allows port 9000.", stray_scope("billing"))
    multi_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    assert "port 8000" not in multi_layer.rules
    assert "port 9000" not in multi_layer.rules
    cross_out, cross_wr = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {
            "op": "outdated",
            "entry": "billing:billing-port",
            "by": "rules",
            "by_rules": True,
            "why": "misapplied _general",
        },
        multi_layer.marks,
        rules_mark=multi_layer.rules_mark,
    )
    assert cross_wr == {} and ("missing" in cross_out or "no authoritative user rules" in cross_out)

    # 12. Merging a newer permanent multi-witness entry into an older call-audit entry MUST
    #     clear call_audit TTL markers so check_evidence() after 60d does not expire it.
    await space.submit(
        _commission(id="c-pm-call"),
        _lesson("Older Call Note", "Initial call-backed finding.", confidence="observed", topic="perm-merge"),
        call_evidence=("plugin", "ops:check", clock.now),
    )
    clock.now += 2 * 86400
    await space.submit(
        _commission(id="c-pm-w1"),
        _lesson("Newer Perm Note", "Independently corroborated guidance.", confidence="observed", topic="perm-merge"),
    )
    await space.submit(
        _commission(id="c-pm-w2"),
        _lesson("Newer Perm Note", "Independently corroborated guidance.", confidence="observed", topic="perm-merge"),
    )
    pm_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    pm_res, pm_wr = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "perm-merge:newer-perm-note", "into": "perm-merge:older-call-note"},
        pm_layer.marks,
    )
    assert pm_res == "made" and pm_wr["perm-merge:newer-perm-note"] is None
    survivor = await space.read_entry("older-call-note", stray_scope("perm-merge"))
    assert survivor is not None and survivor.status == ENTRY_ACTIVE
    assert survivor.seen >= 3
    assert survivor.evidence_kind == "" and survivor.call_verified_at == "" and survivor.call_evidence == ""

    # Advancing past 60d TTL MUST NOT expire the merged permanent entry or remove it from MEMORY.md.
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 5 * 86400
    await space.check_evidence()
    survivor_after = await space.read_entry("older-call-note", stray_scope("perm-merge"))
    assert survivor_after is not None and survivor_after.status == ENTRY_ACTIVE
    assert "older-call-note.md" in await space.read_index(stray_scope("perm-merge"))

    # Reverse creation-date order: merging a newer call-audit entry into an older permanent entry
    # also preserves permanent status without adding call_audit markers.
    await space.submit(
        _commission(id="c-rp-w1"),
        _lesson("Older Perm Note", "Older permanent note.", confidence="observed", topic="perm-merge-rev"),
    )
    await space.submit(
        _commission(id="c-rp-w2"),
        _lesson("Older Perm Note", "Older permanent note.", confidence="observed", topic="perm-merge-rev"),
    )
    clock.now += 2 * 86400
    await space.submit(
        _commission(id="c-rp-call"),
        _lesson("Newer Call Note", "Newer call-backed note.", confidence="observed", topic="perm-merge-rev"),
        call_evidence=("plugin", "ops:check", clock.now),
    )
    rp_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    rp_res, rp_wr = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "perm-merge-rev:newer-call-note", "into": "perm-merge-rev:older-perm-note"},
        rp_layer.marks,
    )
    assert rp_res == "made" and rp_wr["perm-merge-rev:newer-call-note"] is None
    rp_survivor = await space.read_entry("older-perm-note", stray_scope("perm-merge-rev"))
    assert rp_survivor is not None and rp_survivor.status == ENTRY_ACTIVE
    assert rp_survivor.evidence_kind == "" and rp_survivor.call_verified_at == "" and rp_survivor.call_evidence == ""

    # 13. Pending-to-active merge (_tidy_count_in): counting an independent untainted pending
    #     note into an active call-audit entry reaches SPACE_SEEN_TO_TAKE_EFFECT and MUST clear
    #     call_audit TTL markers; same-commission pending MUST keep call_audit TTL.
    await space.submit(
        _commission(id="c-pa-1"),
        _lesson("Call Active Note", "Original call-backed observation.", confidence="observed", topic="pend-count"),
        call_evidence=("plugin", "ops:check", clock.now),
    )
    await space.submit(
        _commission(id="c-pa-1"),
        _lesson("Same Comm Pending", "Same commission follow-up.", confidence="observed", topic="pend-count"),
    )
    pc_layer1 = await space.read_layer(STRAY_LAYER_SENTINEL)
    pc_res1, _ = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "pend-count:same-comm-pending", "into": "pend-count:call-active-note"},
        pc_layer1.marks,
    )
    assert pc_res1 == "made"
    after_same = await space.read_entry("call-active-note", stray_scope("pend-count"))
    assert after_same is not None and after_same.evidence_kind == EVIDENCE_KIND_CALL_AUDIT

    await space.submit(
        _commission(id="c-pa-2"),
        _lesson("Other Comm Pending", "Independent witness observation.", confidence="observed", topic="pend-count"),
    )
    pc_layer2 = await space.read_layer(STRAY_LAYER_SENTINEL)
    pc_res2, _ = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "pend-count:other-comm-pending", "into": "pend-count:call-active-note"},
        pc_layer2.marks,
    )
    assert pc_res2 == "made"
    after_other = await space.read_entry("call-active-note", stray_scope("pend-count"))
    assert after_other is not None and after_other.status == ENTRY_ACTIVE
    assert after_other.seen >= 2
    assert after_other.evidence_kind == "" and after_other.call_verified_at == "" and after_other.call_evidence == ""

    # Two independent call-audit active entries merged together also promote to permanent.
    await space.submit(
        _commission(id="c-2call-1"),
        _lesson("Call One", "First independent call note.", confidence="observed", topic="two-calls"),
        call_evidence=("plugin", "ops:a", clock.now),
    )
    await space.submit(
        _commission(id="c-2call-2"),
        _lesson("Call Two", "Second independent call note.", confidence="observed", topic="two-calls"),
        call_evidence=("plugin", "ops:b", clock.now),
    )
    tc_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    tc_res, _ = await space.tidy_entries(
        STRAY_LAYER_SENTINEL,
        {"op": "merge", "from": "two-calls:call-two", "into": "two-calls:call-one"},
        tc_layer.marks,
    )
    assert tc_res == "made"
    tc_entry = await space.read_entry("call-one", stray_scope("two-calls"))
    assert tc_entry is not None and tc_entry.seen >= 2
    assert tc_entry.evidence_kind == "" and tc_entry.call_verified_at == ""

    # Advancing past 60d TTL MUST NOT expire either independently corroborated entry.
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 5 * 86400
    await space.check_evidence()
    pa_post_ttl = await space.read_entry("call-active-note", stray_scope("pend-count"))
    assert pa_post_ttl is not None and pa_post_ttl.status == ENTRY_ACTIVE
    assert "call-active-note.md" in await space.read_index(stray_scope("pend-count"))
    tc_post_ttl = await space.read_entry("call-one", stray_scope("two-calls"))
    assert tc_post_ttl is not None and tc_post_ttl.status == ENTRY_ACTIVE
    assert "call-one.md" in await space.read_index(stray_scope("two-calls"))


async def test_coderabbit_round2_space_regressions(
    space: TaskAgentSpace, root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover CR Round 2 fixes across paths, projects, storage usage, refile, TTL, brief, and prefetch."""
    # 1. Named project "_strays" does NOT collide with virtual STRAY_LAYER_SENTINEL.
    await space.open_project("_strays")
    await space.submit(
        _commission(id="c-named-strays", project="_strays"),
        _lesson("Real project note", "Lives inside projects/_strays/memory."),
    )
    await space.submit(
        _commission(id="c-real-stray"),
        _lesson("Actual stray note", "Lives inside strays/misc/memory.", topic="misc"),
    )
    named_layer = await space.read_layer("_strays")
    virtual_layer = await space.read_layer(STRAY_LAYER_SENTINEL)
    assert any(e.id == "real-project-note" for e in named_layer.entries)
    assert not any(e.id == "actual-stray-note" for e in named_layer.entries)
    assert any(e.id == "misc:actual-stray-note" for e in virtual_layer.entries)

    # 2. Non-canonical stray directory (e.g. "strays/Tax 2026") is ignored rather than aliased/double-scanned.
    bad_topic_dir = root / "strays" / "Tax 2026"
    (bad_topic_dir / "memory").mkdir(parents=True, exist_ok=True)
    assert "Tax 2026" not in space._active_stray_topics()

    # 3. Topic matching normalizes punctuation like "Travel / Kyoto" -> "travel-kyoto" while keeping word bounds.
    await space.submit(
        _commission(id="c-kyoto"),
        _lesson("Hotel check-in", "Check in after 15:00.", topic="Travel / Kyoto"),
    )
    assert await space.match_stray_topic(("Plan Travel / Kyoto itinerary",)) == "travel-kyoto"
    await space.submit(_commission(id="c-app"), _lesson("App tip", "Use dark theme.", topic="app"))
    assert await space.match_stray_topic(("I am happy today",)) is None

    # 4. Reading legacy projects/_daily/memory/<id>.md MUST NOT corrupt strays/_general usage stats.
    await space.submit(_commission(id="c-gen-u"), _lesson("Port rule", "Use 8080.", topic="_general"))
    gen_file = root / "strays" / "_general" / "memory" / "port-rule.md"
    await space.record_read(str(gen_file))
    legacy_daily_file = root / "projects" / DEFAULT_PROJECT / "memory" / "port-rule.md"
    legacy_daily_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_daily_file.write_text("---\nname: Port rule\n---\nOld content\n", encoding="utf-8")
    await space.record_read(str(legacy_daily_file))
    usage_after = await space.read_usage(stray_scope("_general"))
    assert usage_after["port-rule"]["reads"] == 1

    # 5. Second-exact call_audit TTL: entry completed at day 0 00:10 expires at day 60 23:00 on check_evidence().
    day0_0010 = (int(clock.now) // 86400) * 86400 + 10 * 60
    clock.now = float(day0_0010)
    await space.submit(
        _commission(id="c-sec-ttl"),
        _lesson("Exact TTL note", "Expires after exact 60d seconds.", confidence="observed", topic="exact-ttl"),
        call_evidence=("plugin", "ops:ping", clock.now),
    )
    # Day 60 23:00 UTC -> same UTC date as (now - 60d), yet > 60*86400 seconds elapsed.
    clock.now = float(day0_0010 + SPACE_CALL_AUDIT_TTL_SECONDS + 22 * 3600)
    res_exact = await space.check_evidence()
    assert res_exact["expired"] >= 1
    expired_exact = await space.read_entry("exact-ttl-note", stray_scope("exact-ttl"))
    assert expired_exact is not None and expired_exact.status == ENTRY_EXPIRED

    # 6. Brief filters out already-expired entries if index removal failed earlier, and overflow prefetch
    #    preserves call_audit tag + hint.
    await space.submit(
        _commission(id="c-stale-brief"),
        _lesson("Stale Call Entry", "Will expire with failed index removal.", confidence="observed", topic="stale-b"),
        call_evidence=("plugin", "ops:ping", clock.now),
    )
    orig_index_remove = space._index_remove

    def _fail_remove(*_a: Any, **_kw: Any) -> Any:
        raise OSError("locked MEMORY.md")

    monkeypatch.setattr(space, "_index_remove", _fail_remove)
    clock.now += SPACE_CALL_AUDIT_TTL_SECONDS + 3600
    await space.check_evidence()
    monkeypatch.setattr(space, "_index_remove", orig_index_remove)
    # MEMORY.md still contains the line, yet brief MUST omit the expired entry.
    assert "stale-call-entry.md" in await space.read_index(stray_scope("stale-b"))
    brief_stale = await space.brief(DEFAULT_PROJECT, topic="stale-b")
    assert "Stale Call Entry" not in brief_stale

    await space.submit(
        _commission(id="c-pf-call"),
        _lesson(
            "Billing webhook retry policy",
            "Retry webhook delivery with exponential backoff.",
            confidence="observed",
            topic="pf-call",
        ),
        call_evidence=("plugin", "billing:send", clock.now),
    )
    pf_text, pf_keys = await space.prefetch_overflow(
        stray_scope("pf-call"),
        "billing webhook retry policy",
        overflowed_by_scope={stray_scope("pf-call"): {"billing-webhook-retry-policy"}},
    )
    from config.prompts.prompts_nekopower_space import SPACE_BRIEF_CALL_AUDIT_HINT

    assert pf_keys and "[call-verified," in pf_text and SPACE_BRIEF_CALL_AUDIT_HINT in pf_text

    # 7. Refiling a pending entry updates review references AND failed review write persists rewritten refs on rev_src.
    await space.open_project("RefileDst")
    await space.submit(
        _commission(id="c-rf-exist", project="RefileDst"),
        _lesson("Colliding Note", "Already in destination."),
    )
    await space.submit(
        _commission(id="c-rf-pend"),
        _lesson("Still Pending Note", "Unverified pending note.", confidence="inferred", topic="rf-src"),
    )
    await space.submit(
        _commission(id="c-rf-pend"),
        _lesson("Colliding Note", "Active note that collides on rename.", topic="rf-src"),
    )
    await space.write_review(
        stray_scope("rf-src"),
        _commission(id="c-rf-pend"),
        "Review referencing both active and pending.",
        entries=(
            f"{stray_scope('rf-src')}/still-pending-note",
            f"{stray_scope('rf-src')}/colliding-note",
        ),
    )
    orig_put_text = space._put_text
    dst_rev_path = root / "projects" / "RefileDst" / "reviews" / "c-rf-pend.md"
    fail_once = [True]

    def _fail_dst_review_once(path: Path, text: str) -> None:
        if path == dst_rev_path and fail_once[0]:
            fail_once[0] = False
            raise OSError("temporary destination review lock")
        orig_put_text(path, text)

    monkeypatch.setattr(space, "_put_text", _fail_dst_review_once)
    await space.refile_entries("c-rf-pend", stray_scope("rf-src"), "RefileDst")
    # Retry after destination becomes writable: renamed active & pending refs MUST be preserved!
    monkeypatch.setattr(space, "_put_text", orig_put_text)
    await space.refile_entries("c-rf-pend", stray_scope("rf-src"), "RefileDst")
    migrated_rev = await space.read_review("c-rf-pend")
    assert migrated_rev is not None and migrated_rev.project == "RefileDst"
    assert any(ref.startswith("RefileDst/still-pending-note") for ref in migrated_rev.entries)
    assert any(ref.startswith("RefileDst/colliding-note-") for ref in migrated_rev.entries)
    assert not any(ref.startswith(f"{stray_scope('rf-src')}/") for ref in migrated_rev.entries)


@pytest.mark.asyncio
async def test_session_topics_lru_refreshes_on_read() -> None:
    """Reading a remembered session topic refreshes its LRU recency so hot sessions are not evicted."""
    from nekopower.host.task_agents.opening import OpeningMixin
    from nekopower.host.task_agents.types import _LAST_REQUESTS_KEPT

    class _DummyOpening(OpeningMixin):
        def __init__(self) -> None:
            self._session_topics: dict[str, str] = {}
            self._space = None
            self._ledger = None

    mgr = _DummyOpening()
    mgr._remember_session_topic("s-hot", "python")
    mgr._remember_session_topic("s-cold", "rust")
    # Reading s-hot moves it behind s-cold in recency order.
    assert mgr._get_session_topic("s-hot") == "python"
    for idx in range(_LAST_REQUESTS_KEPT - 1):
        mgr._remember_session_topic(f"s-fill-{idx}", "misc")
    assert "s-hot" in mgr._session_topics and mgr._get_session_topic("s-hot") == "python"
    assert "s-cold" not in mgr._session_topics


@pytest.mark.asyncio
async def test_family_promotion_moves_review_only_stray_topics_without_lessons(tmp_path: Path):
    """list_stray_topics and family promotion include stray topics that only contain reviews/*.md."""
    from nekopower.host.families import Families
    from nekopower.host.ledger import Ledger
    from nekopower.host.paths import HostPaths

    host_paths = HostPaths(tmp_path)
    ledger = Ledger(host_paths.ledger_db())
    await ledger.open()
    try:
        space = TaskAgentSpace(host_paths.space)
        sess = await ledger.create_session(
            lanlan_name="Lan",
            name="Review Only Worker",
            kind="single",
            project=DEFAULT_PROJECT,
        )
        comm_gen, _ = await ledger.create(
            lanlan_name="Lan",
            title="General review only",
            dispatch_text="general task",
            user_text="general",
            source="dispatch",
            route="task_agent",
            project=DEFAULT_PROJECT,
            session_id=sess.id,
        )
        comm_named, _ = await ledger.create(
            lanlan_name="Lan",
            title="Named review only",
            dispatch_text="named task",
            user_text="named",
            source="dispatch",
            route="task_agent",
            project=DEFAULT_PROJECT,
            session_id=sess.id,
        )
        await space.write_review(DEFAULT_PROJECT, comm_gen, "General review without lessons.")
        await space.write_review(stray_scope("audit-only"), comm_named, "Named topic review without lessons.")

        # Both topics have no MEMORY.md and no memory/*.md, yet must be enumerated by list_stray_topics.
        listed_slugs = [slug for slug, _summary, _mtime in await space.list_stray_topics()]
        assert DEFAULT_STRAY_TOPIC in listed_slugs
        assert "audit-only" in listed_slugs

        families = Families(ledger, space=space, paths=host_paths)
        formed = await families._form_family((sess.id,))
        assert formed is not None
        project, adopted_ids = formed
        assert adopted_ids == [sess.id]

        # Both commission reviews moved into the new project's reviews/ and the emptied named stray dir was pruned.
        project_reviews = await space.list_reviews(project.name)
        assert {r.commission_id for r in project_reviews} == {comm_gen.id, comm_named.id}
        assert await space.list_reviews(DEFAULT_PROJECT) == []
        assert await space.list_reviews(stray_scope("audit-only")) == []
        assert not host_paths.space().stray_dir("audit-only").exists()
    finally:
        await ledger.close()


@pytest.mark.asyncio
async def test_cr7_regressions_noncanonical_read_retired_fallback_sql_filter_and_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression coverage for non-canonical stray reads, retired fallback, SQL prefix filter, and dialogue recovery."""
    from nekopower.host.ledger import Ledger
    from nekopower.host.paths import HostPaths
    from nekopower.host.task_agents.manager import TaskAgentManager

    clock = Clock(1_790_000_000.0)
    host_paths = HostPaths(tmp_path)
    space = TaskAgentSpace(host_paths.space, clock=clock)

    # 1. Non-canonical stray directory paths (e.g. strays/Tax 2026/memory/r.md) are rejected by _resolve_memory_entry_path.
    bad_file = host_paths.space().strays_dir() / "Tax 2026" / "memory" / "receipt.md"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("---\nname: Bad\n---\nignored", encoding="utf-8")
    assert space._resolve_memory_entry_path(str(bad_file)) is None
    good_file = host_paths.space().memory_dir(stray_scope("tax-2026")) / "receipt.md"
    good_file.parent.mkdir(parents=True, exist_ok=True)
    good_file.write_text("---\nname: Good\n---\nok", encoding="utf-8")
    assert space._resolve_memory_entry_path(str(good_file)) == ("stray:tax-2026", "receipt")

    # 2. Even if notes.json tombstone write failed, the retired .md file blocks call-audit revival of the same title.
    await space.submit(
        _commission(id="c-ret-1"),
        _lesson("Legacy port", "Use port 8000.", confidence="observed", topic="ops"),
        call_evidence=("plugin", "ops:check", clock.now),
    )
    orig_change_notes = space._change_notes

    def _boom_notes(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(space, "_change_notes", _boom_notes)
    forget_reply = await space.submit(
        _commission(id="c-ret-forget"),
        _lesson("Legacy port", "", confidence="verified", topic="ops", forget=True),
    )
    assert "expired" in forget_reply
    monkeypatch.setattr(space, "_change_notes", orig_change_notes)
    await space.submit(
        _commission(id="c-ret-2"),
        _lesson("Legacy port", "Use port 9000 instead.", confidence="observed", topic="ops"),
        call_evidence=("plugin", "ops:check", clock.now + 60.0),
    )
    ops_entries = await space.list_entries(stray_scope("ops"))
    new_port = [e for e in ops_entries if e.id != "legacy-port"]
    assert new_port and new_port[0].status == ENTRY_PENDING

    # 3. SQL call-evidence lookup only excludes builtin:keyboard_mouse: prefix, keeping plugins with keyboard_mouse in id.
    ledger = Ledger(host_paths.ledger_db(), clock=clock)
    await ledger.open()
    try:
        comm, _ = await ledger.create(
            lanlan_name="Lan",
            title="Plugin doc search",
            dispatch_text="search keyboard_mouse docs",
            user_text="docs",
            source="dispatch",
            route="task_agent",
            project=DEFAULT_PROJECT,
        )
        def _insert_calls(conn: Any) -> None:
            conn.execute(
                "INSERT INTO host_calls(call_id, trace_id, commission_id, session_id, kind, target, status, started_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?)",
                ("call-1", comm.id, comm.id, "s-sql", "plugin", "plugin:keyboard_mouse_docs:search", clock.now - 5.0, clock.now),
            )
            conn.execute(
                "INSERT INTO host_calls(call_id, trace_id, commission_id, session_id, kind, target, status, started_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?)",
                ("call-2", comm.id, comm.id, "s-sql", "builtin", "builtin:keyboard_mouse:click", clock.now - 1.0, clock.now + 1.0),
            )

        await ledger.run(_insert_calls)
        mgr = object.__new__(TaskAgentManager)
        mgr._ledger = ledger
        ev = await mgr._find_eligible_call_evidence(comm.id)
        assert ev is not None and ev[1] == "plugin:keyboard_mouse_docs:search"

        # 4. Startup recovery refreshes last_active_at for recovered running dialogue sessions.
        dlg = await ledger.create_session(
            lanlan_name="Lan",
            name="Dialogue Crash",
            kind="dialogue",
            project=DEFAULT_PROJECT,
        )
        old_ts = clock.now - 86400 * 30
        await ledger.update_session(dlg.id, status="running", last_active_at=old_ts)
    finally:
        await ledger.close()

    clock.now += 100.0
    recovered_ledger = Ledger(host_paths.ledger_db(), clock=clock)
    await recovered_ledger.open()
    try:
        after_rec = await recovered_ledger.get_session(dlg.id)
        assert after_rec is not None and after_rec.status == "closed"
        assert after_rec.last_active_at >= clock.now
    finally:
        await recovered_ledger.close()






