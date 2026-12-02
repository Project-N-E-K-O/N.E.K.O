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

"""Unit tests for quad-surface commission archives, spoken briefs, and landed diff snapshots."""

from __future__ import annotations

import logging
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from config.nekopower_settings import (
    COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES,
    COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES,
    COMMISSION_DIFF_FILE_MAX_BYTES,
    COMMISSION_DIFF_MAX_FILES,
    COMMISSION_DIFF_TOTAL_MAX_BYTES,
    TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS,
    TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS,
)
from nekopower.host.commission_archive import (
    build_bounded_diff_snapshot,
    build_commission_ref,
    build_spoken_brief,
    extract_doing_step,
    extract_outcome_brief,
    extract_plan_step_count,
    read_diff_snapshot_sync,
    truncate_utf8_bytes,
    validate_diff_relpath,
    write_diff_snapshot_sync,
)
from nekopower.host.ledger import Ledger, _COMMISSION_COLUMNS, _SCHEMA_VERSION
from nekopower.host.reports import KIND_TASK_RESULT, Reporter, with_level_up
from nekopower.host.worktrees import WorktreeManager
from utils.tokenize import count_tokens


async def _make_ledger(tmp_path: Path) -> Ledger:
    ledger = Ledger(tmp_path / "ledger.db")
    await ledger.open()
    return ledger


async def _file_commission(ledger: Ledger, *, title: str = "Fix auth check", lang: str = "en") -> Any:
    comm, _created = await ledger.create(
        lanlan_name="Xiao8",
        title=title,
        dispatch_text=f"Please {title}",
        user_text=f"Please {title}",
        source="dispatch",
        route="task_agent",
        lang=lang,
    )
    return comm


def test_truncate_utf8_bytes_preserves_multibyte_boundary() -> None:
    text = "你好世界" * 20
    # 3 bytes per CJK character; cap at 10 bytes should keep 3 chars (9 bytes).
    out, truncated = truncate_utf8_bytes(text, 10)
    assert truncated is True
    assert len(out.encode("utf-8")) <= 10
    assert out == "你好世"

    exact, cut = truncate_utf8_bytes("hello", 5)
    assert exact == "hello" and cut is False


def test_spoken_brief_strips_code_paths_and_caps_at_250_tokens() -> None:
    raw = (
        "Fixed the login validator and updated tests.\n\n"
        "```python\n"
        "Traceback (most recent call last):\n"
        '  File "/a/b/c/auth.py", line 42, in verify\n'
        "    raise ValueError('bad')\n"
        "```\n"
        "Modified C:\\Users\\dev\\project\\src\\auth_service.py and "
        "https://example.com/very/long/path/to/some/artifact/resource?token=1234567890.\n"
        + ("Detailed explanation sentence with context. " * 120)
    )
    brief = build_spoken_brief(raw)
    assert count_tokens(brief) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
    assert "```" not in brief
    assert "Traceback" not in brief
    assert "C:\\Users\\dev" not in brief
    assert "auth_service.py" in brief
    assert "example.com" in brief
    assert "token=1234567890" not in brief


def test_outcome_brief_extracts_bounded_first_sentence() -> None:
    # Chinese sentence boundary and 48-char cap.
    text = "# 完成报告\n已修改 3 个文件，12 项单测全部通过。后续还会继续观察日志情况。"
    brief = extract_outcome_brief(text)
    assert brief == "已修改 3 个文件，12 项单测全部通过。"
    assert len(brief) <= TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS

    long_sentence = "A" * 100
    cut = extract_outcome_brief(long_sentence)
    assert len(cut) == TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS
    assert cut.endswith("…")


def test_extract_plan_step_count_counts_ordered_or_headings_ignoring_fences() -> None:
    plan_ordered = "# Plan\n1. Inspect router\n2. Add side table\n```\n3. Ignore inside fence\n```\n3. Add tests\n"
    assert extract_plan_step_count(plan_ordered) == 3

    plan_headings = "# Plan\n## Step A\nDetails\n## Step B\nDetails\n"
    assert extract_plan_step_count(plan_headings) == 2

    assert extract_plan_step_count("Just a plain paragraph without steps.") == 0


def test_validate_diff_relpath_rejects_traversal_and_escapes() -> None:
    assert validate_diff_relpath("src/app/main.py") == "src/app/main.py"
    for bad in ("", "../secret.txt", "a/../../b", "/etc/passwd", "C:\\Windows\\win.ini", "a\\b.py", "a\x00b", "a:stream"):
        assert validate_diff_relpath(bad) is None


