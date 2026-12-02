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

import config.nekopower_settings as np_settings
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
    assert count_tokens(brief) <= np_settings.TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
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
    assert len(brief) <= np_settings.TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS

    long_sentence = "A" * 100
    cut = extract_outcome_brief(long_sentence)
    assert len(cut) == np_settings.TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS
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
        oversized_plan = "步骤内容" * (np_settings.COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES // 2)
        submitted = await ledger.save_commission_plan_copy(c1.id, oversized_plan, approved_at=None)
        assert submitted.plan_truncated is True
        assert submitted.plan_approved_at is None
        assert submitted.plan_copy is not None
        assert len(submitted.plan_copy.encode("utf-8")) <= np_settings.COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES

        approved = await ledger.save_commission_plan_copy(c1.id, "# Final Plan\n1. Do X\n2. Do Y\n", approved=True)
        assert approved.plan_truncated is False
        assert approved.plan_approved_at is not None
        assert approved.plan_copy == "# Final Plan\n1. Do X\n2. Do Y\n"

        # 2) Full result written atomically with terminal transition; preserves plan_copy.
        huge_result = "R" * (np_settings.COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES + 1024)
        report = reporter.task_result_report(
            c1, channel="task_agent", success=True, summary=huge_result, status="completed"
        )
        assert report is not None
        _kind, payload = report
        assert count_tokens(payload["spoken_brief"]) <= np_settings.TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
        assert len(payload["outcome_brief"]) <= np_settings.TASK_AGENT_OUTCOME_BRIEF_MAX_CHARS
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
        assert len(kept.full_result.encode("utf-8")) == np_settings.COMMISSION_ARCHIVE_FULL_RESULT_MAX_BYTES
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


async def test_reporter_auto_populates_spoken_brief_only_for_task_agent_channel(tmp_path: Path) -> None:
    ledger = await _make_ledger(tmp_path)
    try:
        reporter = Reporter(ledger)
        long_summary = "Weather forecast summary sentence. " * 60
        long_detail = "Detailed hourly forecast entry with humidity and wind. " * 80

        c_plugin = await _file_commission(ledger, title="Weather lookup")
        plugin_report = reporter.task_result_report(
            c_plugin,
            channel="plugin",
            success=True,
            summary=long_summary,
            detail=long_detail,
            status="completed",
        )
        assert plugin_report is not None
        _, plugin_payload = plugin_report
        assert "spoken_brief" not in plugin_payload
        assert count_tokens(plugin_payload["detail"]) > np_settings.TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS

        c_agent = await _file_commission(ledger, title="Refactor module")
        agent_report = reporter.task_result_report(
            c_agent,
            channel="task_agent",
            success=True,
            summary=long_summary,
            detail=long_detail,
            status="completed",
        )
        assert agent_report is not None
        _, agent_payload = agent_report
        assert "spoken_brief" in agent_payload
        assert agent_payload["spoken_brief"]
        assert count_tokens(agent_payload["spoken_brief"]) <= np_settings.TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
    finally:
        await ledger.close()


def test_with_level_up_updates_spoken_brief_only_when_present() -> None:
    reached = {"preset": "scout", "title": "links", "level": 4, "was": 3, "lang": "en"}
    legacy = {"task_id": "c", "summary": "Done.", "detail": "Done.", "text": "Done.", "status": "completed"}
    legacy_out = with_level_up(KIND_TASK_RESULT, legacy, reached)
    assert set(legacy_out) == set(legacy)

    modern = {**legacy, "spoken_brief": "word " * 260}
    modern_out = with_level_up(KIND_TASK_RESULT, modern, reached)
    assert count_tokens(modern_out["spoken_brief"]) <= np_settings.TASK_AGENT_SPOKEN_BRIEF_MAX_TOKENS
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
            "size_bytes": np_settings.COMMISSION_DIFF_FILE_MAX_BYTES + 1000,
            "patch": "+" + ("x" * (np_settings.COMMISSION_DIFF_FILE_MAX_BYTES + 500)),
        },
    ]
    for i in range(np_settings.COMMISSION_DIFF_MAX_FILES + 5):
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
    assert written_bytes <= np_settings.COMMISSION_DIFF_TOTAL_MAX_BYTES
    assert truncated is True
    assert any("wrote diff snapshot" in rec.message and "truncated=True" in rec.message for rec in caplog.records)

    loaded = read_diff_snapshot_sync(session_dir, relpath)
    assert loaded is not None
    assert len(loaded["files"]) == np_settings.COMMISSION_DIFF_MAX_FILES
    assert loaded["truncated"] is True
    # Binary entry keeps filename & size, drops patch.
    bin_meta = next(f for f in loaded["files"] if f["path"] == "assets/logo.png")
    assert bin_meta["binary"] is True and bin_meta["size_bytes"] == 4321
    assert loaded["patches"]["assets/logo.png"]["patch"] == ""
    # Oversized per-file patch is bounded.
    huge_patch = loaded["patches"]["src/huge.py"]
    assert huge_patch["truncated"] is True
    assert len(huge_patch["patch"].encode("utf-8")) <= np_settings.COMMISSION_DIFF_FILE_MAX_BYTES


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
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")
    }
    git_env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )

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
    (repo / "src").mkdir()
    (repo / "src" / "a1.py").write_text("other = 1\n", encoding="utf-8")
    (repo / "src" / "a[1].py").write_text("bracket = 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "initial")

    wt_root = tmp_path / "wt"
    mgr = WorktreeManager()
    wt = await mgr.create(repo, wt_root / "w1")
    try:
        (wt.path / "tracked.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        (wt.path / "new_file.txt").write_text("hello world\n", encoding="utf-8")
        (wt.path / "src" / "a1.py").write_text("other = 1\nother_extra = 2\n", encoding="utf-8")
        (wt.path / "src" / "a[1].py").write_text("bracket = 1\nbracket_extra = 2\n", encoding="utf-8")
        (wt.path / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x01")
        merged = await mgr.merge_back(wt)
        assert merged.status == "landed"

        entries = await mgr.capture_diff_entries(wt, merged)
        by_path = {item["path"]: item for item in entries}
        assert set(by_path) == {"tracked.py", "new_file.txt", "src/a1.py", "src/a[1].py", "blob.bin"}
        assert by_path["tracked.py"]["status"] == "M"
        assert "+y = 2" in by_path["tracked.py"]["patch"]
        assert by_path["new_file.txt"]["status"] == "A"
        assert "+hello world" in by_path["new_file.txt"]["patch"]
        # Literal pathspec must match src/a[1].py alone and never pull src/a1.py into its patch.
        assert "+bracket_extra = 2" in by_path["src/a[1].py"]["patch"]
        assert "other_extra" not in by_path["src/a[1].py"]["patch"]
        assert by_path["blob.bin"]["binary"] is True
        assert by_path["blob.bin"]["patch"] == ""
        assert by_path["blob.bin"]["size_bytes"] == 18

        # Snapshot round-trip via build_bounded_diff_snapshot.
        snap = build_bounded_diff_snapshot("c_git", entries)
        assert snap["truncated"] is False
        assert len(snap["files"]) == 5

        # Per-file cap truncates during capture and propagates truncated=True.
        monkeypatch.setattr(np_settings, "COMMISSION_DIFF_FILE_MAX_BYTES", 40)
        per_file_entries = await mgr.capture_diff_entries(wt, merged)
        first_text = next(item for item in per_file_entries if not item["binary"])
        assert len(first_text["patch"].encode("utf-8")) <= 40
        assert first_text["truncated"] is True
        per_file_snap = build_bounded_diff_snapshot("c_git_per_file", per_file_entries)
        assert per_file_snap["truncated"] is True
        assert per_file_snap["patches"][first_text["path"]]["truncated"] is True

        # When total diff budget is exhausted during capture, subsequent text files keep explicit truncation flags.
        monkeypatch.setattr(np_settings, "COMMISSION_DIFF_FILE_MAX_BYTES", 256 * 1024)
        monkeypatch.setattr(np_settings, "COMMISSION_DIFF_TOTAL_MAX_BYTES", 20)
        budget_entries = await mgr.capture_diff_entries(wt, merged)
        text_entries = [item for item in budget_entries if not item["binary"]]
        assert len(text_entries) == 4
        assert text_entries[0]["patch"] != ""
        assert text_entries[0]["omitted_by_budget"] is False
        assert text_entries[1]["patch"] == ""
        assert text_entries[1]["truncated"] is True
        assert text_entries[1]["omitted_by_budget"] is True

        budget_snap = build_bounded_diff_snapshot("c_git_budget", budget_entries, total_max_bytes=20)
        assert budget_snap["truncated"] is True
        omitted_patch = budget_snap["patches"][text_entries[1]["path"]]
        assert omitted_patch["patch"] == ""
        assert omitted_patch["truncated"] is True
        assert omitted_patch["omitted_by_budget"] is True

        # If _blob_sizes fails, size_bytes is None (never silently 0) and git diff is skipped conservatively.
        orig_blob_sizes = mgr._blob_sizes

        async def _fail_blob_sizes(*_args: object, **_kwargs: object) -> dict[str, int]:
            return {}

        monkeypatch.setattr(mgr, "_blob_sizes", _fail_blob_sizes)
        no_size_entries = await mgr.capture_diff_entries(wt, merged)
        assert all(item["size_bytes"] is None for item in no_size_entries)
        for item in no_size_entries:
            assert item["patch"] == ""
            if item["binary"]:
                assert item["truncated"] is False
                assert item["omitted_by_budget"] is False
            else:
                assert item["truncated"] is True
                assert item["omitted_by_budget"] is True
        monkeypatch.setattr(mgr, "_blob_sizes", orig_blob_sizes)
    finally:
        await mgr.remove(wt)

    # Pre-diff blob size guard skips spawning `git diff` for oversized blobs and marks truncated=True.
    monkeypatch.setattr(np_settings, "COMMISSION_DIFF_FILE_MAX_BYTES", 256 * 1024)
    monkeypatch.setattr(np_settings, "COMMISSION_DIFF_TOTAL_MAX_BYTES", 2 * 1024 * 1024)
    wt_large = await mgr.create(repo, wt_root / "w_large")
    try:
        (wt_large.path / "small.txt").write_bytes(b"ok\n")
        (wt_large.path / "big_added.txt").write_bytes(b"a" * (np_settings.COMMISSION_DIFF_FILE_MAX_BYTES + 1024))
        (wt_large.path / "tracked.py").write_bytes(b"x = 1\n" + (b"# pad\n" * 200_000))
        merged_large = await mgr.merge_back(wt_large)
        assert merged_large.status == "landed"

        diff_paths_called: list[str] = []
        orig_git = mgr._git

        async def _spy_git(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if args and args[0] == "diff":
                diff_paths_called.append(args[-1])
            return await orig_git(cwd, *args, **kwargs)

        monkeypatch.setattr(mgr, "_git", _spy_git)
        large_entries = await mgr.capture_diff_entries(wt_large, merged_large)
        by_large = {item["path"]: item for item in large_entries}
        assert ":(literal,top)small.txt" in diff_paths_called
        assert ":(literal,top)big_added.txt" not in diff_paths_called
        assert ":(literal,top)tracked.py" not in diff_paths_called
        assert "+ok" in by_large["small.txt"]["patch"]
        assert by_large["small.txt"]["truncated"] is False
        assert by_large["big_added.txt"]["patch"] == ""
        assert by_large["big_added.txt"]["truncated"] is True
        assert by_large["big_added.txt"]["omitted_by_budget"] is True
        assert by_large["tracked.py"]["patch"] == ""
        assert by_large["tracked.py"]["truncated"] is True
        assert by_large["tracked.py"]["omitted_by_budget"] is True

        # When _blob_sizes fails (unknown sizes), even oversized blobs must skip spawning `git diff`.
        diff_paths_called.clear()

        async def _fail_blob_sizes_large(*_args: object, **_kwargs: object) -> dict[str, int]:
            return {}

        monkeypatch.setattr(mgr, "_blob_sizes", _fail_blob_sizes_large)
        unknown_size_entries = await mgr.capture_diff_entries(wt_large, merged_large)
        assert diff_paths_called == []
        by_unknown = {item["path"]: item for item in unknown_size_entries}
        assert set(by_unknown) == {"small.txt", "big_added.txt", "tracked.py"}
        for name in ("small.txt", "big_added.txt", "tracked.py"):
            assert by_unknown[name]["size_bytes"] is None
            assert by_unknown[name]["patch"] == ""
            assert by_unknown[name]["truncated"] is True
            assert by_unknown[name]["omitted_by_budget"] is True
    finally:
        await mgr.remove(wt_large)


def test_write_diff_snapshot_guards_metadata_overflow_and_temp_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_dir = tmp_path / "sess_guard"
    session_dir.mkdir()
    long_name = "src/" + ("a" * 190) + ".py"
    entries = [
        {
            "path": long_name,
            "status": "M",
            "additions": 1,
            "deletions": 0,
            "binary": False,
            "size_bytes": 10,
            "patch": "",
        }
    ]
    # 1) Metadata exceeds total_max_bytes=128: file entry is dropped, disk JSON fits cap and records truncated=True.
    saved = write_diff_snapshot_sync(session_dir, "c_meta", entries, total_max_bytes=128)
    assert saved is not None
    relpath, written_bytes, truncated = saved
    assert written_bytes <= 128
    assert truncated is True
    loaded = read_diff_snapshot_sync(session_dir, relpath)
    assert loaded is not None
    assert loaded["truncated"] is True
    assert loaded["files"] == []

    # 2) Tiny cap smaller than even empty wrapper refuses to write and returns None.
    assert write_diff_snapshot_sync(session_dir, "c_tiny", entries, total_max_bytes=16) is None
    assert not (session_dir / "outputs" / "diff-c_tiny.json").exists()

    # 3) Symlink at diff-<id>.json.tmp is refused without touching target.
    orig_is_symlink = Path.is_symlink

    def _fake_is_symlink(self: Path) -> bool:
        if self.name == "diff-c_sym.json.tmp":
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)
    assert write_diff_snapshot_sync(session_dir, "c_sym", entries, total_max_bytes=4096) is None
    assert not (session_dir / "outputs" / "diff-c_sym.json").exists()


async def test_manual_landing_end_preserves_existing_archived_full_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopower.host.service import NekoPowerHost

    host = NekoPowerHost(root=tmp_path / "np_preserve")
    try:
        await host.ledger.open()
        comm, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Refactor router",
            dispatch_text="Refactor router",
            user_text="Refactor router",
            source="dispatch",
            route="task_agent",
        )
        await host.ledger.transition(comm.id, "working")
        original_full = "# Detailed Refactor Report\n\nAll 42 unit tests passed across 4 modules."
        ended_blocked = await host.task_agents._end(
            comm.id,
            "blocked",
            reason="waiting for user to land",
            text=original_full,
            result_summary="Waiting to land",
        )
        assert ended_blocked is True
        await host.ledger.transition(comm.id, "working", reason="user asked to land", only_from=("blocked",))

        # Even if external archive pre-read fails, the SQLite transaction must still preserve original full_result.
        orig_get_archive = host.ledger.get_commission_archive

        async def _boom_archive(_cid: str) -> object:
            raise RuntimeError("transient read failure")

        monkeypatch.setattr(host.ledger, "get_commission_archive", _boom_archive)
        landing_note = "Merged into the project's directory: router.py."
        ended_done = await host.task_agents._end(
            comm.id,
            "done",
            reason="what it changed was landed at the user's word",
            text=landing_note,
            result_summary=landing_note,
            preserve_archive_full_result=True,
        )
        assert ended_done is True

        monkeypatch.setattr(host.ledger, "get_commission_archive", orig_get_archive)
        done_comm = await host.ledger.get(comm.id)
        archive = await host.ledger.get_commission_archive(comm.id)
        assert done_comm is not None
        assert done_comm.result_summary == landing_note
        assert archive is not None
        assert archive.full_result == original_full
    finally:
        await host.shutdown()


def test_spoken_brief_preserves_narrative_after_non_log_stderr_and_skips_only_log_blocks() -> None:
    # Counterexample 1: inline narrative mention of stderr must NOT drop trailing prose.
    narrative = (
        "\u4fee\u597d\u4e86\u89e3\u6790\u5668\u3002\n"
        "stderr: \u6d4b\u8bd5\u671f\u95f4\u65e0\u8f93\u51fa\u3002\n"
        "52 \u4e2a\u6d4b\u8bd5\u5168\u90e8\u901a\u8fc7\uff0c\u6539\u52a8\u5728 parser.py\u3002"
    )
    brief_narrative = build_spoken_brief(narrative)
    assert "\u4fee\u597d\u4e86\u89e3\u6790\u5668" in brief_narrative
    assert "52" in brief_narrative
    assert "parser.py" in brief_narrative

    # Counterexample 2: plain indented prose under stderr: without explicit log/trace signatures is preserved.
    indented_prose = "Summary:\nstderr:\n  No errors were reported.\n  All 52 tests passed."
    brief_indented = build_spoken_brief(indented_prose)
    assert "No errors were reported." in brief_indented
    assert "All 52 tests passed." in brief_indented

    # Confirmed multi-line stderr log dump in the middle drops only the log dump, keeping trailing prose.
    with_log_dump = (
        "Ran the parser suite.\n"
        "stderr:\n"
        "2026-12-01 10:00:01 ERROR transient socket timeout\n"
        "2026-12-01 10:00:02 WARN retrying against local fixture\n"
        "All 52 tests passed after retry."
    )
    brief_log = build_spoken_brief(with_log_dump)
    assert "Ran the parser suite." in brief_log
    assert "transient socket timeout" not in brief_log
    assert "All 52 tests passed after retry." in brief_log

    # Mid-text Traceback drops only the traceback block and preserves later summary prose.
    with_tb = (
        "Initial run failed.\n"
        "Traceback (most recent call last):\n"
        '  File "parser.py", line 42, in parse\n'
        "    return loads(raw)\n"
        "ValueError: invalid json\n\n"
        "Added guard and all checks are green."
    )
    brief_tb = build_spoken_brief(with_tb)
    assert "Initial run failed." in brief_tb
    assert "Traceback" not in brief_tb
    assert "Added guard and all checks are green." in brief_tb


def test_write_diff_snapshot_merges_multiple_landings_for_same_commission(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    session_dir = tmp_path / "sess_multi"
    session_dir.mkdir()

    # First landing writes A and B (v1).
    first = write_diff_snapshot_sync(
        session_dir,
        "c_multi",
        [
            {
                "path": "src/a.py",
                "status": "M",
                "additions": 2,
                "deletions": 0,
                "binary": False,
                "size_bytes": 50,
                "patch": "@@ -1 +1,3 @@\n+a1\n+a2\n",
            },
            {
                "path": "src/b.py",
                "status": "M",
                "additions": 1,
                "deletions": 0,
                "binary": False,
                "size_bytes": 40,
                "patch": "@@ -1 +1,2 @@\n+b_v1\n",
            },
        ],
    )
    assert first is not None

    # Second landing for the same commission updates B (v2) and adds C.
    second = write_diff_snapshot_sync(
        session_dir,
        "c_multi",
        [
            {
                "path": "src/b.py",
                "status": "M",
                "additions": 3,
                "deletions": 1,
                "binary": False,
                "size_bytes": 60,
                "patch": "@@ -1 +1,3 @@\n+b_v2\n",
            },
            {
                "path": "src/c.py",
                "status": "A",
                "additions": 4,
                "deletions": 0,
                "binary": False,
                "size_bytes": 70,
                "patch": "@@ -0,0 +1,4 @@\n+c_new\n",
            },
        ],
    )
    assert second is not None
    loaded = read_diff_snapshot_sync(session_dir, second[0])
    assert loaded is not None
    assert [item["path"] for item in loaded["files"]] == ["src/a.py", "src/b.py", "src/c.py"]
    assert "+a1" in loaded["patches"]["src/a.py"]["patch"]
    assert "+b_v2" in loaded["patches"]["src/b.py"]["patch"]
    assert "+b_v1" not in loaded["patches"]["src/b.py"]["patch"]
    assert "+c_new" in loaded["patches"]["src/c.py"]["patch"]

    # Concurrent merges on the same commission serialize under the per-snapshot lock without losing files.
    barrier = threading.Barrier(8)

    def _worker(idx: int) -> tuple[str, int, bool] | None:
        barrier.wait()
        return write_diff_snapshot_sync(
            session_dir,
            "c_race",
            [
                {
                    "path": f"src/part_{idx}.py",
                    "status": "A",
                    "additions": 1,
                    "deletions": 0,
                    "binary": False,
                    "size_bytes": 20,
                    "patch": f"@@ -0,0 +1 @@\n+val_{idx}\n",
                }
            ],
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(8)))
    assert all(res is not None for res in results)
    race_loaded = read_diff_snapshot_sync(session_dir, results[0][0])
    assert race_loaded is not None
    assert {item["path"] for item in race_loaded["files"]} == {f"src/part_{i}.py" for i in range(8)}


async def test_copy_worktree_capture_diff_entries_marks_non_binary_patches_truncated(tmp_path: Path) -> None:
    from nekopower.host.worktrees import FileChange, MergeResult, Worktree

    repo_root = tmp_path / "copy_proj"
    (repo_root / "src").mkdir(parents=True)
    (repo_root / "assets").mkdir(parents=True)
    (repo_root / "src" / "app.py").write_bytes(b"print('updated')\n")
    (repo_root / "assets" / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")

    wt = Worktree(
        id="wt-copy-1",
        repo_root=repo_root,
        path=tmp_path / "wt_copy",
        subpath="",
        start="",
        kind="copy",
    )
    merged = MergeResult(
        status="landed",
        files=(
            FileChange(path="src/app.py", status="modified", added=4, deleted=1),
            FileChange(path="assets/icon.png", status="added", added=None, deleted=None),
        ),
    )

    mgr = WorktreeManager()
    entries = await mgr.capture_diff_entries(wt, merged)
    by_path = {item["path"]: item for item in entries}
    assert by_path["src/app.py"]["binary"] is False
    assert by_path["src/app.py"]["patch"] == ""
    assert by_path["src/app.py"]["truncated"] is True
    assert by_path["src/app.py"]["size_bytes"] == len("print('updated')\n".encode("utf-8"))
    assert by_path["assets/icon.png"]["binary"] is True
    assert by_path["assets/icon.png"]["patch"] == ""
    assert by_path["assets/icon.png"]["truncated"] is False
    assert by_path["assets/icon.png"]["size_bytes"] == 10

    snap = build_bounded_diff_snapshot("c_copy", entries)
    assert snap["truncated"] is True
    assert snap["patches"]["src/app.py"]["patch"] == ""
    assert snap["patches"]["src/app.py"]["truncated"] is True
    assert snap["patches"]["assets/icon.png"]["truncated"] is False


async def test_capture_diff_entries_handles_deleted_surrogateescape_path_alongside_normal_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import shutil

    from nekopower.host.worktrees import MergeResult, Worktree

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

    repo = tmp_path / "repo_surr"
    repo.mkdir()
    git_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")
    }
    git_env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )

    def _git_bytes(*args: str, stdin_bytes: bytes | None = None) -> bytes:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            env=git_env,
            input=stdin_bytes,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return proc.stdout

    _git_bytes("init")
    bad_blob = _git_bytes("hash-object", "-w", "--stdin", stdin_bytes=b"old bad content\n").decode("ascii").strip()
    old_norm_blob = _git_bytes("hash-object", "-w", "--stdin", stdin_bytes=b"x = 1\n").decode("ascii").strip()
    new_norm_blob = _git_bytes("hash-object", "-w", "--stdin", stdin_bytes=b"x = 1\ny = 2\n").decode("ascii").strip()

    # Build a tree containing a raw non-UTF-8 path alongside a normal UTF-8 file, then delete the non-UTF-8 path.
    base_tree_input = (
        f"100644 blob {bad_blob}\t".encode("ascii")
        + b"bad-\xff.txt\x00"
        + f"100644 blob {old_norm_blob}\tnormal.py\x00".encode("ascii")
    )
    base_tree = _git_bytes("mktree", "-z", stdin_bytes=base_tree_input).decode("ascii").strip()
    base_commit = _git_bytes("commit-tree", base_tree, "-m", "base").decode("ascii").strip()

    merged_tree_input = f"100644 blob {new_norm_blob}\tnormal.py\x00".encode("ascii")
    merged_tree = _git_bytes("mktree", "-z", stdin_bytes=merged_tree_input).decode("ascii").strip()

    mgr = WorktreeManager()
    files = await mgr._changes(repo, base_tree, merged_tree)
    raw_bad_path = b"bad-\xff.txt".decode("utf-8", "surrogateescape")
    assert {item.path for item in files} == {raw_bad_path, "normal.py"}

    wt = Worktree(
        id="wt-surr-1",
        repo_root=repo,
        path=tmp_path / "wt_surr",
        subpath="",
        start=base_commit,
        kind="git",
    )
    merged = MergeResult(
        status="landed",
        current=base_commit,
        merged_tree=merged_tree,
        files=files,
    )

    entries = await mgr.capture_diff_entries(wt, merged)
    by_path = {item["path"]: item for item in entries}
    assert raw_bad_path in by_path
    assert by_path[raw_bad_path]["status"] == "D"
    assert by_path[raw_bad_path]["size_bytes"] == len(b"old bad content\n")
    assert "normal.py" in by_path
    assert by_path["normal.py"]["status"] == "M"
    assert by_path["normal.py"]["size_bytes"] == len(b"x = 1\ny = 2\n")
    assert "+y = 2" in by_path["normal.py"]["patch"]

    # Snapshot serialization must also tolerate surrogateescape paths without raising UnicodeEncodeError.
    session_dir = tmp_path / "sess_surr"
    session_dir.mkdir()
    saved = write_diff_snapshot_sync(session_dir, "c_surr", entries)
    assert saved is not None
    loaded = read_diff_snapshot_sync(session_dir, saved[0])
    assert loaded is not None
    loaded_by_path = {item["path"]: item for item in loaded["files"]}
    assert "normal.py" in loaded_by_path
    assert "+y = 2" in loaded["patches"]["normal.py"]["patch"]
    sanitized_bad = "bad-\ufffd.txt"
    assert sanitized_bad in loaded_by_path
    assert loaded_by_path[sanitized_bad]["status"] == "D"
    assert loaded_by_path[sanitized_bad]["size_bytes"] == len(b"old bad content\n")


async def test_capture_diff_entries_marks_failed_git_diff_truncated_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import os
    import shutil

    from nekopower.host.worktrees import _Run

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

    repo = tmp_path / "repo_diff_fail"
    repo.mkdir()
    git_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")
    }
    git_env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )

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
    (repo / "ok.py").write_bytes(b"ok = 1\n")
    (repo / "broken.py").write_bytes(b"b = 1\n")
    _git("add", ".")
    _git("commit", "-m", "initial")

    mgr = WorktreeManager()
    wt = await mgr.create(repo, tmp_path / "wt" / "w_fail")
    try:
        (wt.path / "ok.py").write_bytes(b"ok = 1\nok = 2\n")
        (wt.path / "broken.py").write_bytes(b"b = 1\nb = 2\n")
        merged = await mgr.merge_back(wt)
        assert merged.status == "landed"

        orig_git = mgr._git

        async def _flaky_git(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if args and args[0] == "diff" and args[-1] == ":(literal,top)broken.py":
                return _Run(returncode=128, stdout=b"", stderr=b"fatal: bad object")
            return await orig_git(cwd, *args, **kwargs)

        monkeypatch.setattr(mgr, "_git", _flaky_git)
        with caplog.at_level(logging.WARNING, logger="nekopower.host.worktrees"):
            entries = await mgr.capture_diff_entries(wt, merged)

        by_path = {item["path"]: item for item in entries}
        assert set(by_path) == {"ok.py", "broken.py"}
        assert "+ok = 2" in by_path["ok.py"]["patch"]
        assert by_path["ok.py"]["truncated"] is False
        assert by_path["broken.py"]["patch"] == ""
        assert by_path["broken.py"]["truncated"] is True
        assert by_path["broken.py"]["omitted_by_budget"] is False
        assert by_path["broken.py"]["size_bytes"] == len(b"b = 1\nb = 2\n")
        assert any("broken.py" in rec.message and "rc=128" in rec.message for rec in caplog.records)

        snap = build_bounded_diff_snapshot("c_diff_fail", entries)
        assert snap["truncated"] is True
        assert snap["patches"]["broken.py"]["patch"] == ""
        assert snap["patches"]["broken.py"]["truncated"] is True
        assert snap["patches"]["ok.py"]["truncated"] is False
        assert "+ok = 2" in snap["patches"]["ok.py"]["patch"]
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