async def test_ledger_schema_v15_side_table_leaves_commissions_columns_intact(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    # Build a v14 ledger first, then reopen to verify clean v14->v15 migration.
    ledger = Ledger(path)
    await ledger.open()
    await ledger.close()

    conn = sqlite3.connect(path)
    try:
        conn.execute("DROP TABLE commission_archives")
        conn.execute("PRAGMA user_version=14")
        conn.commit()
    finally:
        conn.close()

    upgraded = Ledger(path)
    try:
        await upgraded.open()
        version = await upgraded.run(lambda c: c.execute("PRAGMA user_version").fetchone()[0])
        cols = await upgraded.run(lambda c: [r["name"] for r in c.execute("PRAGMA table_info(commissions)")])
        tables = await upgraded.run(
            lambda c: {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        )
        assert version == _SCHEMA_VERSION == 15
        assert set(cols) == set(_COMMISSION_COLUMNS)
        assert "commission_archives" in tables
    finally:
        await upgraded.close()


async def test_commission_archive_persistence_truncation_and_transactional_transition(tmp_path: Path) -> None:
    ledger = await _make_ledger(tmp_path)
    try:
        reporter = Reporter(ledger)
        c1 = await _file_commission(ledger, title="Refactor billing")
        await ledger.transition(c1.id, "working")

        # 1) Plan submitted (approved_at=None) then approved (approved_at set).
        oversized_plan = "步骤内容" * (COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES // 2)
        submitted = await ledger.save_commission_plan_copy(c1.id, oversized_plan, approved_at=None)
        assert submitted.plan_truncated is True
        assert submitted.plan_approved_at is None
        assert submitted.plan_copy is not None
        assert len(submitted.plan_copy.encode("utf-8")) <= COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES

        approved = await ledger.save_commission_plan_copy(c1.id, "# Final Plan\n1. Do X\n2. Do Y\n", approved=True)
        assert approved.plan_truncated is False
        assert approved.plan_approved_at is not None
        assert approved.plan_copy == "# Final Plan\n1. Do X\n2. Do Y\n"

        # 2) Full result written atomically with terminal transition; preserves plan_copy.
        huge_result = "R" * (COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES + 1024)
        report = reporter.task_result_report(
            c1, channel="task_agent", success=True, summary=huge_result, status="completed"
        )
        assert report is not None
        _kind, payload = report
        assert count_tokens(payload["spoken_brief"]) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
        assert len(payload["outcome_brief"]) <= TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS
        assert payload["commission_ref"]["page"] == "commission"
        assert payload["commission_ref"]["commission"] == c1.id

        moved = await reporter.transition(
            c1.id,
            "done",
            reason="finished",
            report=report,
            archive_full_result=huge_result,
            archive_artifacts=[{"filename": "chart.png", "mime": "image/png", "sha256": "a" * 64, "path": "/tmp/x.png"}],
        )
        assert moved.applied is True
        kept = await ledger.get_commission_archive(c1.id)
        assert kept is not None
        assert kept.full_result_truncated is True
        assert kept.full_result is not None
        assert len(kept.full_result.encode("utf-8")) == COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES
        assert kept.plan_copy == "# Final Plan\n1. Do X\n2. Do Y\n"
        assert kept.plan_approved_at is not None
        assert len(kept.artifacts) == 1

        # 3) Refused transition must NOT write archive_full_result.
        c2 = await _file_commission(ledger, title="Cancelled job")
        await ledger.transition(c2.id, "cancelled")
        refused = await reporter.transition(c2.id, "done", archive_full_result="should not be stored")
        assert refused.applied is False
        assert await ledger.get_commission_archive(c2.id) is None
    finally:
        await ledger.close()


def test_with_level_up_updates_spoken_brief_only_when_present() -> None:
    reached = {"preset": "scout", "title": "links", "level": 4, "was": 3, "lang": "en"}
    legacy = {"task_id": "c", "summary": "Done.", "detail": "Done.", "text": "Done.", "status": "completed"}
    legacy_out = with_level_up(KIND_TASK_RESULT, legacy, reached)
    assert set(legacy_out) == set(legacy)

    modern = {**legacy, "spoken_brief": "word " * 260}
    modern_out = with_level_up(KIND_TASK_RESULT, modern, reached)
    assert count_tokens(modern_out["spoken_brief"]) <= TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
    assert modern_out["spoken_brief"].endswith("just reached level 4.")


def test_bounded_diff_snapshot_caps_files_per_file_and_total_and_logs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    session_dir = tmp_path / "sessions" / "s1"
    session_dir.mkdir(parents=True)

    # Build > 200 files plus one oversized file and one binary file.
    entries: list[dict[str, Any]] = [
        {
            "path": "assets/logo.png",
            "status": "A",
            "additions": 0,
            "deletions": 0,
            "binary": True,
            "size_bytes": 4321,
            "patch": "SHOULD BE DROPPED",
        },
        {
            "path": "src/huge.py",
            "status": "M",
            "additions": 500,
            "deletions": 10,
            "binary": False,
            "size_bytes": COMMISSION_DIFF_FILE_MAX_BYTES + 1000,
            "patch": "+" + ("x" * (COMMISSION_DIFF_FILE_MAX_BYTES + 500)),
        },
    ]
    for i in range(COMMISSION_DIFF_MAX_FILES + 5):
        entries.append(
            {
                "path": f"src/f_{i}.py",
                "status": "A",
                "additions": 1,
                "deletions": 0,
                "binary": False,
                "size_bytes": 16,
                "patch": f"+val = {i}\n",
            }
        )

    with caplog.at_level(logging.INFO, logger="nekopower.host.commission_archive"):
        saved = write_diff_snapshot_sync(session_dir, "c_cap_test", entries)
    assert saved is not None
    relpath, written_bytes, truncated = saved
    assert relpath == "outputs/diff-c_cap_test.json"
    assert written_bytes <= COMMISSION_DIFF_TOTAL_MAX_BYTES
    assert truncated is True
    assert any("wrote diff snapshot" in rec.message and "truncated=True" in rec.message for rec in caplog.records)

    loaded = read_diff_snapshot_sync(session_dir, relpath)
    assert loaded is not None
    assert len(loaded["files"]) == COMMISSION_DIFF_MAX_FILES
    assert loaded["truncated"] is True
    # Binary entry keeps filename & size, drops patch.
    bin_meta = next(f for f in loaded["files"] if f["path"] == "assets/logo.png")
    assert bin_meta["binary"] is True and bin_meta["size_bytes"] == 4321
    assert loaded["patches"]["assets/logo.png"]["patch"] == ""
    # Oversized per-file patch is bounded.
    huge_patch = loaded["patches"]["src/huge.py"]
    assert huge_patch["truncated"] is True
    assert len(huge_patch["patch"].encode("utf-8")) <= COMMISSION_DIFF_FILE_MAX_BYTES


async def test_worktree_capture_diff_entries_includes_tracked_untracked_and_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    empty_cfg = tmp_path / "empty-gitconfig"
    empty_cfg.write_text("[core]\n\tfscache = true\n\tautocrlf = false\n", encoding="utf-8")
    tpl_dir = tmp_path / "git-template"
    tpl_dir.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(tpl_dir))
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "0")

    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(repo),
            env=git_env,
            stdin=subprocess.DEVNULL,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "initial")

    wt_root = tmp_path / "wt"
    mgr = WorktreeManager()
    wt = await mgr.create(repo, wt_root / "w1")
    try:
        (wt.path / "tracked.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        (wt.path / "new_file.txt").write_text("hello world\n", encoding="utf-8")
        (wt.path / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x01")
        merged = await mgr.merge_back(wt)
        assert merged.status == "landed"

        entries = await mgr.capture_diff_entries(wt, merged)
        by_path = {item["path"]: item for item in entries}
        assert set(by_path) == {"tracked.py", "new_file.txt", "blob.bin"}
        assert by_path["tracked.py"]["status"] == "M"
        assert "+y = 2" in by_path["tracked.py"]["patch"]
        assert by_path["new_file.txt"]["status"] == "A"
        assert "+hello world" in by_path["new_file.txt"]["patch"]
        assert by_path["blob.bin"]["binary"] is True
        assert by_path["blob.bin"]["patch"] == ""
        assert by_path["blob.bin"]["size_bytes"] == 18

        # Snapshot round-trip via build_bounded_diff_snapshot.
        snap = build_bounded_diff_snapshot("c_git", entries)
        assert snap["truncated"] is False
        assert len(snap["files"]) == 3
    finally:
        await mgr.remove(wt)


def test_extract_doing_step_strips_duplicate_commission_title_prefix() -> None:
    class _Comm:
        title = "Fix login validation"

    calls = ({"tool_name": "run_command", "args": {"command": "pytest tests/test_auth.py"}},)
    doing = extract_doing_step(_Comm(), calls)
    assert doing
    assert not doing.startswith("Fix login validation")
    assert "pytest" in doing
    assert build_commission_ref("c1", familiar="s1", project="p1", tab="bad")["tab"] == "overview"
