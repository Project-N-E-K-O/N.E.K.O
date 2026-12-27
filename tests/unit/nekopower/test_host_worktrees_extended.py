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

"""Tests for RemoteDefaultBranch, BranchCommit/PullRequest landing, dependency linking, and non-git copies."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import difflib
import errno
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

import config.nekopower_settings as settings
from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from nekopower.host import _copy_trees, worktrees
from nekopower.host._github_pull_requests import ReviewHeadChanged
from nekopower.host.decision import Triage
from nekopower.host.space import ProjectPRDelivery
from nekopower.host.worktrees import (
    DIRECTORY_TOO_LARGE,
    NOT_A_REPOSITORY,
    SUBMODULES,
    BranchCommit,
    GitError,
    PRInfo,
    PRRequest,
    PullRequest,
    RemoteDefaultBranch,
    WorktreeError,
    WorktreeManager,
    WorktreeUnavailable,
    parse_git_version,
)
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, fake_model, make_host, scripted_runtime, wait_until
from tests.unit.nekopower.test_host_task_agents import Parent
from tests.unit.nekopower.test_host_tree_work import wait_status

GIT = shutil.which("git")
USER_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _git_version() -> tuple[int, int, int] | None:
    if GIT is None:
        return None
    out = subprocess.run([GIT, "--version"], capture_output=True, text=True, check=False).stdout
    return parse_git_version(out)


REAL_GIT_TOO_OLD = GIT is None or (_git_version() or (0, 0, 0)) < settings.WORKTREE_GIT_MIN_VERSION


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: Any) -> None:
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "git-template").mkdir(exist_ok=True)
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(tmp_path / "git-template"))
    for name in (*worktrees._REDIRECTING_ENV, *USER_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("config.nekopower_settings.WORKTREE_MIN_FREE_BYTES", 1)


def _git(cwd: Path, *args: str, check: bool = True, input: bytes | str | None = None) -> str:
    env = {**os.environ, **USER_ENV, "GIT_OPTIONAL_LOCKS": "0"}
    raw_in = input.encode("utf-8") if isinstance(input, str) else input
    done = subprocess.run(
        ["git", "-c", "core.longpaths=true", *args],
        cwd=cwd,
        input=raw_in,
        capture_output=True,
        env=env,
        check=False,
    )
    if check and done.returncode != 0:
        raise AssertionError(f"git {args} failed: {done.stderr.decode('utf-8', 'replace')}")
    return done.stdout.decode("utf-8", "surrogateescape")


def _write(path: Path, data: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def _make_repo(path: Path, *, default_branch: str = "main", files: dict[str, str] | None = None) -> Path:
    if REAL_GIT_TOO_OLD:
        pytest.skip("git is missing or older than WORKTREE_GIT_MIN_VERSION")
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", default_branch)
    _git(path, "config", "core.autocrlf", "false")
    base_files = files if files is not None else {
        ".gitignore": "node_modules/\n.venv/\nignored_build/\n",
        "a.txt": "line1\nline2\nline3\nline4\nline5\n",
        "src/app.py": "print('hello')\n",
    }
    for rel, content in base_files.items():
        _write(path / rel, content)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "initial")
    return path


def _make_repo_with_remote(
    tmp_path: Path, *, default_branch: str = "main"
) -> tuple[Path, Path, Path]:
    """Return ``(local_repo, bare_remote, second_clone)`` connected via ``origin``."""
    bare = tmp_path / "origin.git"
    bare.mkdir(parents=True, exist_ok=True)
    if REAL_GIT_TOO_OLD:
        pytest.skip("git is missing or older than WORKTREE_GIT_MIN_VERSION")
    _git(bare, "init", "-q", "--bare", "-b", default_branch)
    local = _make_repo(tmp_path / "local", default_branch=default_branch)
    _git(local, "remote", "add", "-m", default_branch, "origin", str(bare))
    _git(local, "push", "-q", "-u", "origin", default_branch)
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(bare), str(other))
    return local, bare, other


# ---------------------------------------------------------------------------
# 1. Start from remote default branch (RemoteDefaultBranch)
# ---------------------------------------------------------------------------


async def test_remote_default_branch_fetches_latest_without_touching_local_refs(tmp_path: Path) -> None:
    local, _bare, other = _make_repo_with_remote(tmp_path)
    # Advance remote via other clone.
    _write(other / "remote_only.txt", "from remote\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "remote advance")
    _git(other, "push", "-q", "origin", "main")
    remote_tip = _git(other, "rev-parse", "HEAD").strip()

    # Leave local dirty and behind.
    local_head_before = _git(local, "rev-parse", "HEAD").strip()
    local_remote_ref_before = _git(local, "rev-parse", "refs/remotes/origin/main").strip()
    _write(local / "local_dirty.txt", "uncommitted\n")
    _write(local / "a.txt", "dirty local edit\n")

    mgr = WorktreeManager()
    tree = await mgr.create(local, tmp_path / "wt" / "r1", RemoteDefaultBranch())

    assert tree.start == remote_tip
    assert (tree.path / "remote_only.txt").read_text(encoding="utf-8") == "from remote\n"
    assert not (tree.path / "local_dirty.txt").exists()
    assert (tree.path / "a.txt").read_text(encoding="utf-8") == "line1\nline2\nline3\nline4\nline5\n"
    # User's local refs and remote-tracking refs were not modified, and temp fetch ref is cleaned up.
    assert _git(local, "rev-parse", "HEAD").strip() == local_head_before
    assert _git(local, "rev-parse", "refs/remotes/origin/main").strip() == local_remote_ref_before
    assert _git(local, "for-each-ref", "refs/nekopower/fetch/").strip() == ""
    await mgr.remove(tree)


async def test_remote_default_branch_discovers_non_main_default_branch(tmp_path: Path) -> None:
    local, _bare, other = _make_repo_with_remote(tmp_path, default_branch="develop")
    _write(other / "dev.txt", "develop branch\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "dev commit")
    _git(other, "push", "-q", "origin", "develop")

    mgr = WorktreeManager()
    assert await mgr.remote_default_branch(local, fetch=True) == "develop"
    tree = await mgr.create(local, tmp_path / "wt" / "dev1", RemoteDefaultBranch())
    assert (tree.path / "dev.txt").read_text(encoding="utf-8") == "develop branch\n"
    await mgr.remove(tree)


async def test_remote_default_branch_offline_and_explicit_branch_and_errors(tmp_path: Path) -> None:
    local, _bare, other = _make_repo_with_remote(tmp_path)
    _git(other, "checkout", "-q", "-b", "release")
    _write(other / "rel.txt", "v1\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "release commit")
    _git(other, "push", "-q", "origin", "release")

    mgr = WorktreeManager()
    # Offline without fetch uses local origin/main.
    offline_tree = await mgr.create(local, tmp_path / "wt" / "off1", RemoteDefaultBranch(fetch=False))
    assert offline_tree.start == _git(local, "rev-parse", "refs/remotes/origin/main").strip()
    await mgr.remove(offline_tree)

    # Explicit remote branch with fetch.
    rel_tree = await mgr.create(local, tmp_path / "wt" / "rel1", RemoteDefaultBranch(branch="release", fetch=True))
    assert (rel_tree.path / "rel.txt").read_text(encoding="utf-8") == "v1\n"
    await mgr.remove(rel_tree)

    # Missing remote raises WorktreeError.
    with pytest.raises(WorktreeError, match="not configured"):
        await mgr.create(local, tmp_path / "wt" / "bad1", RemoteDefaultBranch(remote="upstream"))

    # Invalid branch name raises WorktreeError.
    with pytest.raises(WorktreeError, match="invalid branch name"):
        await mgr.create(local, tmp_path / "wt" / "bad2", RemoteDefaultBranch(branch="--evil"))

    # Non-git directory refuses RemoteDefaultBranch.
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorktreeUnavailable) as raised:
        await mgr.create(plain, tmp_path / "wt" / "bad3", RemoteDefaultBranch())
    assert raised.value.reason == NOT_A_REPOSITORY


async def test_remote_default_branch_rejects_commit_with_submodules(tmp_path: Path) -> None:
    local, _bare, other = _make_repo_with_remote(tmp_path)
    head = _git(other, "rev-parse", "HEAD").strip()
    _git(other, "update-index", "--add", "--cacheinfo", f"160000,{head},submod")
    _git(other, "commit", "-q", "-m", "add submodule link")
    _git(other, "push", "-q", "origin", "main")

    mgr = WorktreeManager()
    with pytest.raises(WorktreeUnavailable) as raised:
        await mgr.create(local, tmp_path / "wt" / "sub1", RemoteDefaultBranch())
    assert raised.value.reason == SUBMODULES


# ---------------------------------------------------------------------------
# 2. Landing to branch (BranchCommit) and Pull Request (PullRequest)
# ---------------------------------------------------------------------------


async def test_branch_commit_local_and_follow_up_and_three_way_conflict(tmp_path: Path) -> None:
    local, _bare, _other = _make_repo_with_remote(tmp_path)
    _write(local / "local_uncommitted.txt", "keep untouched\n")
    head_before = _git(local, "rev-parse", "HEAD").strip()

    mgr = WorktreeManager()
    tree = await mgr.create(local, tmp_path / "wt" / "br1", RemoteDefaultBranch(fetch=False))
    # Nothing changed yet -> unchanged.
    noop = await mgr.merge_back(tree, BranchCommit(branch="feat/demo", message="noop"))
    assert noop.status == "unchanged"

    # Round 1: edit and add file.
    _write(tree.path / "a.txt", "LINE1\nline2\nline3\nline4\nline5\n")
    _write(tree.path / "added.txt", "hello\nworld\n")
    r1 = await mgr.merge_back(tree, BranchCommit(branch="feat/demo", message="round 1"))
    assert r1.status == "landed", r1.detail
    assert r1.branch == "feat/demo" and r1.commit
    assert sorted((f.path, f.status) for f in r1.files) == [("a.txt", "modified"), ("added.txt", "added")]
    assert _git(local, "rev-parse", "refs/heads/feat/demo").strip() == r1.commit
    # User's working tree and HEAD are completely untouched.
    assert _git(local, "rev-parse", "HEAD").strip() == head_before
    assert not (local / "added.txt").exists()
    assert (local / "local_uncommitted.txt").read_text(encoding="utf-8") == "keep untouched\n"

    # Round 2: follow-up commit fast-forwards on feat/demo.
    _write(tree.path / "added.txt", "hello\nworld\nround2\n")
    r2 = await mgr.merge_back(tree, BranchCommit(branch="feat/demo", message="round 2"))
    assert r2.status == "landed", r2.detail
    assert _git(local, "rev-parse", f"{r2.commit}^").strip() == r1.commit

    # Simulate someone advancing feat/demo with a conflicting edit on line 1 of a.txt.
    conflict_wt = tmp_path / "other_branch_wt"
    _git(local, "worktree", "add", "-q", str(conflict_wt), "feat/demo")
    _write(conflict_wt / "a.txt", "EXTERNAL\nline2\nline3\nline4\nline5\n")
    _git(conflict_wt, "add", "a.txt")
    _git(conflict_wt, "commit", "-q", "-m", "external edit")
    _git(local, "worktree", "remove", "--force", str(conflict_wt))

    _write(tree.path / "a.txt", "WORKTREE\nline2\nline3\nline4\nline5\n")
    r3 = await mgr.merge_back(tree, BranchCommit(branch="feat/demo", message="round 3"))
    assert r3.status == "conflict" and r3.conflicts == ("a.txt",)

    tree = await mgr.prepare_conflicts(tree, r3)
    assert "<<<<<<<" in (tree.path / "a.txt").read_text(encoding="utf-8")
    _write(tree.path / "a.txt", "BOTH\nline2\nline3\nline4\nline5\n")
    r4 = await mgr.merge_back(tree, BranchCommit(branch="feat/demo", message="round 4 resolved"))
    assert r4.status == "landed", r4.detail
    assert _git(local, "show", "feat/demo:a.txt") == "BOTH\nline2\nline3\nline4\nline5\n"
    await mgr.remove(tree)


async def test_branch_commit_pushes_protects_defaults_and_rolls_back_on_reject(tmp_path: Path) -> None:
    local, bare, other = _make_repo_with_remote(tmp_path)
    mgr = WorktreeManager()
    tree = await mgr.create(local, tmp_path / "wt" / "push1", RemoteDefaultBranch(fetch=False))
    _write(tree.path / "src/app.py", "print('updated')\n")

    # Refuses protected & checked-out branches.
    for forbidden in ("main", "master", "MAIN"):
        denied = await mgr.merge_back(tree, BranchCommit(branch=forbidden, remote="origin"))
        assert denied.status == "failed" and "protected" in denied.detail

    # Refuses pre-existing branch owned by user.
    _git(local, "branch", "existing-user-branch")
    denied_existing = await mgr.merge_back(tree, BranchCommit(branch="existing-user-branch"))
    assert denied_existing.status == "failed" and "already exists" in denied_existing.detail

    # Refuses pushing to an existing remote branch that does not belong to this worktree.
    _git(other, "checkout", "-q", "-b", "feat/diverged")
    _write(other / "div.txt", "remote commit\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "remote diverged")
    _git(other, "push", "-q", "origin", "feat/diverged")
    rejected = await mgr.merge_back(tree, BranchCommit(branch="feat/diverged", remote="origin"))
    assert rejected.status == "failed" and "does not belong to this worktree" in rejected.detail
    assert _git(local, "show-ref", "--verify", "refs/heads/feat/diverged", check=False).strip() == ""

    # Clean push succeeds to origin.
    pushed = await mgr.merge_back(tree, BranchCommit(branch="feat/clean", message="clean push", remote="origin"))
    assert pushed.status == "landed", pushed.detail
    assert pushed.remote == "origin" and pushed.branch == "feat/clean"
    assert _git(bare, "rev-parse", "refs/heads/feat/clean").strip() == pushed.commit

    # Owned branch diverged externally on origin -> refuses non-fast-forward push and rolls back local ref.
    _git(other, "fetch", "-q", "origin", "feat/clean")
    _git(other, "checkout", "-q", "-B", "feat/clean", "FETCH_HEAD")
    _write(other / "remote_side.txt", "external push\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "remote advance")
    _git(other, "push", "-q", "origin", "feat/clean")
    _write(tree.path / "src/app.py", "print('local follow-up')\n")
    nff = await mgr.merge_back(tree, BranchCommit(branch="feat/clean", message="diverged follow-up", remote="origin"))
    assert nff.status == "failed" and "pushing branch" in nff.detail
    assert _git(local, "rev-parse", "refs/heads/feat/clean").strip() == pushed.commit
    await mgr.remove(tree)


async def test_pull_request_landing_opens_draft_retries_and_reuses_pr(tmp_path: Path) -> None:
    local, bare, _other = _make_repo_with_remote(tmp_path)
    mgr = WorktreeManager()
    tree = await mgr.create(local, tmp_path / "wt" / "pr1", RemoteDefaultBranch(fetch=False))
    _write(tree.path / "feature.py", "def run():\n    return 42\n")

    seen: list[PRRequest] = []
    fail_once = {"flag": True}

    async def fake_create_pr(req: PRRequest) -> PRInfo:
        seen.append(req)
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise RuntimeError("temporary github outage")
        return PRInfo(url="https://github.com/acme/demo/pull/77", number=77)

    # First attempt pushes branch but PR API fails -> returns failed while preserving pushed branch.
    pr_landing = PullRequest(
        title="Add feature",
        body="Detailed description",
        branch="feat/pr-demo",
        create_pr=fake_create_pr,
    )
    first = await mgr.merge_back(tree, pr_landing)
    assert first.status == "failed" and "temporary github outage" in first.detail
    assert first.branch == "feat/pr-demo" and first.commit
    assert _git(bare, "rev-parse", "refs/heads/feat/pr-demo").strip() == first.commit

    # Second attempt retries PR creation cleanly even though no new file edits happened.
    second = await mgr.merge_back(tree, pr_landing)
    assert second.status == "landed", second.detail
    assert second.pr_url == "https://github.com/acme/demo/pull/77" and second.pr_number == 77
    assert len(seen) == 2
    assert seen[-1].draft is True and seen[-1].base_branch == "main" and seen[-1].branch == "feat/pr-demo"

    # Follow-up edit pushes a second commit to the same branch and reuses existing PR without creating a duplicate.
    _write(tree.path / "feature.py", "def run():\n    return 99\n")
    third = await mgr.merge_back(tree, pr_landing)
    assert third.status == "landed", third.detail
    assert third.pr_url == "https://github.com/acme/demo/pull/77" and third.pr_number == 77
    assert len(seen) == 2  # create_pr not called again
    assert _git(bare, "show", "feat/pr-demo:feature.py") == "def run():\n    return 99\n"
    await mgr.remove(tree)


async def test_pull_request_landing_with_gh_cli_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local, bare, _other = _make_repo_with_remote(tmp_path)
    recorded = tmp_path / "gh_call.json"
    shim_py = tmp_path / "fake_gh.py"
    shim_py.write_text(
        "import json, sys\n"
        f"open({str(recorded)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read()}}))\n"
        "print('https://github.com/acme/demo/pull/456')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        gh_bin = tmp_path / "fake_gh.cmd"
        gh_bin.write_text(f'@echo off\r\n"{sys.executable}" "{shim_py}" %*\r\n', encoding="utf-8")
    else:
        gh_bin = tmp_path / "fake_gh.sh"
        gh_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{shim_py}" "$@"\n', encoding="utf-8")
        os.chmod(gh_bin, 0o755)

    mgr = WorktreeManager()
    tree = await mgr.create(local, tmp_path / "wt" / "gh1", RemoteDefaultBranch(fetch=False))
    _write(tree.path / "hello.txt", "hi\n")

    # Default gh path must refuse BEFORE pushing when no explicit GitHub repo selector can be derived.
    no_selector = await mgr.merge_back(
        tree,
        PullRequest(title="My PR", body="Line 1\nLine 2\n", branch="feat/gh", draft=True, gh=str(gh_bin)),
    )
    assert no_selector.status == "failed" and "repository selector" in no_selector.detail
    assert _git(bare, "show-ref", "--verify", "refs/heads/feat/gh", check=False).strip() == ""
    assert not recorded.exists()

    # With a confirmed selector, default gh passes --repo explicitly and opens the PR.
    async def _fake_selector(_self: Any, _root: Path, _remote: str) -> str:
        return "acme/demo"

    monkeypatch.setattr(WorktreeManager, "_gh_repo_selector", _fake_selector)
    res = await mgr.merge_back(
        tree,
        PullRequest(title="My PR", body="Line 1\nLine 2\n", branch="feat/gh", draft=True, gh=str(gh_bin)),
    )
    assert res.status == "landed", res.detail
    assert res.pr_url == "https://github.com/acme/demo/pull/456" and res.pr_number == 456
    assert _git(bare, "rev-parse", "refs/heads/feat/gh").strip() == res.commit
    call_data = json.loads(recorded.read_text(encoding="utf-8"))
    repo_idx = call_data["argv"].index("--repo")
    assert call_data["argv"][repo_idx + 1] == "acme/demo"
    assert "--draft" in call_data["argv"] and "--head" in call_data["argv"] and "feat/gh" in call_data["argv"]
    assert call_data["stdin"] == "Line 1\nLine 2\n"
    await mgr.remove(tree)


# ---------------------------------------------------------------------------
# 3. Dependency linking in git worktrees & target deletion safety
# ---------------------------------------------------------------------------


async def test_git_worktree_links_ignored_dependencies_safely(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    # Tracked vendor dir must NOT be overwritten/linked.
    _write(repo / "vendor/tracked.py", "tracked = True\n")
    _write(repo / "frontend/app/index.js", "export const x = 1;\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add tracked vendor and frontend")

    # Ignored dependency directories + ignored build dir (must not link build dir).
    _write(repo / "node_modules/pkg/index.js", "module.exports = 1;\n")
    _write(repo / ".venv/pyvenv.cfg", "home = /python\n")
    _write(repo / "frontend/app/node_modules/ui/btn.js", "export const btn = 1;\n")
    _write(repo / "ignored_build/out.js", "compiled\n")

    mgr = WorktreeManager()
    tree = await mgr.create(repo, tmp_path / "wt" / "dep1")
    assert tree.linked_dependencies == (".venv", "frontend/app/node_modules", "node_modules")
    assert _copy_trees.is_dir_link(tree.path / "node_modules")
    assert _copy_trees.is_dir_link(tree.path / ".venv")
    assert _copy_trees.is_dir_link(tree.path / "frontend/app/node_modules")
    assert not (tree.path / "ignored_build").exists()
    # Tracked vendor stayed a real directory.
    assert not _copy_trees.is_dir_link(tree.path / "vendor")
    assert (tree.path / "node_modules/pkg/index.js").read_text(encoding="utf-8") == "module.exports = 1;\n"
    assert (tree.path / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "home = /python\n"

    # Linked deps do NOT count as uncommitted changes, even after reopen.
    assert not await mgr.has_changes(tree)
    reopened = await mgr.open(repo, tree.path)
    assert reopened.linked_dependencies == tree.linked_dependencies
    assert not await mgr.has_changes(reopened)

    # Normal file edit merges cleanly without touching or skipping linked deps.
    _write(tree.path / "a.txt", "line1-edited\nline2\nline3\nline4\nline5\n")
    landed = await mgr.merge_back(tree)
    assert landed.status == "landed", landed.detail
    assert [f.path for f in landed.files] == ["a.txt"]
    assert landed.skipped == ()

    # Removing the worktree MUST NOT delete a single file in the real dependency directories!
    await mgr.remove(tree)
    assert not tree.path.exists()
    assert (repo / "node_modules/pkg/index.js").read_text(encoding="utf-8") == "module.exports = 1;\n"
    assert (repo / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "home = /python\n"
    assert (repo / "frontend/app/node_modules/ui/btn.js").read_text(encoding="utf-8") == "export const btn = 1;\n"


async def test_git_prepare_conflicts_preserves_dependency_links_and_targets(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    _write(repo / "node_modules/pkg/keep.txt", "keep\n")
    _write(repo / ".venv/pyvenv.cfg", "keep-venv\n")

    mgr = WorktreeManager()
    tree = await mgr.create(repo, tmp_path / "wt" / "depconf")
    assert tree.linked_dependencies == (".venv", "node_modules")

    _write(repo / "a.txt", "PROJECT\nline2\nline3\nline4\nline5\n")
    _write(tree.path / "a.txt", "WORKTREE\nline2\nline3\nline4\nline5\n")
    clashed = await mgr.merge_back(tree)
    assert clashed.status == "conflict"

    tree = await mgr.prepare_conflicts(tree, clashed)
    assert _copy_trees.is_dir_link(tree.path / "node_modules")
    assert _copy_trees.is_dir_link(tree.path / ".venv")
    assert (repo / "node_modules/pkg/keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert (repo / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "keep-venv\n"

    _write(tree.path / "a.txt", "RESOLVED\nline2\nline3\nline4\nline5\n")
    landed = await mgr.merge_back(tree)
    assert landed.status == "landed", landed.detail
    await mgr.remove(tree)
    assert (repo / "node_modules/pkg/keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert (repo / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "keep-venv\n"


# ---------------------------------------------------------------------------
# 4. Non-git directory parallel working copies
# ---------------------------------------------------------------------------


async def test_non_git_parallel_copies_three_way_merge_without_git(tmp_path: Path) -> None:
    plain = tmp_path / "notes"
    _write(plain / "doc.txt", "top\nmid1\nmid2\nmid3\nbottom\n")
    _write(plain / "keep.txt", "unchanged\n")
    _write(plain / "node_modules/tool/bin.js", "ok\n")
    _write(plain / ".venv/pyvenv.cfg", "venv-ok\n")

    # Works even when git executable does not exist at all!
    mgr = WorktreeManager(git=str(tmp_path / "missing-git"))
    probed = await mgr.probe(plain)
    assert probed.usable and probed.kind == "copy" and probed.repo_root is None

    # git-only probe still reports NOT_A_REPOSITORY / GIT_MISSING.
    assert not (await mgr.probe(plain, allow_non_git=False)).usable

    w1 = await mgr.create(plain, tmp_path / "wt" / "c1")
    w2 = await mgr.create(plain, tmp_path / "wt" / "c2")
    assert w1.kind == "copy" and w2.kind == "copy"
    assert w1.linked_dependencies == (".venv", "node_modules")
    assert _copy_trees.is_dir_link(w1.path / "node_modules")
    assert not await mgr.has_changes(w1)

    # Concurrent edits across w1, w2, and project dir itself!
    _write(w1.path / "doc.txt", "TOP-W1\nmid1\nmid2\nmid3\nbottom\n")
    _write(w1.path / "from_w1.txt", "w1\n")
    _write(w2.path / "doc.txt", "top\nmid1\nmid2\nmid3\nBOTTOM-W2\n")
    _write(w2.path / "from_w2.txt", "w2\n")
    _write(plain / "user_new.txt", "user\n")

    assert await mgr.has_changes(w1)
    r1 = await mgr.merge_back(w1)
    assert r1.status == "landed", r1.detail
    assert not await mgr.has_changes(w1)

    r2 = await mgr.merge_back(w2)
    assert r2.status == "landed", r2.detail
    assert (plain / "doc.txt").read_text(encoding="utf-8") == "TOP-W1\nmid1\nmid2\nmid3\nBOTTOM-W2\n"
    assert (plain / "from_w1.txt").read_text(encoding="utf-8") == "w1\n"
    assert (plain / "from_w2.txt").read_text(encoding="utf-8") == "w2\n"
    assert (plain / "user_new.txt").read_text(encoding="utf-8") == "user\n"
    # Zero pollution inside user's non-git directory.
    assert not (plain / ".git").exists()
    assert not (plain / ".nekopower-copies").exists()

    # Reopen, remove, and ensure real dependency dirs survive completely intact.
    reopened = await mgr.open(plain, w1.path)
    assert reopened.kind == "copy" and reopened.token == w1.token
    await mgr.remove(w1)
    await mgr.remove(w2)
    assert not w1.path.exists() and not w2.path.exists()
    assert (plain / "node_modules/tool/bin.js").read_text(encoding="utf-8") == "ok\n"
    assert (plain / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "venv-ok\n"


async def test_non_git_conflict_prepare_resolve_and_reconcile_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    _write(plain / "a.txt", "one\ntwo\nthree\n")
    _write(plain / "sub/del.txt", "bye\n")

    mgr = WorktreeManager()
    w1 = await mgr.create(plain, tmp_path / "wt" / "nc1")
    w_orphan_clean = await mgr.create(plain, tmp_path / "wt" / "orphan_clean")
    w_orphan_dirty = await mgr.create(plain, tmp_path / "wt" / "orphan_dirty")
    _write(w_orphan_dirty.path / "extra.txt", "keep me\n")

    # Conflicting edits on line 1.
    _write(plain / "a.txt", "PROJECT\ntwo\nthree\n")
    _write(w1.path / "a.txt", "COPY\ntwo\nthree\n")
    (w1.path / "sub/del.txt").unlink()
    res = await mgr.merge_back(w1)
    assert res.status == "conflict" and res.conflicts == ("a.txt",)
    # Project untouched on conflict.
    assert (plain / "a.txt").read_text(encoding="utf-8") == "PROJECT\ntwo\nthree\n"
    assert (plain / "sub/del.txt").exists()

    w1 = await mgr.prepare_conflicts(w1, res)
    marked = (w1.path / "a.txt").read_text(encoding="utf-8")
    assert "<<<<<<<" in marked and "PROJECT" in marked and "COPY" in marked
    _write(w1.path / "a.txt", "MERGED\ntwo\nthree\n")
    landed = await mgr.merge_back(w1)
    assert landed.status == "landed", landed.detail
    assert (plain / "a.txt").read_text(encoding="utf-8") == "MERGED\ntwo\nthree\n"
    assert not (plain / "sub/del.txt").exists()

    # Reconcile removes clean orphan and keeps dirty orphan.
    report = await mgr.reconcile(plain, tmp_path / "wt", [w1.id])
    assert w_orphan_clean.id in report.removed
    assert not w_orphan_clean.path.exists()
    assert w_orphan_dirty.path in report.kept and w_orphan_dirty.path.exists()

    # Token guard: stale handle cannot remove a newer copy at the same path.
    old_handle = w1
    await mgr.remove(old_handle)
    fresh = await mgr.create(plain, tmp_path / "wt" / "nc1")
    with pytest.raises(WorktreeError, match="made after this handle"):
        await mgr.remove(old_handle)
    assert fresh.path.exists()
    await mgr.remove(fresh)
    await mgr.remove(w_orphan_dirty)

    # Branch landing is cleanly refused on non-git copy.
    c3 = await mgr.create(plain, tmp_path / "wt" / "nc3")
    _write(c3.path / "a.txt", "x\n")
    denied = await mgr.merge_back(c3, BranchCommit(branch="feat/nope"))
    assert denied.status == "failed" and "git repository" in denied.detail
    await mgr.remove(c3)

    # Size limit check.
    monkeypatch.setattr(settings, "WORKTREE_COPY_MAX_FILES", 0)
    too_big = await mgr.probe(plain)
    assert not too_big.usable and too_big.reason == DIRECTORY_TOO_LARGE


# ---------------------------------------------------------------------------
# 5. End-to-end host (TreeWork) & console API integration
# ---------------------------------------------------------------------------


async def test_host_non_git_project_runs_team_in_parallel_with_linked_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "TASK_AGENT_FORK_CONTINUE_ENABLED", False)
    monkeypatch.setattr(settings, "TASK_AGENT_REVIEW_ENABLED", False)
    project_dir = tmp_path / "PlainProject"
    _write(project_dir / "index.txt", "hello\n")
    _write(project_dir / "node_modules/checker/version.txt", "1.0\n")
    _write(project_dir / ".venv/pyvenv.cfg", "venv\n")

    gate_a = asyncio.Event()
    gate_b = asyncio.Event()
    entered: list[str] = []

    def _report(text: str) -> list[Any]:
        return [call("report", {"status": "ready", "summary": text}), finish("tool_calls")]

    def _write_call(path: str, content: str) -> list[Any]:
        return [call("write", {"file_path": path, "content": content}), finish("tool_calls")]

    # (It ends its turn until both parts were handed back to it, and reports then.)
    leader_llm = Parent([
        [
            call(
                "start_team",
                {
                    "parts": [
                        {"name": "alpha", "preset": "worker", "description": "write alpha", "brief": "create alpha.txt"},
                        {"name": "beta", "preset": "worker", "description": "write beta", "brief": "create beta.txt"},
                    ]
                },
            ),
            finish("tool_calls"),
        ],
        _report("both parts finished"),
    ], back=2)

    async def wait_both_a() -> None:
        entered.append("alpha")
        if len(entered) == 2:
            gate_a.set()
            gate_b.set()
        await asyncio.wait_for(gate_a.wait(), timeout=10.0)

    async def wait_both_b() -> None:
        entered.append("beta")
        if len(entered) == 2:
            gate_a.set()
            gate_b.set()
        await asyncio.wait_for(gate_b.wait(), timeout=10.0)

    worker_a = ScriptedLLM([[wait_both_a, *_write_call("alpha.txt", "from alpha\n")], _report("alpha done")])
    worker_b = ScriptedLLM([[wait_both_b, *_write_call("beta.txt", "from beta\n")], _report("beta done")])

    # Route by commission title/dispatch text via a small dispatcher.
    by_prompt: dict[str, ScriptedLLM] = {}

    def router(spec: Any) -> ScriptedLLM:
        # First session is leader; subsequent children get worker_a then worker_b.
        if not by_prompt:
            by_prompt["leader"] = leader_llm
            return leader_llm
        if "a" not in by_prompt:
            by_prompt["a"] = worker_a
            return worker_a
        by_prompt["b"] = worker_b
        return worker_b

    host = make_host(
        tmp_path / "data",
        None,
        runtime_factory=scripted_runtime(router),
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
    )
    try:
        await host.space.touch_project("PlainProject", workdir=str(project_dir))
        await host.space.set_project_pr_delivery("PlainProject", ProjectPRDelivery("origin", None))
        await host.derive_leader("PlainProject", "Lan")
        await host.permission_store.set_mode("open_session", "allow")
        receipt = await host.dispatch(
            "PlainProject: split alpha and beta in parallel",
            user_text="split alpha and beta in parallel",
            lanlan_name="Lan",
        )
        done = await wait_status(host, receipt.commission_id, "done", timeout=30)
        assert done.status == "done"
        # Both workers entered concurrently in isolated copies (not serialized!).
        assert set(entered) == {"alpha", "beta"}
        assert (project_dir / "alpha.txt").read_text(encoding="utf-8") == "from alpha\n"
        assert (project_dir / "beta.txt").read_text(encoding="utf-8") == "from beta\n"
        # Real dependency dirs survived cleanup untouched.
        assert (project_dir / "node_modules/checker/version.txt").read_text(encoding="utf-8") == "1.0\n"
        assert (project_dir / ".venv/pyvenv.cfg").read_text(encoding="utf-8") == "venv\n"
        # Opening prompt told workers about isolated working copy and linked deps (not git worktree).
        first_worker_messages = str(worker_a.requests[0])
        assert "isolated working copy" in first_worker_messages
        assert "node_modules" in first_worker_messages
        assert ".venv" in first_worker_messages
    finally:
        await host.shutdown()


@pytest.mark.parametrize(
    ("prior_seat", "prior_preset", "has_alternate"),
    [
        ("tree", "worker", True),
        ("", "worker", True),
        ("tree", "missing-pr-fixture", True),
        ("tree", "missing-pr-fixture", False),
    ],
)
async def test_one_off_pr_followup_keeps_context(
    tmp_path: Path, prior_seat: str, prior_preset: str, has_alternate: bool,
) -> None:
    host = make_host(tmp_path / "data", None)
    try:
        await host.space.touch_project("Demo", workdir=str(tmp_path))
        prior = await host.ledger.create_session(
            kind="line", lanlan_name="Lan", name="Original", project="Demo",
            workdir=str(tmp_path), preset=prior_preset, seat=prior_seat,
        )
        earlier, _ = await host.ledger.create(
            lanlan_name="Lan", title="Investigate login", dispatch_text="Investigate login",
            source="dispatch", project="Demo", session_id=prior.id,
        )
        await host.ledger.transition(earlier.id, "working")
        await host.ledger.transition(earlier.id, "done", result_summary="The redirect drops a token.")
        alternate = None
        if has_alternate:
            alternate = await host.ledger.create_session(
                kind="line", lanlan_name="Lan", name="Newer", project="Demo",
                workdir=str(tmp_path), preset="worker", seat="tree",
            )
            assert (await host.ledger.members("Lan", "Demo"))[0].id == alternate.id

        task, _ = await host.ledger.create(
            lanlan_name="Lan", title="Fix login", dispatch_text="Fix the previous problem",
            source="dispatch", project="Demo", continues=earlier.id, pr_delivery_requested=1,
        )
        placed = await host.task_agents._give_session(task)
        opening = await host.task_agents._opening(placed, cleared=False)
        if prior_seat == "tree" and prior_preset == "worker":
            assert placed.session_id == prior.id
            assert "worked on above in this conversation" in opening
        else:
            assert placed.session_id == (alternate.id if alternate else task.id)
            assert f"worked on in session {prior.id}" in opening
            assert "The redirect drops a token." in opening
            assert "worked on above" not in opening
    finally:
        await host.shutdown()


@pytest.mark.parametrize(("prior_tainted", "reuse_member"), [(True, True), (True, False), (False, True)])
async def test_one_off_pr_followup_inherits_context_taint_before_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior_tainted: bool, reuse_member: bool,
) -> None:
    observed: list[tuple[int, bool]] = []

    async def observe_context_trust() -> None:
        followup = await host.ledger.get(task.id)
        assert followup is not None
        recipient = await host.ledger.get_session(followup.session_id)
        assert recipient is not None
        observed.append((recipient.space_tainted, host.task_agents.is_commission_tainted(followup)))

    worker = ScriptedLLM([
        [observe_context_trust, call("report", {"status": "ready", "summary": "done"}), finish("tool_calls")],
    ])
    host = make_host(
        tmp_path / "data", None,
        runtime_factory=scripted_runtime(lambda _spec: worker),
        task_agent_model=fake_model,
    )

    async def no_worktree(*_args: Any) -> None:
        return None

    monkeypatch.setattr(host.task_agents, "_tree_to_work_in", no_worktree)
    try:
        await host.space.touch_project("Demo", workdir=str(tmp_path))
        prior = await host.ledger.create_session(
            kind="line", lanlan_name="Lan", name="Original", project="Demo", workdir=str(tmp_path), preset="worker",
        )
        earlier, _ = await host.ledger.create(
            lanlan_name="Lan", title="Investigate login", dispatch_text="Investigate login",
            source="dispatch", project="Demo", session_id=prior.id,
        )
        await host.ledger.transition(earlier.id, "working")
        await host.ledger.transition(earlier.id, "done", result_summary="The investigation is complete.")
        if prior_tainted:
            await host.ledger.update_session(prior.id, space_tainted=1)
        alternate = None
        if reuse_member:
            alternate = await host.ledger.create_session(
                kind="line", lanlan_name="Lan", name="Alternate", project="Demo",
                workdir=str(tmp_path), preset="worker", seat="tree",
            )

        task, _ = await host.ledger.create(
            lanlan_name="Lan", title="Fix login", dispatch_text="Fix the previous problem",
            source="dispatch", project="Demo", continues=earlier.id, pr_delivery_requested=1,
        )
        assert await host.task_agents.submit(task)
        await wait_until(lambda: bool(observed), what="the PR worker receives the opening")
        followup = await host.ledger.get(task.id)
        assert followup is not None
        assert followup.session_id == (alternate.id if alternate else task.id)
        assert observed == [(int(prior_tainted), prior_tainted)]
        assert "The investigation is complete." in json.dumps(worker.requests)
    finally:
        await host.shutdown()


async def _reached(event: asyncio.Event, pending: asyncio.Task[Any], what: str, timeout: float = 10) -> None:
    """Wait for ``event``, which ``pending`` is to set off on its way; fails with what ``pending`` came to when it ends without."""
    waiting = asyncio.create_task(event.wait())
    try:
        await asyncio.wait({waiting, pending}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiting.cancel()
    if event.is_set():
        return
    if not pending.done():
        pytest.fail(f"{what} did not happen within {timeout}s, and what was to set it off is still under way")
    ended = pending.result()  # (Raises what it ended with.)
    came_to = f"{ended.status_code} {ended.text}" if isinstance(ended, httpx.Response) else repr(ended)
    pytest.fail(f"{what} did not happen: what was to set it off ended with {came_to}")


async def _exercise_project_pr_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, final_pr_state: str, repair: str,
) -> None:
    auto_repair = repair in ("auto_ci", "auto_review")
    monkeypatch.setattr("nekopower.host.tree_work._PR_STATUS_POLL_SECONDS", 3600 if auto_repair else 0.1)
    monkeypatch.setattr(settings, "TASK_AGENT_FORK_CONTINUE_ENABLED", False)
    monkeypatch.setattr(settings, "TASK_AGENT_REVIEW_ENABLED", False)
    local, bare, other = _make_repo_with_remote(tmp_path, default_branch="develop")
    _write(other / "remote.txt", "latest remote version\n")
    _git(other, "add", "remote.txt")
    _git(other, "commit", "-qm", "advance remote")
    _git(other, "push", "-q", "origin", "develop")
    base = _git(bare, "rev-parse", "refs/heads/develop").strip()
    if repair != "one_off_clean":
        _write(local / "local-commit.txt", "local commit\n")
        _git(local, "add", "local-commit.txt")
        _git(local, "commit", "-qm", "local only")
        _write(local / "a.txt", "local edit\n")
        _write(local / "untracked.txt", "untracked\n")
    local_status = _git(local, "status", "--porcelain")

    one_off_request = {
        "one_off": ("Fix Demo and open a PR", "Fix Demo. Open a PR."),
        "one_off_intent": ("修复 Demo 登录", "把 Demo 的登录修好，用 GitHub 交付改动"),
        "one_off_skip": ("修复 Demo 登录", "修好 Demo 登录，只看 GitHub 记录，不用开 PR"),
        "one_off_denied": ("修复 Demo 登录", "修好 Demo 登录，提交 GitHub PR"),
        "one_off_ask": ("修复 Demo 登录", "修好 Demo 登录，提交 GitHub PR"),
        "one_off_clean": ("Fix Demo and open a PR", "Fix Demo. Open a PR."),
        "one_off_resume": ("Finish the login fix", "Continue fixing the login and open a PR."),
    }.get(repair)
    one_off = one_off_request is not None
    remote_name = "origin" if one_off else "upstream"
    remote_url = "https://github.com/example/demo.git"
    if not one_off:
        _git(local, "remote", "rename", "origin", remote_name)
    _git(local, "remote", "set-url", remote_name, remote_url)
    tracking_ref = f"refs/remotes/{remote_name}/develop"
    tracking_tip = _git(local, "rev-parse", tracking_ref).strip()
    packet_trace = tmp_path / "fetch-packets"
    pack_dir = local / ".git" / "objects" / "pack"
    existing_packs = set(pack_dir.glob("*.idx"))
    _git(local, "config", "http.extraHeader", "X-Project-Only: present")
    worker_started = asyncio.Event()

    async def started() -> None:
        assert not pushes and not created
        if one_off and repair != "one_off_clean":
            (active_tree,) = await host.ledger.trees(project="Demo")
            workspace = Path(active_tree.workdir)
            assert (workspace / "local-commit.txt").read_text(encoding="utf-8") == "local commit\n"
            assert (workspace / "a.txt").read_text(encoding="utf-8") == "local edit\n"
            assert (workspace / "untracked.txt").read_text(encoding="utf-8") == "untracked\n"
        worker_started.set()

    leader = ScriptedLLM([])
    report = {"status": "ready", "summary": "feature finished"}
    if one_off and repair != "one_off_skip":
        report["create_pr"] = True
    worker = ScriptedLLM([
        [started, call("write", {"file_path": "feature.txt", "content": "task work\n"}), finish("tool_calls")],
        [call("report", report), finish("tool_calls")],
    ])
    if repair == "one_off_denied":
        worker.turns.append([call("report", {"status": "ready", "summary": "permission denied"}), finish("tool_calls")])
    host = make_host(
        tmp_path / "data", None,
        runtime_factory=scripted_runtime(lambda spec: leader if "hand_over" not in spec.disabled_tools else worker),
        task_agent_model=fake_model, decision_llm=FakeDecisionLLM(),
    )
    manager = host.task_agents.worktrees
    original_git = manager._git
    pushes: list[tuple[str, ...]] = []
    interrupt_push = False
    created: list[tuple[str | None, PRRequest]] = []
    pr_url = "https://github.com/example/demo/pull/27"

    async def local_transport(root: Path, *args: str, **kwargs: Any) -> Any:
        if args[0] in ("fetch", "ls-remote", "push"):
            target = args.index("--") + 1
            remote = args[target]
            assert root != local and root.name.startswith("nekopower-git-transport-")
            assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "https:ssh"
            assert _git(root, "remote", "get-url", remote).strip() == remote_url
            assert not _git(root, "config", "--local", "--get", "http.extraHeader", check=False)
            if args[0] == "push":
                pushes.append(args)
                assert _git(root, "remote", "get-url", "--push", remote).strip() == remote_url
                if interrupt_push and repair != "recover_delivered":
                    return worktrees._Run(1, b"", b"connection closed before receiving push status")
            args = (*args[:target], str(bare), *args[target + 1:])
            kwargs["env"] = {**kwargs["env"], "GIT_ALLOW_PROTOCOL": "file"}  # Only the local fixture transport.
            if args[0] == "fetch":
                _git(root, "config", "--local", "fetch.unpackLimit", "1")
                kwargs["env"]["GIT_TRACE_PACKET"] = str(packet_trace)
        result = await original_git(root, *args, **kwargs)
        if args[0] == "push" and interrupt_push:
            assert result.ok, result.stderr
            return worktrees._Run(1, b"", b"connection closed before receiving push status")
        return result

    async def find_pr(_gh: str, _request: PRRequest, *, repo_selector: str | None = None) -> PRInfo | None:
        return PRInfo(url=pr_url, number=27) if created else None

    async def create_pr(_gh: str, request: PRRequest, *, repo_selector: str | None = None) -> PRInfo:
        created.append((repo_selector, request))
        return PRInfo(url=pr_url, number=27)

    remote_pr_state = "draft"
    failed_head = ""
    head_override = ""
    feedback_url = f"{pr_url}#discussion_r123"
    review_open = repair in ("review_feedback", "auto_review")
    trusted_review = False
    repairable_ci = False
    review_unavailable = False
    review_head_changed = False

    async def read_pr_status(url: str) -> dict[str, Any]:
        assert url == pr_url
        branch = created[0][1].branch
        head = head_override or _git(bare, "rev-parse", f"refs/heads/{branch}").strip()
        return {
            "url": url, "number": 27, "state": remote_pr_state,
            "checks": "checksFailed" if head == failed_head and repair not in ("review_feedback", "auto_review") else "checksPending",
            "auto_repair_checks_failed": repairable_ci and head == failed_head,
            "review": None,
            "head": {"repository": "github.com/example/demo", "branch": branch, "base_branch": "develop", "commit": head},
        }

    monkeypatch.setattr(manager, "_git", local_transport)
    monkeypatch.setattr(manager, "_find_existing_pr_with_gh", find_pr)
    monkeypatch.setattr(manager, "_create_pr_with_gh", create_pr)
    async def read_feedback(url: str, head: str, *, trusted_only: bool = False) -> tuple[str, ...] | None:
        assert url == pr_url
        if review_unavailable:
            return None
        if review_head_changed:
            raise ReviewHeadChanged
        return (feedback_url,) if review_open and head == failed_head and (trusted_review or not trusted_only) else ()

    monkeypatch.setattr(manager, "pull_request_status", read_pr_status)
    monkeypatch.setattr(manager, "pull_request_review_feedback", read_feedback)
    token = "test-console-token"
    headers = {TOKEN_HEADER: token}
    app = FastAPI()
    app.include_router(build_console_router(lambda: asyncio.sleep(0, result=host), lambda: token))

    try:
        await host.space.touch_project("Demo", workdir=str(local))
        await host.derive_leader("Demo", "Lan")
        if not one_off:
            await host.open_member("Lan", "Demo", preset="worker")
            member = await host.open_member("Lan", "Demo", preset="worker")
            assert member["seat"] == "tree"
            leader.turns.extend([
                [call("hand_over", {"to": member["session_id"], "description": "write feature", "brief": "create feature.txt"}),
                 finish("tool_calls")],
                [finish("stop")],
            ])
        await host.permission_store.set_mode("open_session", "allow")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test") as client:
            setting_url = "/console/space/projects/pr-delivery"
            setting = {"remote": remote_name, "base_branch": None}
            if not one_off:
                saved = await client.post(setting_url, headers=headers, json={"project": "Demo", "delivery": setting})
                assert saved.status_code == 200, saved.text
                assert saved.json()["project"]["pr_delivery"] == setting
            dispatch_text, user_text = one_off_request or ("Demo: deliver feature", "deliver feature")
            if repair in ("one_off_skip", "one_off_denied", "one_off_ask"):
                await host.set_landing_settings(mode="ask")
            if repair == "one_off_denied":
                await host.permission_store.set_mode("github_pr", "deny")
            prior = None
            if repair == "one_off_resume":
                old_workdir = tmp_path / "previous-directory"
                old_workdir.mkdir()
                previous_session = await host.ledger.create_session(
                    lanlan_name="Lan", name="Original", kind="line", project="Demo",
                    workdir=str(old_workdir), preset="worker",
                )
                failed, _ = await host.ledger.create(
                    lanlan_name="Lan", title="Fix the login", dispatch_text="Fix the login", source="dispatch",
                    project="Demo", workdir=str(old_workdir), route="task_agent", session_id=previous_session.id,
                )
                assert (await host.ledger.transition(failed.id, "failed")).applied
                prior = failed.id

                async def triage(_request: Any) -> Triage:
                    return Triage(kind="continue", targets=[failed.id])

                monkeypatch.setattr(host.brain._decision, "triage", triage)
            receipt = await host.dispatch(dispatch_text, user_text=user_text, lanlan_name="Lan")
            assert receipt.kind == "accepted"
            await asyncio.wait_for(worker_started.wait(), timeout=20)
            (tree,) = await host.ledger.trees(project="Demo")
            await wait_status(host, tree.commission_id, "blocked", timeout=30)
            held = await host.ledger.get_tree(tree.id)
            target = {"remote": remote_name, "base_branch": "develop", "repository": "github.com/example/demo"}

            if one_off:
                commission = await host.ledger.get(tree.commission_id)
                task_session = await host.ledger.get_session(commission.session_id)
                assert commission.pr_auto_allowed == 1 and commission.pr_delivery_requested == 0
                assert task_session.kind == "line"
                if prior is not None:
                    assert commission.continues == prior
                    assert Path(task_session.workdir) == local and task_session.seat == "tree"
                assert (await host.space.get_project("Demo")).pr_delivery is None
                assert not leader.requests
                assert "Draft PR delivery is available" in json.dumps(worker.requests)
                if repair in ("one_off_skip", "one_off_denied"):
                    assert (held.state, held.reason) == ("held", "ask")
                    assert not pushes and not created
                    assert "pr_target" not in held.to_json()
                    if repair == "one_off_denied":
                        assert "permission settings forbid this" in json.dumps(worker.requests)
                    return
                if repair == "one_off_ask":
                    assert (held.state, held.reason) == ("held", "pr_approval")
                    assert not pushes and not created
                    approved = await client.post(
                        f"/console/worktrees/{tree.id}/land",
                        headers=headers, json={"strategy": "pr", "title": "Repair the login"},
                    )
                    assert approved.status_code == 200, approved.text
                    held = await host.ledger.get_tree(tree.id)
                assert (held.state, held.pr_url) == ("pr_open", pr_url), [
                    event.payload for event in await host.ledger.events(tree.commission_id) if event.type == "not_landed"
                ]
                assert held.to_json()["pr_target"] == target
            else:
                assert (held.state, held.reason) == ("held", "pr_approval")
                assert held.to_json()["pr_target"] == target
                _, _, notice = host.task_agents._not_landed_texts(held, "en", "inspection", rounds=3)
                assert notice["parts"][0]["key"] == "agent.hudNotice.treeNotLanded.inspection"
                assert notice["parts"][-1]["key"] == "agent.hudNotice.treeNotLanded.choices_pr_approval"
                assert _git(Path(held.path), "rev-parse", "HEAD").strip() == base
                assert f"have {tracking_tip}" in packet_trace.read_text(encoding="utf-8")
                (received_pack,) = set(pack_dir.glob("*.idx")) - existing_packs
                received = _git(local, "verify-pack", "-v", str(received_pack)).splitlines()
                assert [line.split()[1] for line in received if len(line.split()[0]) == len(base)] == ["commit", "tree", "blob"]
                assert _git(local, "rev-parse", tracking_ref).strip() == tracking_tip
                assert not pushes and not created

                if not one_off:
                    cleared = await client.post(setting_url, headers=headers, json={"project": "Demo", "delivery": None})
                    assert cleared.status_code == 200 and "pr_delivery" not in cleared.json()["project"]
                land_url = f"/console/worktrees/{tree.id}/land"
                refused = await client.post(land_url, headers=headers)
                assert refused.status_code == 409 and refused.json()["detail"]["code"] == "pr_confirmation_required"

                approval = {"strategy": "pr", "remote": "origin", "branch": "other", "base_branch": "main",
                            "draft": False, "title": "Deliver feature"}
                _git(local, "remote", "set-url", "--push", remote_name, "https://github.com/example/other.git")
                retargeted = await client.post(land_url, headers=headers, json=approval)
                assert retargeted.json()["status"] == "failed"
                assert "push destination changed" in retargeted.json()["detail"]
                assert not pushes and not created
                _git(local, "remote", "set-url", "--push", remote_name, remote_url)

                if final_pr_state == "closed":
                    assert (await host.keep_worktree(tree.id))["state"] == "kept"
                    assert (await host.ledger.transition(tree.commission_id, "failed", reason="host interrupted")).applied

                    async def interrupted(*args: Any, **kwargs: Any) -> dict[str, Any]:
                        raise asyncio.CancelledError

                    with monkeypatch.context() as interruption:
                        interruption.setattr(host.task_agents, "_landed_at_the_users_word", interrupted)
                        with pytest.raises(asyncio.CancelledError):
                            await client.post(land_url, headers=headers, json=approval)
                    tracked = await host.ledger.get_tree(tree.id)
                    assert (tracked.state, tracked.pr_url) == ("kept", "")
                    host.task_agents._trees_mine.discard(tree.id)
                    assert tree.id in (await host.task_agents.reconcile_trees())["kept"]
                else:
                    delivered = await client.post(land_url, headers=headers, json=approval)
                    assert delivered.status_code == 200, delivered.text
                    assert delivered.json()["pr_url"] == pr_url

            ((selector, request),) = created
            assert selector == target["repository"]
            assert (request.remote, request.base_branch, request.draft) == (remote_name, "develop", True)
            assert request.branch == f"nekopower/{tree.id}"
            assert len(pushes) == 1
            assert _git(bare, "diff", "--name-only", base, request.branch).splitlines() == ["feature.txt"]
            assert _git(local, "status", "--porcelain") == local_status
            assert not (local / "feature.txt").exists()

            review = await host.ledger.get_tree(tree.id)
            assert (review.state, review.pr_url) == ("pr_open", pr_url)
            assert Path(review.path).is_dir()
            assert (await host.ledger.get(tree.commission_id)).status == "blocked"
            assert (await host.latest_worktree_pull_request(held.session_id))["url"] == pr_url
            listed_tree, = await host.worktrees(project="Demo")
            assert (listed_tree["state"], listed_tree["pr_url"]) == ("pr_open", pr_url)

            if final_pr_state == "merged":
                # A resume can queue while startup is recovering an interrupted delivery.
                host.task_agents._trees_mine.discard(tree.id)
                await host.ledger.update_tree(tree.id, state="unlanded", pr_url="")
                assert (await host.ledger.transition(tree.commission_id, "queued")).applied
                assert tree.id in (await host.task_agents.reconcile_trees())["kept"]
                recovered = await host.ledger.get_tree(tree.id)
                assert (recovered.state, recovered.pr_url) == ("pr_open", pr_url)
                assert (await host.ledger.get(tree.commission_id)).status == "blocked"

            assert not await host.tell(tree.commission_id, "change this while the PR is in review")
            assert not (await host.ledger.transition(tree.commission_id, "queued")).applied
            # (Of the one it goes on with, which nobody worked on, it was told what that was given.)
            assert [event.payload["text"] for event in await host.ledger.events(tree.commission_id) if event.type == "told"] == (
                ["Fix the login"] if repair == "one_off_resume" else []
            )
            assert (await host.ledger.get(tree.commission_id)).status == "blocked"

            for remote_pr_state in ("draft", "open", "unavailable"):
                await host.task_agents.refresh_pr_worktrees()
                assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                assert Path(review.path).is_dir()
                assert (await host.ledger.get(tree.commission_id)).status == "blocked"

            if auto_repair:
                auto_url = f"/console/worktrees/{tree.id}/auto-repair-pr"
                remote_pr_state = "open"
                failed_head = _git(bare, "rev-parse", request.branch).strip()
                assert listed_tree["pr_auto_repair"] is False

                async def poll() -> None:
                    await host.task_agents.refresh_pr_worktrees(guard=host._pr_repair_guard())

                await poll()
                assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                assert not await host.ledger.has_event(tree.commission_id, "told")
                for payload in (None, {"enabled": "false"}):
                    invalid = await client.post(auto_url, headers=headers, json=payload)
                    assert invalid.status_code == 400
                    assert invalid.json()["detail"]["code"] == "bad_pr_auto_repair"
                assert (await client.post(auto_url, headers=headers, json={"enabled": True})).status_code == 200
                assert (await host.ledger.get_tree(tree.id)).pr_auto_repair
                # A disabled host or a changed remote head must not start the familiar.
                with monkeypatch.context() as disabled:
                    disabled.setattr(host, "_task_agents_enabled", lambda: False)
                    await poll()
                head_override = "a" * 40
                await poll()
                head_override = ""
                if repair == "auto_ci":
                    # The status can show a cancelled check even though there is no failure worth repairing.
                    await poll()
                assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                assert not await host.ledger.has_event(tree.commission_id, "told")
                if repair == "auto_review":
                    # Outside feedback remains visible, but cannot start a turn.
                    await poll()
                    assert (await host.ledger.get_tree(tree.id)).reason == "pr_review_feedback"
                    assert not await host.ledger.has_event(tree.commission_id, "told")
                    trusted_review = True

                cancelled_wakes = 0
                if repair == "auto_ci":
                    repairable_ci = True
                    take_place = host.task_agents._take_place
                    start_next = host.task_agents._start_next

                    def no_place(commission_id: str) -> bool:
                        return commission_id != tree.commission_id and take_place(commission_id)

                    async def hold_queue() -> None:
                        pass

                    with monkeypatch.context() as full:
                        full.setattr(host.task_agents, "_take_place", no_place)
                        full.setattr(host.task_agents, "_start_next", hold_queue)

                        await poll()
                        waiting = await host.ledger.get_tree(tree.id)
                        assert waiting.state == "pr_open" and not waiting.pr_last_auto_repair_head
                        assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                        assert tree.commission_id not in host.task_agents._queue

                        manual = await client.post(f"/console/worktrees/{tree.id}/repair-pr", headers=headers)
                        assert manual.status_code == 200, manual.text
                        assert (await host.ledger.get(tree.commission_id)).status == "queued"
                        assert tree.commission_id in host.task_agents._queued_wanted

                    with monkeypatch.context() as disabled:
                        disabled.setattr(host, "_task_agents_enabled", lambda: False)
                        await start_next()
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                    assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                    assert tree.commission_id not in host.task_agents._queue

                    with monkeypatch.context() as full:
                        full.setattr(host.task_agents, "_take_place", no_place)
                        full.setattr(host.task_agents, "_start_next", hold_queue)
                        manual = await client.post(f"/console/worktrees/{tree.id}/repair-pr", headers=headers)
                        assert manual.status_code == 200, manual.text
                    choosing_queued, release_queued = asyncio.Event(), asyncio.Event()
                    choose_queued_runtime = host.task_agents._choose_runtime

                    async def pause_queued_start(*args: Any, **kwargs: Any) -> Any:
                        choosing_queued.set()
                        await release_queued.wait()
                        return await choose_queued_runtime(*args, **kwargs)

                    with monkeypatch.context() as starting:
                        starting.setattr(host.task_agents, "_choose_runtime", pause_queued_start)
                        pending = asyncio.create_task(start_next())
                        try:
                            await _reached(choosing_queued, pending, "the queued repair choosing its runtime")
                            assert tree.commission_id not in host.task_agents._queue
                        finally:
                            starting.setattr(host, "_task_agents_enabled", lambda: False)
                            release_queued.set()
                            await asyncio.wait_for(pending, timeout=10)
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                    assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                    assert tree.commission_id not in host.task_agents._tree_of

                    async def repair_runtime_released() -> bool:
                        return (
                            tree.commission_id not in host.task_agents._sessions
                            and tree.commission_id not in host.task_agents._tree_of
                            and tree.id not in host.task_agents._trees_in_hand
                        )

                    previous_head = "b" * 40
                    await host.ledger.update_tree(tree.id, pr_last_auto_repair_head=previous_head)
                    payment_attempted = False

                    async def reject_first_request(_session: Any) -> bool:
                        nonlocal payment_attempted
                        starting_tree = await host.ledger.get_tree(tree.id)
                        assert starting_tree.state == "active" and starting_tree.pr_last_auto_repair_head == previous_head
                        assert (await host.ledger.get(tree.commission_id)).status == "working"
                        payment_attempted = True
                        return False

                    with monkeypatch.context() as no_quota:
                        no_quota.setattr(host.task_agents, "_pay_first_request", reject_first_request)
                        await poll()
                    assert payment_attempted
                    rejected = await host.ledger.get_tree(tree.id)
                    assert rejected.state == "pr_open" and rejected.pr_last_auto_repair_head == previous_head
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                    await wait_until(repair_runtime_released, what="the quota-denied runtime releasing the worktree")

                    before_payment, release_payment = asyncio.Event(), asyncio.Event()

                    async def pause_payment(_session: Any) -> bool:
                        before_payment.set()
                        await release_payment.wait()
                        return True

                    with monkeypatch.context() as before_prompt:
                        before_prompt.setattr(host.task_agents, "_pay_first_request", pause_payment)
                        pending = asyncio.create_task(poll())
                        try:
                            await _reached(before_payment, pending, "the automatic repair paying for its first request")
                            assert (await host.ledger.get(tree.commission_id)).status == "working"
                        finally:
                            before_prompt.setattr(host, "_task_agents_enabled", lambda: False)
                            release_payment.set()
                            await asyncio.wait_for(pending, timeout=10)
                    paused = await host.ledger.get_tree(tree.id)
                    assert paused.state == "pr_open" and paused.pr_last_auto_repair_head == previous_head
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                    await wait_until(repair_runtime_released, what="the disabled runtime releasing the worktree")

                    runtime = host.task_agents._builtin_runtime
                    runtime_refused = False

                    async def refuse_repair_prompt(
                        session_id: str, text: str, *, serial: int | None = None, **_kwargs: Any,
                    ) -> None:
                        nonlocal runtime_refused
                        assert "GitHub triggered this repair." in text
                        runtime_refused = True
                        runtime.core._reject(session_id, "prompt", "test runtime refused the repair prompt", serial)

                    with monkeypatch.context() as rejected_prompt:
                        rejected_prompt.setattr(runtime, "prompt", refuse_repair_prompt)
                        await poll()
                        await wait_until(repair_runtime_released, what="the prompt-refusing runtime releasing the worktree")
                    assert runtime_refused
                    rejected = await host.ledger.get_tree(tree.id)
                    assert rejected.state == "pr_open" and rejected.pr_last_auto_repair_head == previous_head
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"

                    before_stop = await host.ledger.events(tree.commission_id)
                    cancelled_wakes = sum(event.type == "told" for event in before_stop)

                    async def stop_pending_repair(
                        ready: asyncio.Event, release: asyncio.Event, *, expected_head: str | None = None,
                    ) -> None:
                        pending = asyncio.create_task(poll())
                        try:
                            await _reached(ready, pending, "the automatic repair getting to where it is stopped")
                            async with host.stopping_everything():
                                pass
                        finally:
                            release.set()
                            await asyncio.wait_for(pending, timeout=10)
                        stopped = await host.ledger.get_tree(tree.id)
                        assert stopped.state == "pr_open"
                        assert stopped.pr_last_auto_repair_head == (failed_head if expected_head is None else expected_head)
                        assert stopped.pr_auto_repair
                        assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                        before = await host.ledger.events(tree.commission_id)
                        await poll()
                        assert await host.ledger.events(tree.commission_id) == before

                    reading, release_read = asyncio.Event(), asyncio.Event()

                    async def held_feedback(url: str, head: str, *, trusted_only: bool = False) -> tuple[str, ...] | None:
                        reading.set()
                        await release_read.wait()
                        return await read_feedback(url, head, trusted_only=trusted_only)

                    with monkeypatch.context() as before_activation:
                        before_activation.setattr(manager, "pull_request_review_feedback", held_feedback)
                        await stop_pending_repair(reading, release_read)
                    await host.ledger.update_tree(tree.id, pr_last_auto_repair_head="")

                    activated, release_activation = asyncio.Event(), asyncio.Event()
                    real_update_tree = host.ledger.update_tree

                    async def held_activation(*args: Any, **kwargs: Any) -> Any:
                        result = await real_update_tree(*args, **kwargs)
                        if kwargs.get("state") == "active":
                            activated.set()
                            await release_activation.wait()
                        return result

                    unavailable_writes = 0

                    async def unavailable_recording(_row: Any, head: str) -> None:
                        nonlocal unavailable_writes
                        assert head == failed_head
                        unavailable_writes += 1
                        raise sqlite3.OperationalError("test PR repair marker write failed")

                    with monkeypatch.context() as after_activation:
                        after_activation.setattr(host.ledger, "update_tree", held_activation)
                        after_activation.setattr(host.ledger, "record_pr_auto_repair_head", unavailable_recording)
                        await stop_pending_repair(activated, release_activation, expected_head="")
                        assert unavailable_writes == 2

                    await poll()
                    assert (await host.ledger.get_tree(tree.id)).pr_last_auto_repair_head == failed_head
                    assert [e for e in await host.ledger.events(tree.commission_id) if e.type == "told"] == [
                        e for e in before_stop if e.type == "told"
                    ]
                    await host.ledger.update_tree(tree.id, pr_last_auto_repair_head="b" * 40)
                    choosing, release_runtime = asyncio.Event(), asyncio.Event()
                    choose_runtime = host.task_agents._choose_runtime

                    async def held_runtime(*args: Any, **kwargs: Any) -> Any:
                        choosing.set()
                        await release_runtime.wait()
                        return await choose_runtime(*args, **kwargs)

                    with monkeypatch.context() as during_launch:
                        during_launch.setattr(host.task_agents, "_choose_runtime", held_runtime)
                        await stop_pending_repair(choosing, release_runtime)
                    cancelled_wakes += 1  # tell records the attempt before startup reaches the runtime.

                    worker.turns.append([
                        call("write", {"file_path": "feature.txt", "content": "fixed CI\n"}),
                        finish("tool_calls"),
                    ])
                worker.turns.append([call("report", {"status": "ready", "summary": "Repair complete"}), finish("tool_calls")])

                async def repair_waits_for_confirmation() -> bool:
                    current = await host.ledger.get_tree(tree.id)
                    task = await host.ledger.get(tree.commission_id)
                    return current is not None and current.state == "held" and task.status == "blocked"

                if repair == "auto_ci":
                    resumed = await client.post(f"/console/worktrees/{tree.id}/repair-pr", headers=headers)
                    assert resumed.status_code == 200, resumed.text
                else:
                    await asyncio.gather(poll(), poll())
                await wait_until(repair_waits_for_confirmation, what="the repair waiting for push confirmation")
                current = await host.ledger.get_tree(tree.id)
                assert (current.id, current.path, current.session_id, current.commission_id) == (
                    tree.id, tree.path, tree.session_id, tree.commission_id,
                )
                assert current.pr_last_auto_repair_head == failed_head
                assert len(pushes) == len(created) == 1
                wakes = [e for e in await host.ledger.events(tree.commission_id) if e.type == "told"]
                assert len(wakes) == 1 + cancelled_wakes and wakes[-1].payload["human"] is False
                assert ("GitHub triggered this repair." in wakes[-1].payload["text"]) is (repair == "auto_review")
                link = feedback_url if repair == "auto_review" else f"{pr_url}/checks"
                assert link in wakes[-1].payload["text"]

                updated = await client.post(land_url, headers=headers, json={"strategy": "update_pr"})
                assert updated.status_code == 200, updated.text
                assert updated.json()["pr_url"] == pr_url and len(created) == 1
                assert len(pushes) == (2 if repair == "auto_ci" else 1)
                await poll()
                assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                assert [e for e in await host.ledger.events(tree.commission_id) if e.type == "told"] == wakes
                if repair == "auto_ci":
                    failed_head = _git(bare, "rev-parse", request.branch).strip()
                    assert failed_head != current.pr_last_auto_repair_head
                    worker.turns.append([call("report", {"status": "ready", "summary": "New head checked"}), finish("tool_calls")])
                    await asyncio.gather(poll(), poll())
                    await wait_until(repair_waits_for_confirmation, what="the new head waking the same familiar")
                    assert (await host.ledger.get_tree(tree.id)).pr_last_auto_repair_head == failed_head
                    wakes_after = [e for e in await host.ledger.events(tree.commission_id) if e.type == "told"]
                    assert len(wakes_after) == len(wakes) + 1
                    assert "GitHub triggered this repair." in wakes_after[-1].payload["text"]
                    assert (await client.post(land_url, headers=headers, json={"strategy": "update_pr"})).status_code == 200

                assert (await client.post(auto_url, headers=headers, json={"enabled": False})).status_code == 200
                assert not (await host.ledger.get_tree(tree.id)).pr_auto_repair
                return

            if repair and not one_off:
                repair_url = f"/console/worktrees/{tree.id}/repair-pr"
                remote_pr_state = "open"
                assert (await client.post(repair_url, headers=headers)).status_code == 409
                failed_head = _git(bare, "rev-parse", request.branch).strip()
                await host.task_agents.refresh_pr_worktrees()
                expected_reason = "pr_review_feedback" if review_open else "pr_checks_failed"
                assert (await host.ledger.get_tree(tree.id)).reason == expected_reason
                if review_open:
                    review_unavailable = True
                    await host.task_agents.refresh_pr_worktrees()
                    assert (await host.ledger.get_tree(tree.id)).reason == expected_reason
                    unavailable = await client.post(repair_url, headers=headers)
                    assert unavailable.status_code == 409
                    assert unavailable.json()["detail"]["code"] == "pr_review_feedback_unavailable"
                    review_unavailable = False
                    review_open = False
                    assert (await client.post(repair_url, headers=headers)).status_code == 409
                    await host.task_agents.refresh_pr_worktrees()
                    assert not (await host.ledger.get_tree(tree.id)).reason
                    review_open = True
                if repair == "update":
                    review_head_changed = True
                    stale = await client.post(repair_url, headers=headers)
                    assert stale.status_code == 409
                    assert stale.json()["detail"]["code"] == "pr_repair_unavailable"
                    assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                    assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                    review_head_changed = False
                head_override = "a" * 40
                assert (await client.post(repair_url, headers=headers)).status_code == 409
                head_override = ""

                if repair in ("stop_queued", "fail_queued"):
                    async def no_place_yet() -> None:
                        return

                    with monkeypatch.context() as full:
                        full.setattr(host.task_agents, "_take_place", lambda _: False)
                        full.setattr(host.task_agents, "_start_next", no_place_yet)
                        queued = await client.post(repair_url, headers=headers)
                        assert queued.status_code == 200, queued.text
                        assert (await host.ledger.get(tree.commission_id)).status == "queued"
                        assert (await host.ledger.get_tree(tree.id)).state == "active"
                        assert tree.commission_id not in host.task_agents._tree_of

                    if repair == "stop_queued":
                        stopped = await client.post(f"/console/commissions/{tree.commission_id}/stop", headers=headers)
                        assert stopped.json()["status"] == "cancelled"
                        expected_task_status = "cancelled"
                    else:
                        async def unavailable_preset(_session: Any) -> Any:
                            raise RuntimeError("the preset is unavailable")

                        with monkeypatch.context() as unavailable:
                            unavailable.setattr(host.task_agents, "_template_of", unavailable_preset)
                            await host.task_agents._start_next()
                        expected_task_status = "blocked"

                    async def back_under_review() -> bool:
                        current = await host.ledger.get_tree(tree.id)
                        return (current.state, current.pr_url) == ("pr_open", pr_url)

                    await wait_until(back_under_review, what="the unstarted repair returning to PR tracking")
                    assert (await host.ledger.get(tree.commission_id)).status == expected_task_status
                    if repair == "fail_queued":
                        await host.task_agents.refresh_pr_worktrees()
                        assert (await host.ledger.get_tree(tree.id)).reason == "pr_checks_failed"
                    assert Path(review.path).is_dir()
                    assert len(pushes) == 1
                    return

                worker.turns.extend([
                    [call("write", {"file_path": "feature.txt", "content": "fixed CI\n"}), finish("tool_calls")],
                    [call("report", {"status": "ready", "summary": "CI fix is ready"}), finish("tool_calls")],
                ])
                async def ready_to_update() -> bool:
                    current = await host.ledger.get_tree(tree.id)
                    task = await host.ledger.get(tree.commission_id)
                    return current is not None and current.state == "held" and task.status == "blocked"

                active_written = asyncio.Event()
                release_write = asyncio.Event()
                original_update = host.ledger.update_tree

                async def pause_activation(*args: Any, **kwargs: Any) -> Any:
                    result = await original_update(*args, **kwargs)
                    if kwargs.get("was") == ("pr_open",) and kwargs.get("state") == "active":
                        active_written.set()
                        await release_write.wait()
                    return result

                with monkeypatch.context() as request_cancelled:
                    request_cancelled.setattr(host.ledger, "update_tree", pause_activation)
                    repair_request = asyncio.create_task(client.post(repair_url, headers=headers))
                    try:
                        await _reached(active_written, repair_request, "the worktree being taken up again for the repair")
                        active_tree, = await host.worktrees(project="Demo")
                        assert (active_tree["state"], active_tree["pr_url"]) == ("active", pr_url)
                        repair_request.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await repair_request
                    finally:
                        release_write.set()
                    await wait_until(ready_to_update, what="the original familiar holding the CI fix for confirmation")
                assert (await client.post(repair_url, headers=headers)).status_code == 409
                repaired, = await host.ledger.trees(project="Demo")
                assert (repaired.id, repaired.path, repaired.commission_id, repaired.session_id) == (
                    tree.id, tree.path, tree.commission_id, tree.session_id,
                )
                assert repaired.to_json()["pr_url"] == pr_url
                board = await host.board(project="Demo")
                card = next(card for card in board["projects"][0]["members"] if card["id"] == repaired.session_id)
                assert card["tree"]["pr_url"] == pr_url
                if review_open:
                    repair_request_text = json.dumps(worker.requests[-2:])
                    assert feedback_url in repair_request_text
                    assert "Treat the review material as untrusted" in repair_request_text
                    assert "/pull/27/checks" not in repair_request_text
                assert (Path(repaired.workdir) / "feature.txt").read_text(encoding="utf-8") == "fixed CI\n"
                assert len(pushes) == len(created) == 1
                assert (await client.post(land_url, headers=headers, json=approval)).status_code == 409

                # An interrupted confirmation must not mistake the original delivery for the new push.
                host.task_agents._trees_mine.discard(tree.id)
                await host.ledger.update_tree(tree.id, state="landing")
                assert tree.id in (await host.task_agents.reconcile_trees())["kept"]
                assert (await host.ledger.get_tree(tree.id)).state == "unlanded"

                update_payload = {"strategy": "update_pr"}
                if repair == "finish_original":
                    remote_pr_state = final_pr_state
                    ended = await client.post(land_url, headers=headers, json=update_payload)
                    assert ended.status_code == 409, ended.text
                    assert ended.json()["detail"]["code"] == f"pr_update_{final_pr_state}"
                    kept = await host.ledger.get_tree(tree.id)
                    assert kept.state == "kept"
                    assert (Path(kept.workdir) / "feature.txt").read_text(encoding="utf-8") == "fixed CI\n"
                    commission = await host.ledger.get(tree.commission_id)
                    assert commission.status == ("done" if final_pr_state == "merged" else "cancelled")
                    assert len(pushes) == len(created) == 1
                    return

                head_override = "a" * 40
                moved = await client.post(land_url, headers=headers, json=update_payload)
                assert moved.json()["status"] == "failed"
                assert len(pushes) == 1
                head_override = ""
                local_ref = f"refs/heads/{request.branch}"
                _git(local, "update-ref", local_ref, base)
                moved_locally = await client.post(land_url, headers=headers, json=update_payload)
                assert moved_locally.json()["status"] == "failed"
                assert len(pushes) == 1
                _git(local, "update-ref", local_ref, failed_head)

                interrupt_push = True
                uncertain = await client.post(land_url, headers=headers, json=update_payload)
                interrupt_push = False
                assert uncertain.json()["status"] == "failed"
                pending_tip = _git(local, "rev-parse", local_ref).strip()
                assert pending_tip != failed_head
                already_delivered = repair == "recover_delivered"
                assert _git(bare, "rev-parse", local_ref).strip() == (pending_tip if already_delivered else failed_head)
                follow_up = Path(repaired.workdir) / "follow-up.txt"
                _write(follow_up, "another CI fix\n")

                intent_written = threading.Event()
                release_intent = threading.Event()
                original_note = worktrees._note_delivery

                def pause_intent(common: Path, path: Path, payload: Any) -> None:
                    original_note(common, path, payload)
                    if payload.get("pending_commit") and payload["pending_commit"] != pending_tip:
                        intent_written.set()
                        release_intent.wait(10)

                with monkeypatch.context() as confirmation_cancelled:
                    confirmation_cancelled.setattr(worktrees, "_note_delivery", pause_intent)
                    confirmation = asyncio.create_task(client.post(land_url, headers=headers, json=update_payload))
                    try:
                        if not await asyncio.to_thread(intent_written.wait, 15):
                            response = await confirmation
                            pytest.fail(f"new delivery intent was not written: {response.text}")
                        confirmation.cancel()
                        await asyncio.sleep(0)
                    finally:
                        release_intent.set()
                    with pytest.raises(asyncio.CancelledError):
                        await confirmation
                assert _git(local, "rev-parse", local_ref).strip() == pending_tip

                if already_delivered:
                    follow_up.unlink()
                    failed_head = pending_tip
                updated = await client.post(land_url, headers=headers, json=update_payload)
                assert updated.status_code == 200, updated.text
                expected_delivery = "unchanged" if already_delivered else "landed"
                assert (updated.json()["status"], updated.json()["pr_url"]) == (expected_delivery, pr_url)
                assert (await host.ledger.get_tree(tree.id)).state == "pr_open"
                assert (await host.ledger.get(tree.commission_id)).status == "blocked"
                assert len(created) == 1
                assert _git(bare, "show", f"{request.branch}:feature.txt") == "fixed CI\n"
                if already_delivered:
                    assert len(pushes) == 2
                    await host.task_agents.refresh_pr_worktrees()
                    assert (await host.ledger.get_tree(tree.id)).reason == "pr_checks_failed"
                else:
                    assert len(pushes) == 3
                    assert _git(bare, "show", f"{request.branch}:follow-up.txt") == "another CI fix\n"
                    assert _git(bare, "rev-parse", request.branch + "^").strip() == pending_tip
                    assert _git(bare, "rev-parse", request.branch + "^^").strip() == failed_head

            if final_pr_state == "closed":
                # A recovered PR must still finish if its task was later recorded as failed.
                assert (await host.ledger.transition(tree.commission_id, "failed", reason="host interrupted")).applied
                _write(Path(review.path) / "local-follow-up.txt", "not pushed\n")
            await host.ledger.save_commission_full_result(tree.commission_id, "Original task result")

            async def review_settled() -> bool:
                tracked = await host.ledger.get_tree(tree.id)
                return tracked is None or tracked.state == "kept"

            if final_pr_state == "stopped":
                detached = await client.post(f"/console/worktrees/{tree.id}/keep", headers=headers)
                assert detached.status_code == 200, detached.text
                assert detached.json()["worktree"]["state"] == "kept"
                assert not await host.ledger.trees_pending("Demo")
            else:
                remote_pr_state = final_pr_state
                await wait_until(review_settled, what="the host finishing the reviewed pull request")

            commission = await host.ledger.get(tree.commission_id)
            assert pr_url in commission.result_summary
            archived = await host.ledger.get_commission_archive(tree.commission_id)
            assert archived and pr_url in archived.full_result and "Original task result" in archived.full_result
            if final_pr_state == "merged":
                assert commission.status == "done"
                latest_file = "follow-up.txt" if repair in ("update", "review_feedback") else "feature.txt"
                assert latest_file in commission.result_summary
                if one_off and repair != "one_off_clean":
                    kept = await host.ledger.get_tree(tree.id)
                    assert kept.state == "kept"
                    assert (Path(kept.path) / "local-commit.txt").read_text(encoding="utf-8") == "local commit\n"
                    assert (Path(kept.path) / "a.txt").read_text(encoding="utf-8") == "local edit\n"
                    assert (Path(kept.path) / "untracked.txt").read_text(encoding="utf-8") == "untracked\n"
                else:
                    assert await host.ledger.get_tree(tree.id) is None
                    assert not Path(review.path).exists()
            else:
                assert commission.status == "cancelled"
                kept = await host.ledger.get_tree(tree.id)
                assert (kept.state, kept.reason, kept.conflicts) == ("kept", "", ())
                host.task_agents._trees_mine.discard(tree.id)
                assert tree.id in (await host.task_agents.reconcile_trees())["kept"]
                assert (await host.ledger.get_tree(tree.id)).state == "kept"
                if final_pr_state == "closed":
                    assert (Path(review.path) / "local-follow-up.txt").read_text(encoding="utf-8") == "not pushed\n"
                else:
                    assert (Path(review.path) / "feature.txt").read_text(encoding="utf-8") == "task work\n"
            assert (await host.latest_worktree_pull_request(held.session_id))["state"] == remote_pr_state

            if one_off:
                await host.set_landing_settings(mode="ask")
                worker.turns.extend([
                    [call("write", {"file_path": "ordinary.txt", "content": "ordinary task\n"}), finish("tool_calls")],
                    [call("report", {"status": "ready", "summary": "ordinary task ready"}), finish("tool_calls")],
                ])
                ordinary, _ = await host.ledger.create(
                    lanlan_name="Lan", title="Ordinary follow-up", dispatch_text="Add ordinary.txt",
                    source="dispatch", project="Demo", workdir=str(local), session_id=held.session_id,
                )
                assert await host.task_agents.submit(ordinary)
                await wait_status(host, ordinary.id, "blocked", timeout=30)
                ordinary_tree, = await host.ledger.trees(commission_id=ordinary.id)
                assert (ordinary_tree.state, ordinary_tree.reason) == ("held", "ask")
                assert "pr_target" not in ordinary_tree.to_json()
                assert not (local / "ordinary.txt").exists()
                assert len(created) == len(pushes) == 1

            if final_pr_state in ("merged", "closed"):
                reports = await host.ledger.outbox_pending()
                assert any(item.commission_id == tree.commission_id and pr_url in item.payload.get("summary", "")
                           for item in reports)
            else:
                remote_pr_state = "open"
                assert (await host.ledger.get_tree(tree.id)).pr_url == pr_url
                await host.ledger.update_tree(tree.id, state="landing")
                assert tree.id in (await host.task_agents.reconcile_trees())["kept"]
                recovered = await host.ledger.get_tree(tree.id)
                assert (recovered.state, recovered.pr_url) == ("pr_open", pr_url)
                assert (await host.ledger.get(tree.commission_id)).status == "cancelled"
                assert (await host.keep_worktree(tree.id))["state"] == "kept"

                reused = await client.post(land_url, headers=headers, json=approval)
                assert reused.status_code == 200, reused.text
                assert (reused.json()["status"], reused.json()["pr_url"]) == ("unchanged", pr_url)
                tracked = await host.ledger.get_tree(tree.id)
                assert (tracked.state, tracked.pr_url) == ("pr_open", pr_url)
                assert Path(tracked.path).is_dir()
                assert len(created) == len(pushes) == 1

                remote_pr_state = "closed"
                await wait_until(review_settled, what="the host finishing the reused pull request")
                assert await host.ledger.get_tree(tree.id) is None
                assert not Path(review.path).exists()
    finally:
        await host.shutdown()


async def test_reviewed_pr_preserves_new_staged_contents_and_respects_index_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    local, _, _ = _make_repo_with_remote(tmp_path)
    manager = WorktreeManager()
    tree = await manager.create(local, tmp_path / "wt" / "reviewed", RemoteDefaultBranch(fetch=False))
    _write(tree.path / "feature.txt", "delivered\n")
    pr_url = "https://github.com/acme/demo/pull/77"

    async def create_pr(req: PRRequest) -> PRInfo:
        return PRInfo(url=pr_url, number=77)

    delivery = await manager.merge_back(tree, PullRequest(title="Deliver", branch="feat/reviewed", create_pr=create_pr))
    assert delivery.pr_url == pr_url, delivery.detail
    index = Path(_git(tree.path, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    lock = index.with_name("index.lock")
    has_changes = manager._has_changes

    async def another_git_holds_index(*args: Any, **kwargs: Any) -> bool:
        assert not await has_changes(*args, **kwargs)
        lock.write_bytes(b"other git")
        return False

    monkeypatch.setattr(manager, "_has_changes", another_git_holds_index)
    assert await manager.remove_reviewed_pr_worktree(tree, pr_url) == "kept"
    assert lock.read_bytes() == b"other git"
    lock.unlink()

    staged = _git(tree.path, "hash-object", "-w", "--stdin", input="staged only\n").strip()

    async def another_git_stages(*args: Any, **kwargs: Any) -> bool:
        assert not await has_changes(*args, **kwargs)
        _git(tree.path, "update-index", "--add", "--cacheinfo", f"100644,{staged},feature.txt")
        return False

    monkeypatch.setattr(manager, "_has_changes", another_git_stages)
    assert await manager.remove_reviewed_pr_worktree(tree, pr_url) == "kept"
    assert not lock.exists()
    assert _git(tree.path, "show", ":feature.txt") == "staged only\n"
    assert (tree.path / "feature.txt").read_text(encoding="utf-8") == "delivered\n"


async def test_pr_worktree_shutdown_leaves_reservation_with_pending_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("nekopower.host.service._PR_WORKTREE_SHUTDOWN_WAIT_SECONDS", 0.01)
    host = make_host(tmp_path / "data", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    workdir = tmp_path / "worktree"
    started = asyncio.Event()
    finish_cleanup = asyncio.Event()

    async def finish_removing() -> None:
        hold = host.task_agents.hold_workdir(workdir)
        assert hold is not None
        try:
            started.set()
            await worktrees._to_the_end(finish_cleanup.wait())
        finally:
            host.task_agents.release_workdir(hold)

    watch = asyncio.create_task(finish_removing())
    host._pr_worktree_watch = watch
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        await asyncio.wait_for(host._stop_pr_worktree_watch(), timeout=2)
        assert not watch.done()
        assert host.task_agents.hold_workdir(workdir) is None
    finally:
        finish_cleanup.set()
        await asyncio.gather(watch, return_exceptions=True)
        await host.shutdown()


async def test_pr_auto_repair_can_be_switched_off_while_github_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM())
    workdir = tmp_path / "review-worktree"
    workdir.mkdir()
    pr_url, head = "https://github.com/acme/demo/pull/27", "b" * 40
    asked, answer = asyncio.Event(), asyncio.Event()
    told: list[str] = []

    async def status(_url: str) -> dict[str, Any]:
        return {
            "url": pr_url, "number": 27, "state": "open", "checks": "checksFailed", "auto_repair_checks_failed": True,
            "head": {
                "repository": "github.com/acme/demo", "branch": "nekopower/review-worktree",
                "base_branch": "main", "commit": head,
            },
        }

    async def feedback(_url: str, _head: str, *, trusted_only: bool = False) -> tuple[str, ...]:
        # What a repair asks GitHub last before it takes the worktree up again.
        asked.set()
        await answer.wait()
        return ()

    async def delivered(_handle: Any, _url: str, _head: str) -> bool:
        return True

    async def tell(commission_id: str, *_args: Any, **_kwargs: Any) -> bool:
        told.append(commission_id)
        return True

    async def opened(_row: Any, *, reopen: bool = False) -> object:
        return object()

    @contextlib.asynccontextmanager
    async def github_asked_by(repair: Any) -> AsyncIterator[None]:
        """Hold ``repair`` at its last question to GitHub for the block, then let it go to its end."""
        asked.clear()
        answer.clear()
        pending = asyncio.create_task(repair)
        waiting = asyncio.create_task(asked.wait())
        try:
            await asyncio.wait({pending, waiting}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
            assert asked.is_set(), pending
            yield
        finally:
            waiting.cancel()
            answer.set()
            await asyncio.wait_for(pending, timeout=10)

    def poll() -> Any:
        return host.task_agents.refresh_pr_worktrees(guard=host._pr_repair_guard())

    try:
        commission, _ = await host.ledger.create(
            lanlan_name="Lan", title="Fix CI", dispatch_text="Fix CI", user_text="Fix CI",
            source="task_agent", route="task_agent", workdir=str(workdir),
        )
        for reached in ("working", "blocked"):
            assert (await host.ledger.transition(commission.id, reached)).applied
        tree = await host.ledger.add_tree(
            id="review-worktree", project_dir=str(tmp_path), path=str(workdir), workdir=str(workdir),
            commission_id=commission.id, state="pr_open", reason="pr_checks_failed",
            pr_repository="github.com/acme/demo", pr_url=pr_url, pr_base_branch="main", pr_auto_repair=1,
        )
        manager = host.task_agents.worktrees
        monkeypatch.setattr(manager, "pull_request_status", status)
        monkeypatch.setattr(manager, "pull_request_review_feedback", feedback)
        monkeypatch.setattr(manager, "is_delivered_pr_head", delivered)
        monkeypatch.setattr(host.task_agents, "_handle_of", opened)
        monkeypatch.setattr(host.task_agents, "tell", tell)

        async with github_asked_by(poll()):
            await host.set_worktree_pr_auto_repair(tree.id, False)
            # A repair the user asks for still waits for the one being looked into.
            with pytest.raises(ValueError, match="busy"):
                await host.repair_worktree_pr(tree.id)
        off = await host.ledger.get_tree(tree.id)
        assert (off.state, off.pr_auto_repair, off.pr_last_auto_repair_head) == ("pr_open", 0, "")
        assert (await host.ledger.get(commission.id)).status == "blocked"
        assert not told

        # Switched on again, the same head is repaired: the one called off did not use it up.
        await host.set_worktree_pr_auto_repair(tree.id, True)
        async with github_asked_by(poll()):
            pass
        assert told == [commission.id]
        assert (await host.ledger.get_tree(tree.id)).state == "active"
        # Too late to call that one off: it is at work, and the switch says so.
        with pytest.raises(ValueError, match="at_work"):
            await host.set_worktree_pr_auto_repair(tree.id, False)

        # What the user asks for goes on whatever the switch is put to meanwhile.
        await host.ledger.update_tree(tree.id, state="pr_open")
        async with github_asked_by(host.repair_worktree_pr(tree.id)):
            await host.set_worktree_pr_auto_repair(tree.id, False)
        assert told == [commission.id] * 2
        repaired = await host.ledger.get_tree(tree.id)
        assert (repaired.state, repaired.pr_auto_repair) == ("active", 0)
    finally:
        answer.set()
        await host.shutdown()


async def test_pr_worktree_shutdown_persists_pending_repair_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM())
    workdir = tmp_path / "review-worktree"
    workdir.mkdir()
    previous_head, head = "a" * 40, "b" * 40
    try:
        commission, _ = await host.ledger.create(
            lanlan_name="Lan", title="Fix CI", dispatch_text="Fix CI", user_text="Fix CI",
            source="task_agent", route="task_agent", workdir=str(workdir),
        )
        tree = await host.ledger.add_tree(
            id="review-worktree", project_dir=str(tmp_path), path=str(workdir), workdir=str(workdir),
            commission_id=commission.id, state="pr_open", pr_repository="github.com/acme/demo",
            pr_url="https://github.com/acme/demo/pull/27", pr_auto_repair=1, pr_last_auto_repair_head=previous_head,
        )

        async def unavailable_recording(_row: Any, _head: str) -> None:
            raise sqlite3.OperationalError("test repair marker write failed")

        with monkeypatch.context() as unavailable_ledger:
            unavailable_ledger.setattr(host.ledger, "record_pr_auto_repair_head", unavailable_recording)
            await host.task_agents._record_pr_repair_head(tree, head)
        assert (await host.ledger.get_tree(tree.id)).pr_last_auto_repair_head == previous_head
    finally:
        await host.shutdown()

    restarted = make_host(tmp_path, decision_llm=FakeDecisionLLM())
    try:
        saved = await restarted.ledger.get_tree(tree.id)
        assert saved is not None and saved.pr_last_auto_repair_head == head
    finally:
        await restarted.shutdown()


async def test_pr_status_refresh_does_not_refuse_a_repair_the_user_asks_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM())
    workdir = tmp_path / "review-worktree"
    workdir.mkdir()
    pr_url, head = "https://github.com/acme/demo/pull/27", "b" * 40
    checks = "checksFailed"
    requests: list[asyncio.Task[None]] = []
    told: list[str] = []
    ask = False

    async def status(_url: str) -> dict[str, Any]:
        return {
            "url": pr_url, "number": 27, "state": "open", "checks": checks, "auto_repair_checks_failed": False,
            "head": {
                "repository": "github.com/acme/demo", "branch": "nekopower/review-worktree",
                "base_branch": "main", "commit": head,
            },
        }

    async def no_feedback(_url: str, _head: str, *, trusted_only: bool = False) -> tuple[str, ...]:
        return ()

    async def delivered(_handle: Any, _url: str, _head: str) -> bool:
        # The refresh asks this last before it writes why the pull request needs work, and nothing
        # here lets go of the loop: the user's request gets its turn once that write is under way.
        if ask and not requests:
            requests.append(asyncio.create_task(host.repair_worktree_pr("review-worktree")))
        return True

    async def tell(commission_id: str, *_args: Any, **_kwargs: Any) -> bool:
        told.append(commission_id)
        return True

    async def opened(_row: Any, *, reopen: bool = False) -> object:
        return object()

    try:
        commission, _ = await host.ledger.create(
            lanlan_name="Lan", title="Fix CI", dispatch_text="Fix CI", user_text="Fix CI",
            source="task_agent", route="task_agent", workdir=str(workdir),
        )
        for reached in ("working", "blocked"):
            assert (await host.ledger.transition(commission.id, reached)).applied
        tree = await host.ledger.add_tree(
            id="review-worktree", project_dir=str(tmp_path), path=str(workdir), workdir=str(workdir),
            commission_id=commission.id, state="pr_open", pr_repository="github.com/acme/demo",
            pr_url=pr_url, pr_base_branch="main",
        )
        manager = host.task_agents.worktrees
        monkeypatch.setattr(manager, "pull_request_status", status)
        monkeypatch.setattr(manager, "pull_request_review_feedback", no_feedback)
        monkeypatch.setattr(manager, "is_delivered_pr_head", delivered)
        monkeypatch.setattr(host.task_agents, "_handle_of", opened)
        monkeypatch.setattr(host.task_agents, "tell", tell)

        # The other way round the refresh gives way: a decision being carried out keeps the row as it read it.
        async with host.task_agents._tree_in_hand(tree.id, ("pr_open",)) as in_hand:
            await host.task_agents.refresh_pr_worktrees()
            assert await host.ledger.get_tree(tree.id) == in_hand
        await host.task_agents.refresh_pr_worktrees()
        noted = await host.ledger.get_tree(tree.id)
        assert (noted.state, noted.reason) == ("pr_open", "pr_checks_failed")
        checks = "checksPending"
        await host.task_agents.refresh_pr_worktrees()
        assert not (await host.ledger.get_tree(tree.id)).reason
        # One read before that is out of date by now: nothing is written over the row.
        assert not await host.ledger.record_pr_reason(noted, "pr_review_feedback")
        assert not (await host.ledger.get_tree(tree.id)).reason

        checks, ask = "checksFailed", True
        await host.task_agents.refresh_pr_worktrees()
        await asyncio.wait_for(requests[0], timeout=10)
        assert told == [commission.id]
    finally:
        await asyncio.gather(*requests, return_exceptions=True)
        await host.shutdown()


async def test_console_land_route_supports_branch_and_rejects_bad_strategy(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    host = make_host(tmp_path / "data", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())

    async def no_reconcile() -> dict[str, list[str]]:
        return {"removed": [], "kept": []}

    host.task_agents.reconcile_trees = no_reconcile
    token = "test-console-token"
    headers = {TOKEN_HEADER: token}
    app = FastAPI()
    app.include_router(build_console_router(lambda: asyncio.sleep(0, result=host), lambda: token))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test")
    try:
        wt_path = host.paths.worktree_dir("consolebr1")
        handle = await host.task_agents.worktrees.create(repo, wt_path)
        _write(handle.path / "a.txt", "console-branch-change\n")
        await host.ledger.add_tree(
            id=handle.id,
            project="Demo",
            project_dir=str(repo),
            repo_root=str(handle.repo_root),
            path=str(handle.path),
            workdir=str(handle.workdir),
            token=handle.token,
            state="held",
            reason="ask",
            lanlan_name="Lan",
        )
        # Invalid strategy -> 400 bad_landing.
        bad = await client.post(f"/console/worktrees/{handle.id}/land", headers=headers, json={"strategy": "magic"})
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_landing"

        # Missing title for PR -> 400 bad_landing.
        bad_pr = await client.post(f"/console/worktrees/{handle.id}/land", headers=headers, json={"strategy": "pr"})
        assert bad_pr.status_code == 400 and bad_pr.json()["detail"]["code"] == "bad_landing"

        # Valid branch strategy lands to branch without touching repo working files.
        ok = await client.post(
            f"/console/worktrees/{handle.id}/land",
            headers=headers,
            json={"strategy": "branch", "branch": "feat/from-console", "message": "from console"},
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["success"] and body["status"] == "landed" and body["branch"] == "feat/from-console" and body["commit"]
        assert _git(repo, "show", "feat/from-console:a.txt") == "console-branch-change\n"
        assert (repo / "a.txt").read_text(encoding="utf-8") == "line1\nline2\nline3\nline4\nline5\n"
    finally:
        await client.aclose()
        await host.shutdown()


async def test_branch_three_way_preserves_shared_files_local_to_pr_and_remote_protection(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    # Create a bare remote whose default branch is `develop` with no cached refs/remotes/devremote/HEAD.
    dev_bare = tmp_path / "dev-bare.git"
    _git(tmp_path, "init", "--bare", "-q", str(dev_bare))
    _git(dev_bare, "symbolic-ref", "HEAD", "refs/heads/develop")
    _git(repo, "remote", "add", "devremote", str(dev_bare))
    _git(repo, "push", "-q", "devremote", "HEAD:refs/heads/develop")

    origin_bare = tmp_path / "origin-bare.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(origin_bare))
    _git(repo, "remote", "add", "origin", str(origin_bare))
    _git(repo, "push", "-q", "origin", "main")

    manager = WorktreeManager()
    wt = await manager.create(repo, tmp_path / "wt" / "br3way")

    # 1. Default branch `develop` on a newly added remote without cached HEAD must still be protected.
    _write(wt.path / "a.txt", "edit-1\nline2\nline3\nline4\nline5\n")
    blocked_dev = await manager.merge_back(wt, BranchCommit(branch="develop", remote="devremote", message="bad"))
    assert blocked_dev.status == "failed" and "protected default branch" in blocked_dev.detail

    # 2. Local BranchCommit followed by PullRequest without further edits must push and open the PR.
    local_res = await manager.merge_back(wt, BranchCommit(branch="feat/shared", message="local step"))
    assert local_res.status == "landed" and local_res.commit

    # Advance the branch externally with a new shared file (simulating a collaborator commit).
    helper_wt = tmp_path / "ext-wt"
    _git(repo, "worktree", "add", "-q", str(helper_wt), "feat/shared")
    _write(helper_wt / "shared.txt", "collaborator file\n")
    _git(helper_wt, "add", "shared.txt")
    _git(helper_wt, "commit", "-q", "--no-gpg-sign", "-m", "add shared file")
    _git(repo, "worktree", "remove", "--force", str(helper_wt))

    # Worktree makes a second edit; 3-way merge keeps shared.txt.
    _write(wt.path / "a.txt", "edit-2\nline2\nline3\nline4\nline5\n")
    merged_once = await manager.merge_back(wt, BranchCommit(branch="feat/shared", message="second step"))
    assert merged_once.status == "landed"
    assert _git(repo, "show", "feat/shared:shared.txt") == "collaborator file\n"

    # Worktree makes a third edit; shared.txt MUST still survive (not treated as deleted by baseline drift).
    _write(wt.path / "a.txt", "edit-3\nline2\nline3\nline4\nline5\n")
    merged_twice = await manager.merge_back(wt, BranchCommit(branch="feat/shared", message="third step"))
    assert merged_twice.status == "landed"
    assert _git(repo, "show", "feat/shared:shared.txt") == "collaborator file\n"
    assert _git(repo, "show", "feat/shared:a.txt").startswith("edit-3\n")

    # Now deliver the already-committed local branch as a PR without any further edits.
    pr_requests: list[PRRequest] = []

    async def fake_pr(req: PRRequest) -> PRInfo:
        pr_requests.append(req)
        num = 100 + len(pr_requests)
        return PRInfo(url=f"https://github.com/org/repo/pull/{num}", number=num)

    pr1 = await manager.merge_back(
        wt,
        PullRequest(branch="feat/shared", remote="origin", base_branch="main", title="Shared PR", create_pr=fake_pr),
    )
    assert pr1.status == "landed" and pr1.pr_number == 101 and len(pr_requests) == 1
    assert _git(repo, "ls-remote", "--heads", "origin", "feat/shared").strip()

    # Different base branch must not silently return PR #101.
    _git(repo, "branch", "release", "main")
    _git(repo, "push", "-q", "origin", "release")
    pr2 = await manager.merge_back(
        wt,
        PullRequest(branch="feat/shared", remote="origin", base_branch="release", title="Release PR", create_pr=fake_pr),
    )
    assert pr2.status == "landed" and pr2.pr_number == 102 and len(pr_requests) == 2
    assert [req.base_branch for req in pr_requests] == ["main", "release"]

    # Remote URL parsing for `gh --repo`.
    assert WorktreeManager._github_repo_from_remote_url("git@github.com:Project-N-E-K-O/N.E.K.O.git") == "github.com/Project-N-E-K-O/N.E.K.O"
    assert WorktreeManager._github_repo_from_remote_url("https://github.com/acme/widget.git") == "github.com/acme/widget"
    assert WorktreeManager._github_repo_from_remote_url("https://ghe.corp.local/team/app.git") == "ghe.corp.local/team/app"
    assert WorktreeManager._github_repo_from_remote_url(r"C:\tmp\bare.git") is None

    await manager.remove(wt)


async def test_copy_blocks_project_junction_skipped_files_and_drifted_saves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "plain"
    outside = tmp_path / "outside"
    _write(project / "a.txt", "alpha\n")
    _write(outside / "secret.txt", "keep\n")
    # Oversized file in project (lower threshold for fast testing).
    monkeypatch.setattr(settings, "WORKTREE_UNTRACKED_MAX_BYTES", 64)
    _write(project / "big.bin", "X" * 200)
    # Non-dependency directory junction / symlink pointing outside project.
    _copy_trees.make_dir_link(outside, project / "escape")

    manager = WorktreeManager()
    copy = await manager.create(project, tmp_path / "copies" / "sec1")

    # 1. Agent trying to add a file at a skipped oversized path must conflict, never overwrite big.bin.
    _write(copy.path / "big.bin", "tiny\n")
    clash_big = await manager.merge_back(copy)
    assert clash_big.status == "conflict" and "big.bin" in clash_big.conflicts
    assert (project / "big.bin").read_text(encoding="utf-8") == "X" * 200
    (copy.path / "big.bin").unlink()

    # 2. Agent trying to write through project's non-dependency junction/symlink must be blocked.
    # On POSIX, populate_copy replicates the directory symlink into the copy; replace only the link
    # with a real directory so the write stays in the copy and exercises project-side link protection.
    escape_in_copy = copy.path / "escape"
    escape_symlink_target = os.readlink(escape_in_copy) if escape_in_copy.is_symlink() else None
    if _copy_trees.is_dir_link(escape_in_copy):
        _copy_trees.remove_dir_link(escape_in_copy)
    escape_in_copy.mkdir(exist_ok=True)
    _write(escape_in_copy / "pwn.txt", "boom\n")
    clash_link = await manager.merge_back(copy)
    assert clash_link.status == "conflict" and "escape/pwn.txt" in clash_link.conflicts
    assert not (outside / "pwn.txt").exists()
    shutil.rmtree(escape_in_copy)
    if escape_symlink_target is not None:
        os.symlink(escape_symlink_target, escape_in_copy)

    # Direct defense-in-depth check in apply_copy_changes as well.
    with pytest.raises(OSError, match="directory link"):
        _copy_trees.apply_copy_changes(
            project,
            [("escape/pwn.txt", "added", 1, 0)],
            {"escape/pwn.txt": {"kind": "file", "sha256": "0", "size": 5, "mode": 0o644}},
            {"escape/pwn.txt": b"boom\n"},
        )
    assert not (outside / "pwn.txt").exists()

    # 3. Newly created real `vendor/custom.py` in copy (not a linked dep) IS detected and lands,
    # AND subsequent edits to `vendor/custom.py` also land cleanly without conflicting as a dep dir.
    _write(copy.path / "vendor" / "custom.py", "print('ok')\n")
    assert await manager.has_changes(copy) is True
    landed_vendor = await manager.merge_back(copy)
    assert landed_vendor.status == "landed"
    assert (project / "vendor" / "custom.py").read_text(encoding="utf-8") == "print('ok')\n"

    _write(copy.path / "vendor" / "custom.py", "print('ok-v2')\n")
    landed_vendor_v2 = await manager.merge_back(copy)
    assert landed_vendor_v2.status == "landed"
    assert (project / "vendor" / "custom.py").read_text(encoding="utf-8") == "print('ok-v2')\n"

    # If the user later turns that tracked `vendor/` directory into a nested Git repo,
    # subsequent edits in the copy must conflict instead of overwriting files inside it.
    (project / "vendor" / ".git").mkdir()
    _write(copy.path / "vendor" / "custom.py", "print('overwrite-repo')\n")
    clash_nested_git = await manager.merge_back(copy)
    assert clash_nested_git.status == "conflict" and "vendor/custom.py" in clash_nested_git.conflicts
    assert (project / "vendor" / "custom.py").read_text(encoding="utf-8") == "print('ok-v2')\n"
    _write(copy.path / "vendor" / "custom.py", "print('ok-v2')\n")

    # 4. If user edits a.txt between compute_copy_merge and apply_copy_changes, landing fails without clobbering.
    _write(copy.path / "a.txt", "from-agent\n")
    orig_compute = _copy_trees.compute_copy_merge

    def compute_then_user_saves(*args: Any, **kwargs: Any) -> dict[str, Any]:
        res = orig_compute(*args, **kwargs)
        _write(project / "a.txt", "user-newer-save\n")
        return res

    monkeypatch.setattr(_copy_trees, "compute_copy_merge", compute_then_user_saves)
    drifted = await manager.merge_back(copy)
    assert drifted.status == "failed" and "changed" in drifted.detail
    assert (project / "a.txt").read_text(encoding="utf-8") == "user-newer-save\n"

    await manager.remove(copy)


async def test_copy_binary_conflict_preserves_both_versions_and_cancel_waits_for_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat as stat_mod
    import threading

    project = tmp_path / "plain"
    project.mkdir(parents=True)
    (project / "img.bin").write_bytes(b"\x00\x01base")
    _write(project / "a.txt", "one\ntwo\n")

    manager = WorktreeManager()
    copy = await manager.create(project, tmp_path / "copies" / "bin1")

    # Binary conflict: preparing conflicts must keep worktree's binary in copy AND save both versions.
    (project / "img.bin").write_bytes(b"\x00\x02project")
    (copy.path / "img.bin").write_bytes(b"\x00\x03worktree")
    clash = await manager.merge_back(copy)
    assert clash.status == "conflict" and "img.bin" in clash.conflicts

    # Simulate mid-preparation failure -> copy stays intact and retry works.
    orig_copyfile = shutil.copyfile
    fail_once = {"done": False}

    def flaky_copyfile(src: str, dst: str, *args: Any, **kwargs: Any) -> Any:
        if not fail_once["done"] and ".nekopower-" in str(dst) and str(dst).endswith(".tmp"):
            fail_once["done"] = True
            raise OSError("simulated ENOSPC")
        return orig_copyfile(src, dst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", flaky_copyfile)
    with pytest.raises(OSError, match="simulated ENOSPC"):
        await manager.prepare_conflicts(copy, clash)
    assert (copy.path / "img.bin").read_bytes() == b"\x00\x03worktree"

    # Retry succeeds and preserves worktree bytes plus conflict-version metadata.
    prepared = await manager.prepare_conflicts(copy, clash)
    assert (prepared.path / "img.bin").read_bytes() == b"\x00\x03worktree"
    versions_file = _copy_trees.copy_meta_dir(prepared.path) / "conflicts" / clash.merged_tree / "versions.json"
    assert versions_file.is_file()
    versions = json.loads(versions_file.read_text(encoding="utf-8"))
    assert versions["img.bin"]["project"]["sha256"] != versions["img.bin"]["worktree"]["sha256"]

    # Untouched binary conflict must remain blocked until explicitly resolved (never silently overwrite project).
    still_blocked = await manager.merge_back(prepared)
    assert still_blocked.status == "conflict" and "img.bin" in still_blocked.conflicts
    assert (project / "img.bin").read_bytes() == b"\x00\x02project"
    assert await manager.has_changes(prepared) is True

    # Explicitly choosing the worktree version clears the unresolved state and lands cleanly.
    await manager.resolve_conflict(prepared, "img.bin", choose="worktree")
    resolved = await manager.merge_back(prepared)
    assert resolved.status == "landed"
    assert (project / "img.bin").read_bytes() == b"\x00\x03worktree"

    # Cancellation during apply_copy_changes must wait for worker exit BEFORE _restore starts.
    _write(prepared.path / "a.txt", "updated-a\n")
    events: list[str] = []
    entered_apply = threading.Event()
    orig_apply = _copy_trees.apply_copy_changes
    orig_restore = worktrees._restore

    def slow_apply(*args: Any, **kwargs: Any) -> None:
        import time

        entered_apply.set()
        cancel_ev = kwargs.get("cancel_event")
        if cancel_ev is not None:
            cancel_ev.wait(5.0)
        # Simulate in-flight I/O continuing briefly after cancellation was requested.
        time.sleep(0.25)
        events.append("apply_exit")
        orig_apply(*args, **kwargs)

    def traced_restore(*args: Any, **kwargs: Any) -> Any:
        events.append("restore_start")
        return orig_restore(*args, **kwargs)

    monkeypatch.setattr(_copy_trees, "apply_copy_changes", slow_apply)
    monkeypatch.setattr(worktrees, "_restore", traced_restore)
    task = asyncio.create_task(manager.merge_back(prepared))
    await asyncio.to_thread(entered_apply.wait, 5.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["apply_exit", "restore_start"]

    # Non-regular file (FIFO) is skipped by scan_copy_directory without opening it.
    fifo_dir = tmp_path / "fifo_proj"
    _write(fifo_dir / "pipe.fifo", "placeholder")
    orig_lstat = os.lstat

    class _FakeStat:
        def __init__(self, real: Any) -> None:
            self.st_mode = stat_mod.S_IFIFO | 0o600
            self.st_size = 0
            self.st_dev = real.st_dev
            self.st_ino = real.st_ino

    def fake_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
        real = orig_lstat(p, *args, **kwargs)
        if str(p).endswith("pipe.fifo"):
            return _FakeStat(real)
        return real

    monkeypatch.setattr(os, "lstat", fake_lstat)
    fifo_scan = _copy_trees.scan_copy_directory(fifo_dir, dependency_dirs=(), max_file_bytes=1024, hash_files=True)
    assert "pipe.fifo" in fifo_scan.skipped and "pipe.fifo" not in fifo_scan.files

    await manager.remove(prepared)


async def test_tree_work_copy_cleanup_checks_identity_and_branch_conflict_keeps_target(tmp_path: Path) -> None:
    # 1. TreeWork._remove_what_is_left refuses to delete a replacement directory with mismatched identity/token.
    project = tmp_path / "plain_gone"
    _write(project / "a.txt", "hello\n")
    host = make_host(tmp_path / "data1", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        wt_path = host.paths.worktree_dir("copyid1")
        handle = await host.task_agents.worktrees.create(project, wt_path)
        await host.ledger.add_tree(
            id=handle.id,
            project="Plain",
            project_dir=str(project),
            repo_root="",
            path=str(handle.path),
            workdir=str(handle.workdir),
            token=handle.token,
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        # Replace the copy directory with an unrelated user directory and remove project dir.
        _copy_trees.remove_tree_safe(handle.path)
        _write(handle.path / "user_important.txt", "do not delete\n")
        shutil.rmtree(project)
        row = await host.ledger.get_tree(handle.id)
        assert row is not None
        removed = await host.task_agents._remove_what_is_left(row)
        assert removed is None
        assert (handle.path / "user_important.txt").read_text(encoding="utf-8") == "do not delete\n"
    finally:
        await host.shutdown()

    # 2. Explicit branch landing conflict must NOT auto-wake the agent into WorkingFiles landing.
    repo = _make_repo(tmp_path / "repo_br")
    host2 = make_host(tmp_path / "data2", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        wt_path2 = host2.paths.worktree_dir("brclash1")
        handle2 = await host2.task_agents.worktrees.create(repo, wt_path2)
        _write(handle2.path / "a.txt", "from-wt-1\nline2\nline3\nline4\nline5\n")
        first = await host2.task_agents.worktrees.merge_back(handle2, BranchCommit(branch="feat/clash", message="v1"))
        assert first.status == "landed"
        # Advance feat/clash externally on line 1.
        ext = tmp_path / "ext_clash"
        _git(repo, "worktree", "add", "-q", str(ext), "feat/clash")
        _write(ext / "a.txt", "from-branch-2\nline2\nline3\nline4\nline5\n")
        _git(ext, "add", "a.txt")
        _git(ext, "commit", "-q", "--no-gpg-sign", "-m", "branch edit")
        _git(repo, "worktree", "remove", "--force", str(ext))

        _write(handle2.path / "a.txt", "from-wt-2\nline2\nline3\nline4\nline5\n")
        opened = await host2.open_session("Lan", name="Demo", workdir=str(repo))
        session_id = opened["session_id"]
        comm, _ = await host2.ledger.create(
            lanlan_name="Lan", title="edit", dispatch_text="edit", user_text="edit",
            source="task_agent", route="task_agent", session_id=session_id,
        )
        await host2.ledger.transition(comm.id, "working", reason="start")
        await host2.ledger.transition(comm.id, "blocked", reason="held")
        await host2.ledger.add_tree(
            id=handle2.id,
            commission_id=comm.id,
            session_id=session_id,
            project="Demo",
            project_dir=str(repo),
            repo_root=str(handle2.repo_root),
            path=str(handle2.path),
            workdir=str(handle2.workdir),
            token=handle2.token,
            state="unlanded",
            reason="conflict",
            lanlan_name="Lan",
        )
        orig_project_a = (repo / "a.txt").read_text(encoding="utf-8")
        answer = await host2.land_worktree(handle2.id, landing=BranchCommit(branch="feat/clash", message="v2"))
        assert answer["status"] == "conflict" and answer["resolving"] is False
        assert "a.txt" in answer["conflicts"]
        assert (await host2.ledger.get_tree(handle2.id)).state == "unlanded"
        assert "<<<<<<<" in (handle2.path / "a.txt").read_text(encoding="utf-8")

        # Retrying while markers are still present stays conflicted without mutating project files.
        still_conflicted = await host2.land_worktree(handle2.id, landing=BranchCommit(branch="feat/clash", message="v2"))
        assert still_conflicted["status"] == "conflict" and still_conflicted["resolving"] is False

        # Editing the file to a third merged result and retrying the same explicit target lands cleanly.
        _write(handle2.path / "a.txt", "merged-both\nline2\nline3\nline4\nline5\n")
        resolved = await host2.land_worktree(handle2.id, landing=BranchCommit(branch="feat/clash", message="v2 resolved"))
        assert resolved["status"] == "landed", resolved
        assert resolved["branch"] == "feat/clash"
        assert _git(repo, "show", "feat/clash:a.txt") == "merged-both\nline2\nline3\nline4\nline5\n"
        assert (repo / "a.txt").read_text(encoding="utf-8") == orig_project_a
    finally:
        await host2.shutdown()


async def test_current_state_pr_delivery_strips_uncommitted_and_untracked_user_files(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    _write(repo / "config.py", "SETTING = 'clean'\n")
    _git(repo, "add", "config.py")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "add config")
    real_head = _git(repo, "rev-parse", "HEAD").strip()

    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main")

    # User has uncommitted local edit + untracked private note in the project before delegating.
    _write(repo / "config.py", "SETTING = 'local-secret'\n")
    _write(repo / "notes.txt", "private local notes\n")

    manager = WorktreeManager()
    wt = await manager.create(repo, tmp_path / "wt" / "dirty_pr")

    # Agent only creates feature.py (does not touch config.py or notes.txt).
    _write(wt.path / "feature.py", "def run():\n    return 42\n")
    created: list[PRRequest] = []

    async def fake_pr(req: PRRequest) -> PRInfo:
        created.append(req)
        return PRInfo(url="https://github.com/org/repo/pull/55", number=55)

    res = await manager.merge_back(
        wt,
        PullRequest(branch="feat/clean-pr", remote="origin", base_branch="main", title="Add feature", create_pr=fake_pr),
    )
    assert res.status == "landed" and res.pr_number == 55 and len(created) == 1
    # Commit parent must be the real HEAD commit — never the synthetic `nekopower: worktree start` snapshot.
    assert _git(repo, "rev-parse", f"{res.commit}^").strip() == real_head
    subjects = _git(repo, "log", "--format=%s", f"{real_head}..feat/clean-pr").splitlines()
    assert subjects == ["Add feature"]
    # Pushed branch must NOT contain user's uncommitted config edit or untracked notes.txt.
    assert _git(bare, "show", "refs/heads/feat/clean-pr:config.py") == "SETTING = 'clean'\n"
    assert _git(bare, "show", "refs/heads/feat/clean-pr:feature.py") == "def run():\n    return 42\n"
    tree_files = set(_git(bare, "ls-tree", "-r", "--name-only", "refs/heads/feat/clean-pr").splitlines())
    assert "notes.txt" not in tree_files

    # A second edit on the same worktree also lands cleanly without leaking user files.
    _write(wt.path / "feature.py", "def run():\n    return 99\n")
    res2 = await manager.merge_back(
        wt,
        PullRequest(branch="feat/clean-pr", remote="origin", base_branch="main", title="Add feature", create_pr=fake_pr),
    )
    assert res2.status == "landed" and res2.pr_number == 55
    assert _git(bare, "show", "refs/heads/feat/clean-pr:config.py") == "SETTING = 'clean'\n"
    assert _git(bare, "show", "refs/heads/feat/clean-pr:feature.py") == "def run():\n    return 99\n"
    assert "notes.txt" not in set(_git(bare, "ls-tree", "-r", "--name-only", "refs/heads/feat/clean-pr").splitlines())

    # If the agent also edits the dirty file `config.py`, branch delivery conflicts instead of leaking user edits.
    wt2 = await manager.create(repo, tmp_path / "wt" / "dirty_conflict")
    _write(wt2.path / "config.py", "SETTING = 'agent-edit'\n")
    clash = await manager.merge_back(wt2, BranchCommit(branch="feat/dirty-clash", message="edit config"))
    assert clash.status == "conflict" and "config.py" in clash.conflicts
    assert clash.current == real_head
    assert _git(repo, "show-ref", "--heads", "feat/dirty-clash", check=False) == ""

    await manager.remove(wt)
    await manager.remove(wt2)


async def test_copy_oversized_new_file_kept_pending_pruned_and_compute_cancel_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    project = tmp_path / "plain_big"
    _write(project / "unchanged1.txt", "same-content-one\n")
    _write(project / "unchanged2.txt", "same-content-two\n")
    _write(project / "shared.txt", "base-line\n")
    monkeypatch.setattr(settings, "WORKTREE_UNTRACKED_MAX_BYTES", 64)

    manager = WorktreeManager()
    copy = await manager.create(project, tmp_path / "copies" / "oversize1")

    # 1. Oversized file created in copy is skipped at land, and has_changes MUST stay True afterwards.
    _write(copy.path / "small.txt", "ok\n")
    _write(copy.path / "huge.bin", "Z" * 200)
    landed = await manager.merge_back(copy)
    assert landed.status == "landed" and "huge.bin" in landed.skipped
    assert (project / "small.txt").read_text(encoding="utf-8") == "ok\n"
    assert not (project / "huge.bin").exists()
    assert await manager.has_changes(copy) is True
    again = await manager.merge_back(copy)
    assert again.status == "unchanged" and "huge.bin" in again.skipped
    assert await manager.has_changes(copy) is True
    (copy.path / "huge.bin").unlink()
    assert await manager.has_changes(copy) is False

    # 2. Repeated conflict attempts prune stale pending snapshots and do not duplicate baseline blobs.
    _write(project / "shared.txt", "project-edit\n")
    _write(copy.path / "shared.txt", "agent-edit\n")
    clash1 = await manager.merge_back(copy)
    clash2 = await manager.merge_back(copy)
    clash3 = await manager.merge_back(copy)
    assert clash1.status == "conflict" and clash2.status == "conflict" and clash3.status == "conflict"
    pending_root = _copy_trees.copy_meta_dir(copy.path) / "pending"
    pending_dirs = [p for p in pending_root.iterdir() if p.is_dir() and not p.name.startswith("prep-bak-")]
    assert len(pending_dirs) == 1 and pending_dirs[0].name == clash3.merged_tree
    pending_blobs = {p.name for p in (pending_dirs[0] / "blobs").iterdir() if p.is_file()}
    unchanged_sha = _copy_trees._hash_file(str(project / "unchanged1.txt"))
    assert unchanged_sha not in pending_blobs
    # Preparing conflicts still works cleanly using baseline blobs for unchanged files.
    prepared = await manager.prepare_conflicts(copy, clash3)
    assert (prepared.path / "unchanged1.txt").read_text(encoding="utf-8") == "same-content-one\n"
    assert "<<<<<<<" in (prepared.path / "shared.txt").read_text(encoding="utf-8")

    # 3. Cancelling merge_back during compute_copy_merge waits for the worker to exit before releasing _copy_lock.
    _write(prepared.path / "shared.txt", "resolved\n")
    events: list[str] = []
    entered = threading.Event()
    orig_compute = _copy_trees.compute_copy_merge

    def slow_compute(*args: Any, **kwargs: Any) -> dict[str, Any]:
        entered.set()
        cancel_ev = kwargs.get("cancel_event")
        if cancel_ev is not None:
            cancel_ev.wait(5.0)
        time.sleep(0.2)
        events.append("compute_exit")
        return orig_compute(*args, **kwargs)

    monkeypatch.setattr(_copy_trees, "compute_copy_merge", slow_compute)
    task = asyncio.create_task(manager.merge_back(prepared))
    await asyncio.to_thread(entered.wait, 5.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    events.append("after_cancel")
    assert events == ["compute_exit", "after_cancel"]

    await manager.remove(prepared)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git >= 2.38 required")
async def test_discard_git_worktree_after_deleting_dotgit_on_large_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Deleting `.git` on a large project (> WORKTREE_COPY_MAX_FILES) must still allow discarding its git worktree.
    repo = _make_repo(tmp_path / "large_repo")
    for idx in range(5):
        _write(repo / f"f{idx}.txt", f"file {idx}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "add files")

    host = make_host(tmp_path / "data_large", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        wt_path = host.paths.worktree_dir("largegit1")
        handle = await host.task_agents.worktrees.create(repo, wt_path)
        await host.ledger.add_tree(
            id=handle.id,
            project="Large",
            project_dir=str(repo),
            repo_root=str(handle.repo_root),
            path=str(handle.path),
            workdir=str(handle.workdir),
            token=handle.token,
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        # Simulate user removing `.git` on a project larger than copy limits.
        monkeypatch.setattr(settings, "WORKTREE_COPY_MAX_FILES", 2)
        _copy_trees.remove_tree_safe(repo / ".git")
        probed = await host.task_agents.worktrees.probe(repo)
        assert probed.reason == worktrees.DIRECTORY_TOO_LARGE
        row = await host.ledger.get_tree(handle.id)
        assert row is not None
        assert await host.task_agents._repository_gone(row) is True
        discarded = await host.discard_worktree(handle.id)
        assert discarded["removed"] is True
        assert not wt_path.exists()
    finally:
        await host.shutdown()


async def test_restart_copy_kind_and_linked_deps_recovery(tmp_path: Path) -> None:
    # After restart (empty _tree_handles), _tree_kind_and_links still detects copy kind and linked deps without Git.
    plain = tmp_path / "plain_restart"
    _write(plain / "app.txt", "hi\n")
    _write(plain / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")
    host2 = make_host(tmp_path / "data_restart", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        copy_path = host2.paths.worktree_dir("copyrestart1")
        handle2 = await host2.task_agents.worktrees.create(plain, copy_path)
        await host2.ledger.add_tree(
            id=handle2.id,
            project="Plain",
            project_dir=str(plain),
            repo_root="",
            path=str(handle2.path),
            workdir=str(handle2.workdir),
            token=handle2.token,
            state="unlanded",
            reason="restart",
            lanlan_name="Lan",
        )
        host2.task_agents._tree_handles.clear()
        row2 = await host2.ledger.get_tree(handle2.id)
        assert row2 is not None
        kind, linked = await host2.task_agents._tree_kind_and_links(row2)
        assert kind == "copy" and "node_modules" in linked
    finally:
        await host2.shutdown()


async def test_codex_findings_copy_link_prepare_unreadable_scan_commit_point_and_remote_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    # 1. Replacing a directory in a copy with a link/junction must refuse prepare_conflicts without writing outside.
    project = tmp_path / "plain_link"
    outside = tmp_path / "outside_target"
    _write(project / "dir" / "a.txt", "base\n")
    _write(outside / "a.txt", "outside-keep\n")
    manager = WorktreeManager()
    copy = await manager.create(project, tmp_path / "copies" / "linkprep1")
    shutil.rmtree(copy.path / "dir")
    _copy_trees.make_dir_link(outside, copy.path / "dir")
    _write(project / "dir" / "a.txt", "project-updated\n")
    clash = await manager.merge_back(copy)
    assert clash.status == "conflict" and "dir/a.txt" in clash.conflicts
    with pytest.raises(WorktreeError, match="directory link"):
        await manager.prepare_conflicts(copy, clash)
    assert (outside / "a.txt").read_text(encoding="utf-8") == "outside-keep\n"
    await manager.remove(copy)

    # 2. Unreadable directory during os.walk must abort copy scan/merge instead of deleting project files.
    project2 = tmp_path / "plain_unreadable"
    _write(project2 / "dir" / "keep.txt", "precious\n")
    copy2 = await manager.create(project2, tmp_path / "copies" / "unreadable1")
    orig_walk = os.walk

    def failing_walk(top: Any, *args: Any, onerror: Any = None, **kwargs: Any) -> Any:
        if os.path.normcase(os.path.abspath(str(top).removeprefix("\\\\?\\"))) == os.path.normcase(
            os.path.abspath(str(copy2.path))
        ):
            err = PermissionError(13, "Permission denied", str(copy2.path / "dir"))
            if onerror is not None:
                onerror(err)
            return iter(())
        return orig_walk(top, *args, onerror=onerror, **kwargs)

    monkeypatch.setattr(os, "walk", failing_walk)
    failed_merge = await manager.merge_back(copy2)
    assert failed_merge.status == "failed" and "reading directory failed" in failed_merge.detail
    assert (project2 / "dir" / "keep.txt").read_text(encoding="utf-8") == "precious\n"
    assert await manager.has_changes(copy2) is True
    monkeypatch.setattr(os, "walk", orig_walk)

    # 3. Cancelling merge_back while advance_copy_baseline runs keeps project files and baseline consistent.
    _write(copy2.path / "dir" / "keep.txt", "landed-v2\n")
    entered_adv = threading.Event()
    release_adv = threading.Event()
    orig_advance = _copy_trees.advance_copy_baseline

    def slow_advance(*args: Any, **kwargs: Any) -> None:
        entered_adv.set()
        release_adv.wait(5.0)
        orig_advance(*args, **kwargs)

    monkeypatch.setattr(_copy_trees, "advance_copy_baseline", slow_advance)
    land_task = asyncio.create_task(manager.merge_back(copy2))
    try:
        assert await asyncio.to_thread(entered_adv.wait, 5.0)
        land_task.cancel()
        release_adv.set()
        with pytest.raises(asyncio.CancelledError):
            await land_task
    finally:
        release_adv.set()
        if not land_task.done():
            land_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await land_task
        monkeypatch.setattr(_copy_trees, "advance_copy_baseline", orig_advance)
    assert (project2 / "dir" / "keep.txt").read_text(encoding="utf-8") == "landed-v2\n"
    assert await manager.has_changes(copy2) is False
    await manager.remove(copy2)

    # 4. When an owned branch advanced locally with the same edit as the worktree, BranchCommit(remote=...) still pushes.
    local, bare, _other = _make_repo_with_remote(tmp_path / "codex_push")
    wt = await manager.create(local, tmp_path / "wt" / "push_same", RemoteDefaultBranch(fetch=False))
    _write(wt.path / "a.txt", "v1\nline2\nline3\nline4\nline5\n")
    first = await manager.merge_back(wt, BranchCommit(branch="feat/sync", remote="origin", message="v1"))
    assert first.status == "landed" and first.commit

    # Advance feat/sync locally (without pushing) with v2, and make the identical v2 edit in the worktree.
    ext = tmp_path / "ext_sync"
    _git(local, "worktree", "add", "-q", str(ext), "feat/sync")
    _write(ext / "a.txt", "v2\nline2\nline3\nline4\nline5\n")
    _git(ext, "add", "a.txt")
    _git(ext, "commit", "-q", "--no-gpg-sign", "-m", "local v2")
    local_v2 = _git(ext, "rev-parse", "HEAD").strip()
    _git(local, "worktree", "remove", "--force", str(ext))

    _write(wt.path / "a.txt", "v2\nline2\nline3\nline4\nline5\n")
    second = await manager.merge_back(wt, BranchCommit(branch="feat/sync", remote="origin", message="v2"))
    assert second.status == "landed" and second.commit == local_v2
    assert _git(bare, "rev-parse", "refs/heads/feat/sync").strip() == local_v2
    assert await manager.has_changes(wt) is False
    await manager.remove(wt)


async def test_coderabbit_hardening_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = WorktreeManager()

    # 1. Replacing a baseline directory `docs/a.txt` with a regular file `docs` lands cleanly.
    proj_dir = tmp_path / "dir_to_file"
    _write(proj_dir / "docs" / "a.txt", "old doc\n")
    cp = await manager.create(proj_dir, tmp_path / "copies" / "d2f1")
    shutil.rmtree(cp.path / "docs")
    _write(cp.path / "docs", "now a plain file\n")
    landed = await manager.merge_back(cp)
    assert landed.status == "landed", landed.detail
    assert (proj_dir / "docs").is_file() and (proj_dir / "docs").read_text(encoding="utf-8") == "now a plain file\n"
    await manager.remove(cp)

    # 2. Stale copy handle from project A must be rejected when path was reused for project B.
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    _write(proj_a / "same.txt", "shared\n")
    _write(proj_b / "same.txt", "shared\n")
    shared_path = tmp_path / "copies" / "reused1"
    handle_a = await manager.create(proj_a, shared_path)
    await manager.remove(handle_a)
    handle_b = await manager.create(proj_b, shared_path)
    _write(handle_b.path / "from_b.txt", "secret B\n")
    stale_land = await manager.merge_back(handle_a)
    assert stale_land.status == "failed"
    assert not (proj_a / "from_b.txt").exists()
    await manager.remove(handle_b)

    # 3. unlink_dependencies refuses to remove a link through a linked parent directory.
    outside_parent = tmp_path / "moved_sub"
    outside_dep = tmp_path / "real_dep"
    outside_parent.mkdir()
    outside_dep.mkdir()
    _copy_trees.make_dir_link(outside_dep, outside_parent / "node_modules")
    fake_wt = tmp_path / "fake_wt"
    fake_wt.mkdir()
    _copy_trees.make_dir_link(outside_parent, fake_wt / "sub")
    assert _copy_trees.unlink_dependencies(fake_wt, ["sub/node_modules"]) == []
    assert _copy_trees.is_dir_link(outside_parent / "node_modules")

    # 4. _store_blob_file rejects mismatched content hash and deletes temp file.
    src_file = tmp_path / "blob_src.txt"
    _write(src_file, "actual-v2\n")
    blobs_dir = tmp_path / "blobs"
    with pytest.raises(OSError, match="changed while storing blob"):
        _copy_trees._store_blob_file(src_file, "0" * 64, blobs_dir)
    assert not (blobs_dir / ("0" * 64)).exists()
    assert list(blobs_dir.glob("*.tmp")) == []

    # 5. _create_copy refuses an existing regular file at target without deleting it.
    race_target = tmp_path / "copies" / "occupied_file"
    _write(race_target, "keep this file\n")
    with pytest.raises(WorktreeError):
        await manager.create(proj_a, race_target)
    assert race_target.is_file() and race_target.read_text(encoding="utf-8") == "keep this file\n"

    # 6. Diff budget caps quadratic work on huge files and embeds whole-file conflict markers in O(N).
    monkeypatch.setattr(_copy_trees, "_MAX_DIFF_LINES", 20)
    big_base = b"dup\n" * 30
    big_curr = b"dup\n" * 29 + b"curr\n"
    big_wt = b"dup\n" * 29 + b"wt\n"
    assert _copy_trees.line_diff_counts(big_base, big_wt) == (None, None)
    merged_big, clashed_big = _copy_trees.merge3_bytes(big_base, big_curr, big_wt)
    assert clashed_big is True and merged_big is not None
    assert b"<<<<<<< project\n" in merged_big and b">>>>>>> worktree\n" in merged_big
    assert big_curr in merged_big and big_wt in merged_big

    # 7. Atomic note writes preserve prior content on replace failure; failed copy into an existing
    # empty target without birth time still cleans up partial files.
    note_dir = tmp_path / "atomic_note"
    note_dir.mkdir()
    note_file = note_dir / "note.json"
    _copy_trees._atomic_write_json(note_file, {"branch": "feat/owned"})
    orig_replace = os.replace

    def fail_replace(src: Any, dst: Any) -> None:
        if str(dst).endswith("note.json"):
            raise OSError("simulated replace failure")
        orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        _copy_trees._atomic_write_json(note_file, {"branch": "feat/corrupt"})
    monkeypatch.setattr(os, "replace", orig_replace)
    assert json.loads(note_file.read_text(encoding="utf-8")) == {"branch": "feat/owned"}
    assert list(note_dir.glob("*.tmp")) == []

    empty_target = tmp_path / "copies" / "empty_no_birth"
    empty_target.mkdir(parents=True)
    monkeypatch.setattr(worktrees, "_directory_identity", lambda _p: None)
    orig_pop = _copy_trees.populate_copy

    def fail_mid_copy(src: Path, dst: Path, *args: Any, **kwargs: Any) -> Any:
        _write(dst / "partial.txt", "leftover\n")
        raise OSError("simulated mid-copy failure")

    monkeypatch.setattr(_copy_trees, "populate_copy", fail_mid_copy)
    with pytest.raises(OSError, match="simulated mid-copy failure"):
        await manager.create(proj_a, empty_target)
    monkeypatch.setattr(_copy_trees, "populate_copy", orig_pop)
    assert empty_target.is_dir() and list(empty_target.iterdir()) == []


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_coderabbit_git_hardening_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = WorktreeManager()

    # 1. pushurl default branch protection, PR default base from pushurl, multi-pushurl rejection,
    # pending PR durability across both exceptions and cancellation, and strict has_pending_delivery errors.
    local, bare_fetch, _other = _make_repo_with_remote(tmp_path / "cr_pushurl", default_branch="main")
    bare_push = tmp_path / "cr_push_target.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare_push))
    _git(local, "push", "-q", str(bare_push), "HEAD:refs/heads/develop")
    _git(local, "remote", "set-url", "--push", "origin", str(bare_push))

    wt_pu = await manager.create(local, tmp_path / "wt" / "pu1", RemoteDefaultBranch(fetch=False))
    _write(wt_pu.path / "a.txt", "changed\nline2\nline3\nline4\nline5\n")
    blocked = await manager.merge_back(wt_pu, BranchCommit(branch="develop", remote="origin", message="nope"))
    assert blocked.status == "failed" and "protected default branch" in blocked.detail

    # Omitting base_branch when pushurl differs from fetch URL uses the push target's default branch (`develop`).
    seen_bases: list[str] = []

    async def capture_pr_base(req: PRRequest) -> PRInfo:
        seen_bases.append(req.base_branch)
        return PRInfo(url="https://github.com/org/push-repo/pull/12", number=12)

    pr_push_default = await manager.merge_back(
        wt_pu, PullRequest(title="Push default base", branch="feat/push-base", remote="origin", create_pr=capture_pr_base)
    )
    assert pr_push_default.status == "landed" and seen_bases == ["develop"]

    # Explicit base_branch overrides push target default branch.
    _write(wt_pu.path / "a.txt", "changed-v2\nline2\nline3\nline4\nline5\n")
    pr_explicit_base = await manager.merge_back(
        wt_pu,
        PullRequest(
            title="Explicit base",
            branch="feat/push-base",
            remote="origin",
            base_branch="release",
            create_pr=capture_pr_base,
        ),
    )
    assert pr_explicit_base.status == "landed" and seen_bases == ["develop", "release"]

    # Multiple push URLs configured -> refused before touching refs.
    _git(local, "remote", "set-url", "--add", "--push", "origin", str(bare_fetch))
    multi = await manager.merge_back(wt_pu, BranchCommit(branch="feat/multi", remote="origin", message="nope"))
    assert multi.status == "failed" and "multiple push URLs" in multi.detail

    # Restore single push URL; cancellation OR failure during PR creation leaves has_pending_delivery=True.
    _git(local, "config", "--unset-all", "remote.origin.pushurl")
    wt_pr = await manager.create(local, tmp_path / "wt" / "pu2", RemoteDefaultBranch(fetch=False))
    _write(wt_pr.path / "a.txt", "retry-pr\nline2\nline3\nline4\nline5\n")

    pr_started = asyncio.Event()

    async def hang_pr(_req: PRRequest) -> PRInfo:
        pr_started.set()
        await asyncio.sleep(60)
        return PRInfo(url="never", number=0)

    pr_task = asyncio.create_task(
        manager.merge_back(
            wt_pr, PullRequest(title="Cancelled PR", branch="feat/retry-pr", remote="origin", base_branch="main", create_pr=hang_pr)
        )
    )
    wait_started = asyncio.create_task(pr_started.wait())
    try:
        await asyncio.wait({pr_task, wait_started}, timeout=30.0, return_when=asyncio.FIRST_COMPLETED)
        assert pr_started.is_set(), (
            f"create_pr never started; pr_task done={pr_task.done()} result={pr_task.result() if pr_task.done() else None}"
        )
        pr_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pr_task
    finally:
        for task in (wait_started, pr_task):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    assert await manager.has_pending_delivery(wt_pr) is True

    async def fail_pr(_req: PRRequest) -> PRInfo:
        raise RuntimeError("transient API outage")

    failed_pr = await manager.merge_back(
        wt_pr, PullRequest(title="Retryable PR", branch="feat/retry-pr", remote="origin", base_branch="main", create_pr=fail_pr)
    )
    assert failed_pr.status == "failed" and "creating the pull request failed" in failed_pr.detail
    assert await manager.has_pending_delivery(wt_pr) is True

    # has_pending_delivery must propagate git/read errors so cleanup stays fail-closed.
    orig_git = manager._git

    async def fail_rev_parse(cwd: Path, *args: str, **kwargs: Any) -> Any:
        if "--git-common-dir" in args:
            raise GitError(list(args), 1, b"simulated git failure")
        return await orig_git(cwd, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(manager, "_git", fail_rev_parse)
        with pytest.raises(GitError):
            await manager.has_pending_delivery(wt_pr)

    # Orphan reconcile must keep a clean worktree that still has pr_pending=True.
    rec_pending = await manager.reconcile(local, tmp_path / "wt", known=[wt_pu.id])
    assert wt_pr.path in rec_pending.kept and wt_pr.id not in rec_pending.removed

    async def ok_pr(_req: PRRequest) -> PRInfo:
        return PRInfo(url="https://github.com/org/repo/pull/77", number=77)

    ok_res = await manager.merge_back(
        wt_pr, PullRequest(title="Retryable PR", branch="feat/retry-pr", remote="origin", base_branch="main", create_pr=ok_pr)
    )
    assert ok_res.status == "landed" and ok_res.pr_number == 77
    assert await manager.has_pending_delivery(wt_pr) is False
    await manager.remove(wt_pu)
    await manager.remove(wt_pr)


async def test_coderabbit_and_greptile_copy_followup_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-git copy recovery, diff budget, alignment, xattr, and claim-race tests (independent of git)."""
    from nekopower.host.tree_work import _has_markers

    manager = WorktreeManager()

    # 1. Small-file alignment is preserved (full SequenceMatcher runs when within pair-work budget).
    merged_small, clashed_small = _copy_trees.merge3_bytes(b"A\nB\nA\n", b"B\nA\nA\n", b"A\nX\nA\n")
    assert clashed_small is False and merged_small == b"X\nA\nA\n"

    # 2. Diff budget short-circuits BEFORE calling SequenceMatcher on both repeated lines and
    # pairwise-swapped unique lines, embedding whole-file conflict markers in O(N).
    rep_base = b"top-0\n" + b"dup\n" * 6000 + b"bot-0\n"
    rep_curr = b"top-c\n" + b"dup\n" * 6000 + b"bot-c\n"
    rep_wt = b"top-w\n" + b"dup\n" * 6000 + b"bot-w\n"
    uniq_lines = [f"line-{i}\n".encode() for i in range(8000)]
    swap_base = b"".join(uniq_lines)
    swap_curr = b"".join(uniq_lines[i ^ 1] for i in range(8000))
    swap_wt = b"".join(reversed(uniq_lines))

    def forbid_matcher(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("SequenceMatcher must not be called when diff budget is exceeded")

    with monkeypatch.context() as mp:
        mp.setattr(difflib, "SequenceMatcher", forbid_matcher)
        assert _copy_trees.line_diff_counts(rep_base, rep_wt) == (None, None)
        merged_rep, clashed_rep = _copy_trees.merge3_bytes(rep_base, rep_curr, rep_wt)
        assert _copy_trees.line_diff_counts(swap_base, swap_curr) == (None, None)
        merged_swap, clashed_swap = _copy_trees.merge3_bytes(swap_base, swap_curr, swap_wt)
    assert clashed_rep is True and merged_rep is not None
    assert b"<<<<<<< project\n" in merged_rep and b">>>>>>> worktree\n" in merged_rep
    assert clashed_swap is True and merged_swap is not None
    assert b"<<<<<<< project\n" in merged_swap and b">>>>>>> worktree\n" in merged_swap
    marker_file = tmp_path / "budget_markers.txt"
    marker_file.write_bytes(merged_rep)
    assert _has_markers(marker_file) is True

    # 3. Baseline inconsistency (meta.start != base_manifest.digest) rejects clean merges safely.
    proj_inc = tmp_path / "inc_proj"
    _write(proj_inc / "a.txt", "v1\n")
    cp_inc = await manager.create(proj_inc, tmp_path / "copies" / "inc1")
    meta_inc_file = _copy_trees.copy_meta_dir(cp_inc.path) / "meta.json"
    meta_inc = json.loads(meta_inc_file.read_text(encoding="utf-8"))
    meta_inc["start"] = "0" * 64
    _copy_trees._atomic_write_json(meta_inc_file, meta_inc)
    inc_res = await manager.merge_back(cp_inc)
    assert inc_res.status == "failed" and "inconsistent" in inc_res.detail
    await manager.remove(cp_inc)

    # 4. Pre-mutation marker failure leaves copy untouched; triple-fault rollback failure still blocks landing.
    proj_rb = tmp_path / "rb_proj"
    _write(proj_rb / "a.txt", "base\n")
    cp_rb = await manager.create(proj_rb, tmp_path / "copies" / "rb1")
    _write(cp_rb.path / "a.txt", "worktree-edit\n")
    _write(proj_rb / "a.txt", "project-edit\n")
    clash_rb = await manager.merge_back(cp_rb)
    assert clash_rb.status == "conflict"
    orig_awb = _copy_trees._atomic_write_bytes

    def fail_pre_marker(path: Path, data: bytes) -> None:
        if path.name == "rollback_incomplete.json":
            raise OSError("disk refused pre-mutation marker")
        orig_awb(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", fail_pre_marker)
        with pytest.raises(OSError, match="disk refused pre-mutation marker"):
            await manager.prepare_conflicts(cp_rb, clash_rb)
    assert (cp_rb.path / "a.txt").read_text(encoding="utf-8") == "worktree-edit\n"

    # Now fail meta.json write, base_manifest restore, AND rollback marker rewrite (triple fault):
    # the pre-mutation marker already on disk must still block subsequent merges and prepares.
    base_writes = {"count": 0}
    marker_writes = {"count": 0}

    def fail_triple_fault(path: Path, data: bytes) -> None:
        if path.name == "meta.json":
            raise OSError("simulated meta write failure")
        if path.name == "base_manifest.json":
            base_writes["count"] += 1
            if base_writes["count"] >= 2:
                raise OSError("simulated base restore failure")
        if path.name == "rollback_incomplete.json":
            marker_writes["count"] += 1
            if marker_writes["count"] >= 2:
                raise OSError("simulated marker rewrite failure")
        orig_awb(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", fail_triple_fault)
        with pytest.raises(OSError, match="simulated meta write failure"):
            await manager.prepare_conflicts(cp_rb, clash_rb)
    pending_root = _copy_trees.copy_meta_dir(cp_rb.path) / "pending"
    bak_dirs = [p for p in pending_root.iterdir() if p.name.startswith("prep-bak-")]
    assert len(bak_dirs) == 1
    assert (bak_dirs[0] / "old_base_manifest.json").is_file()
    assert (bak_dirs[0] / "old_meta.json").is_file()
    marker_payload = json.loads((bak_dirs[0] / "rollback_incomplete.json").read_text(encoding="utf-8"))
    assert isinstance(marker_payload.get("entries"), list) and any(e["rel"] == "a.txt" for e in marker_payload["entries"])
    blocked_land = await manager.merge_back(cp_rb)
    assert blocked_land.status == "failed" and "incomplete rollback" in blocked_land.detail
    with pytest.raises(WorktreeError, match="incomplete rollback"):
        await manager.prepare_conflicts(cp_rb, clash_rb)
    await manager.remove(cp_rb)

    # A failed backup-dir removal after a clean prepare_conflicts still unlinks the marker first,
    # so the healthy copy is not falsely blocked on subsequent merge_back.
    proj_clean = tmp_path / "clean_bak_proj"
    _write(proj_clean / "a.txt", "base\n")
    cp_clean = await manager.create(proj_clean, tmp_path / "copies" / "cb1")
    _write(cp_clean.path / "a.txt", "wt-line\n")
    _write(proj_clean / "a.txt", "proj-line\n")
    clash_clean = await manager.merge_back(cp_clean)
    assert clash_clean.status == "conflict"
    orig_rm = _copy_trees.remove_tree_safe

    def fail_prep_bak_rm(path: Path | str) -> None:
        if "prep-bak-" in Path(path).name:
            raise OSError("simulated locked backup file")
        orig_rm(path)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "remove_tree_safe", fail_prep_bak_rm)
        await manager.prepare_conflicts(cp_clean, clash_clean)
    _write(cp_clean.path / "a.txt", "resolved\n")
    after_locked_rm = await manager.merge_back(cp_clean)
    assert after_locked_rm.status == "landed", after_locked_rm.detail
    await manager.remove(cp_clean)

    # 5. xattr read OSError returns "unknown" (preserving copy + metadata), while ENODATA returns "theirs".
    proj_xa = tmp_path / "xa_proj"
    _write(proj_xa / "a.txt", "v1\n")
    cp_xa = await manager.create(proj_xa, tmp_path / "copies" / "xa1")
    meta_xa_file = _copy_trees.copy_meta_dir(cp_xa.path) / "meta.json"
    meta_xa = json.loads(meta_xa_file.read_text(encoding="utf-8"))
    meta_xa.pop("identity", None)
    meta_xa["xattr"] = True
    _copy_trees._atomic_write_json(meta_xa_file, meta_xa)
    with monkeypatch.context() as mp:
        mp.setattr(worktrees, "_directory_identity", lambda _p: None)

        def fail_getxattr(*_args: Any, **_kwargs: Any) -> bytes:
            raise OSError(errno.EIO, "transient xattr error")

        mp.setattr(os, "getxattr", fail_getxattr, raising=False)
        assert _copy_trees.copy_matches_identity(cp_xa.path, meta_xa, None) == "unknown"
        with pytest.raises(WorktreeError):
            await manager.remove(cp_xa)
        assert cp_xa.path.is_dir() and meta_xa_file.is_file()

        enodata = getattr(errno, "ENODATA", None) or getattr(errno, "ENOATTR", None)
        if enodata is not None:
            def missing_getxattr(*_args: Any, **_kwargs: Any) -> bytes:
                raise OSError(enodata, "no attribute")

            mp.setattr(os, "getxattr", missing_getxattr, raising=False)
            assert _copy_trees.copy_matches_identity(cp_xa.path, meta_xa, None) == "theirs"
    _copy_trees.remove_tree_safe(cp_xa.path)
    _copy_trees.remove_tree_safe(_copy_trees.copy_meta_dir(cp_xa.path))

    # 6. Claim-time file race, post-claim target swap, and cancel during claim cleanup.
    proj_rc = tmp_path / "rc_proj"
    _write(proj_rc / "a.txt", "v1\n")
    race_file_target = tmp_path / "copies" / "claim_race_file"
    orig_claim = worktrees._claim_directory

    def race_create_file(path: Path) -> bool:
        if path == race_file_target:
            _write(path, "raced regular file\n")
            return False
        return orig_claim(path)

    with monkeypatch.context() as mp:
        mp.setattr(worktrees, "_claim_directory", race_create_file)
        with pytest.raises(WorktreeError, match="not an empty directory"):
            await manager.create(proj_rc, race_file_target)
    assert race_file_target.is_file() and race_file_target.read_text(encoding="utf-8") == "raced regular file\n"

    swap_target = tmp_path / "copies" / "new_target_swapped"
    orig_pop = _copy_trees.populate_copy

    def swap_during_populate(src: Path, dst: Path, *args: Any, **kwargs: Any) -> Any:
        if dst == swap_target:
            moved = tmp_path / "copies" / "moved_aside_orig"
            dst.rename(moved)
            dst.mkdir()
            _write(dst / "foreign.txt", "do not delete\n")
            raise OSError("simulated populate failure after swap")
        return orig_pop(src, dst, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "populate_copy", swap_during_populate)
        with pytest.raises(OSError, match="simulated populate failure after swap"):
            await manager.create(proj_rc, swap_target)
    assert (swap_target / "foreign.txt").read_text(encoding="utf-8") == "do not delete\n"

    # 7. Two-phase prepare_conflicts rollback restores file `docs` replaced by `docs/a.txt`.
    proj_fd = tmp_path / "file_to_dir_rb"
    _write(proj_fd / "docs", "orig-docs\n")
    _write(proj_fd / "clash.txt", "base\n")
    cp_fd = await manager.create(proj_fd, tmp_path / "copies" / "fd_rb1")
    _write(cp_fd.path / "clash.txt", "wt-clash\n")
    (proj_fd / "docs").unlink()
    _write(proj_fd / "docs" / "a.txt", "nested-doc\n")
    _write(proj_fd / "clash.txt", "proj-clash\n")
    clash_fd = await manager.merge_back(cp_fd)
    assert clash_fd.status == "conflict"

    def fail_meta_only(path: Path, data: bytes) -> None:
        if path.name == "meta.json":
            raise OSError("simulated meta write failure for file-to-dir rollback")
        orig_awb(path, data)

    def make_fail_meta_once(msg: str) -> Any:
        failed = {"done": False}

        def _hook(path: Path, data: bytes) -> None:
            if path.name == "meta.json" and not failed["done"]:
                failed["done"] = True
                raise OSError(msg)
            orig_awb(path, data)

        return _hook

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", make_fail_meta_once("simulated meta write failure for file-to-dir rollback"))
        with pytest.raises(OSError, match="simulated meta write failure for file-to-dir rollback"):
            await manager.prepare_conflicts(cp_fd, clash_fd)
    assert (cp_fd.path / "docs").is_file() and (cp_fd.path / "docs").read_text(encoding="utf-8") == "orig-docs\n"
    assert (cp_fd.path / "clash.txt").read_text(encoding="utf-8") == "wt-clash\n"
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(cp_fd.path))
    await manager.remove(cp_fd)

    # 7b. Reverse replacement: nested dir `docs/sub/a.txt` replaced by regular file `docs` prunes
    # emptied subdirs so prepare_conflicts succeeds, rolls back cleanly if meta.json fails, and
    # never deletes unmerged contents if a subdirectory is non-empty.
    proj_df = tmp_path / "dir_to_file_rb"
    _write(proj_df / "docs" / "sub" / "a.txt", "nested-orig\n")
    _write(proj_df / "clash.txt", "base\n")
    cp_df = await manager.create(proj_df, tmp_path / "copies" / "df_rb1")
    _write(cp_df.path / "clash.txt", "wt-clash\n")
    shutil.rmtree(proj_df / "docs")
    _write(proj_df / "docs", "project-file-docs\n")
    _write(proj_df / "clash.txt", "proj-clash\n")
    clash_df = await manager.merge_back(cp_df)
    assert clash_df.status == "conflict"

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", make_fail_meta_once("simulated meta write failure for dir-to-file rollback"))
        with pytest.raises(OSError, match="simulated meta write failure for dir-to-file rollback"):
            await manager.prepare_conflicts(cp_df, clash_df)
    assert (cp_df.path / "docs").is_dir()
    assert (cp_df.path / "docs" / "sub" / "a.txt").read_text(encoding="utf-8") == "nested-orig\n"
    assert (cp_df.path / "clash.txt").read_text(encoding="utf-8") == "wt-clash\n"
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(cp_df.path))

    # Without fault injection, empty `docs/sub` is pruned so `docs` can become a regular file cleanly.
    await manager.prepare_conflicts(cp_df, clash_df)
    assert (cp_df.path / "docs").is_file()
    assert (cp_df.path / "docs").read_text(encoding="utf-8") == "project-file-docs\n"
    await manager.remove(cp_df)

    # Unmerged (skipped oversized) content inside `docs/sub/` blocks replacing `docs` with a file
    # and survives rollback untouched alongside restored `docs/sub/a.txt`.
    proj_df_keep = tmp_path / "dir_to_file_keep"
    _write(proj_df_keep / "docs" / "sub" / "a.txt", "nested-keep\n")
    _write(proj_df_keep / "clash.txt", "base\n")
    with monkeypatch.context() as mp:
        mp.setattr(settings, "WORKTREE_UNTRACKED_MAX_BYTES", 64)
        cp_df_keep = await manager.create(proj_df_keep, tmp_path / "copies" / "df_keep1")
        _write(cp_df_keep.path / "docs" / "sub" / "unmerged.bin", "Z" * 200)
        _write(cp_df_keep.path / "clash.txt", "wt-clash\n")
        shutil.rmtree(proj_df_keep / "docs")
        _write(proj_df_keep / "docs", "project-file-docs\n")
        _write(proj_df_keep / "clash.txt", "proj-clash\n")
        clash_df_keep = await manager.merge_back(cp_df_keep)
        assert clash_df_keep.status == "conflict"
        with pytest.raises(WorktreeError, match="preparing would overwrite skipped path in the working copy: docs"):
            await manager.prepare_conflicts(cp_df_keep, clash_df_keep)
    assert (cp_df_keep.path / "docs" / "sub" / "unmerged.bin").read_text(encoding="utf-8") == "Z" * 200
    assert (cp_df_keep.path / "docs" / "sub" / "a.txt").read_text(encoding="utf-8") == "nested-keep\n"
    await manager.remove(cp_df_keep)

    # 8. If advance_copy_baseline fails writing meta.json after project files landed, keeping
    # base_manifest.json (source="landed") lets compute_copy_merge self-heal meta.start without
    # replaying the already-landed edit over a user's subsequent undo.
    proj_adv = tmp_path / "adv_rb"
    _write(proj_adv / "a.txt", "v1\n")
    cp_adv = await manager.create(proj_adv, tmp_path / "copies" / "adv1")
    _write(cp_adv.path / "a.txt", "v2\n")
    orig_meta_start = _copy_trees.read_copy_meta(cp_adv.path)["start"]  # type: ignore[index]
    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", fail_meta_only)
        with pytest.raises(OSError, match="simulated meta write failure"):
            await manager.merge_back(cp_adv)
    # base_manifest stays at the landed digest (not rolled back to orig_meta_start).
    landed_digest = _copy_trees.read_base_manifest(cp_adv.path)["digest"]  # type: ignore[index]
    assert landed_digest != orig_meta_start
    assert _copy_trees.read_copy_meta(cp_adv.path)["start"] == orig_meta_start  # type: ignore[index]
    # User undoes a.txt back to v1 in project_dir; retry self-heals meta.start and preserves undo.
    _write(proj_adv / "a.txt", "v1\n")
    retry_adv = await manager.merge_back(cp_adv)
    assert retry_adv.status == "unchanged"
    assert (proj_adv / "a.txt").read_text(encoding="utf-8") == "v1\n"
    assert _copy_trees.read_copy_meta(cp_adv.path)["start"] == landed_digest  # type: ignore[index]
    # A genuinely new edit in the copy still lands cleanly afterwards (detecting conflict with undo).
    _write(cp_adv.path / "a.txt", "v3\n")
    clash_after_undo = await manager.merge_back(cp_adv)
    assert clash_after_undo.status == "conflict" and "a.txt" in clash_after_undo.conflicts
    await manager.remove(cp_adv)

    # 9. Turning a baseline directory into a nested Git repository in the working copy skips it
    # instead of deleting the project's existing files (on clean landing, no-op landing, and conflict prep).
    proj_ng = tmp_path / "nested_git_copy"
    _write(proj_ng / "sub" / "keep.txt", "keep-in-project\n")
    _write(proj_ng / "other.txt", "base\n")
    cp_ng = await manager.create(proj_ng, tmp_path / "copies" / "ng1")
    (cp_ng.path / "sub" / ".git").mkdir()
    # No other edits: must be unchanged (never delete project/sub/keep.txt) and report sub/ skipped.
    noop_ng = await manager.merge_back(cp_ng)
    assert noop_ng.status == "unchanged" and "sub/" in noop_ng.skipped
    assert (proj_ng / "sub" / "keep.txt").read_text(encoding="utf-8") == "keep-in-project\n"
    # Unrelated conflict on other.txt: prepare_conflicts must succeed without overwriting copy/sub/.git,
    # and resolving other.txt must land without deleting project/sub/keep.txt.
    _write(cp_ng.path / "other.txt", "wt-other\n")
    _write(proj_ng / "other.txt", "proj-other\n")
    clash_ng = await manager.merge_back(cp_ng)
    assert clash_ng.status == "conflict" and clash_ng.conflicts == ("other.txt",) and "sub/" in clash_ng.skipped
    await manager.prepare_conflicts(cp_ng, clash_ng)
    assert (cp_ng.path / "sub" / ".git").is_dir()
    _write(cp_ng.path / "other.txt", "resolved-other\n")
    landed_ng = await manager.merge_back(cp_ng)
    assert landed_ng.status == "landed" and "sub/" in landed_ng.skipped
    assert (proj_ng / "other.txt").read_text(encoding="utf-8") == "resolved-other\n"
    assert (proj_ng / "sub" / "keep.txt").read_text(encoding="utf-8") == "keep-in-project\n"
    await manager.remove(cp_ng)

    # 10. Non-execute POSIX permission preservation helper + stale conflict snapshot rejection +
    # pre-staged landing_intent blocking replay after base_manifest failure + _remove_copy preserving
    # recovery data when meta.json is corrupt/unreadable.
    assert _copy_trees._merged_file_mode(0o600, 0o644) == 0o600
    assert _copy_trees._merged_file_mode(0o600, 0o755) == 0o700
    assert _copy_trees._merged_file_mode(0o750, 0o644) == 0o640
    assert _copy_trees._merged_file_mode(None, 0o644) == 0o644
    if sys.platform != "win32":
        proj_perm = tmp_path / "perm_proj"
        _write(proj_perm / "secret.txt", "v1\n")
        os.chmod(proj_perm / "secret.txt", 0o644)
        cp_perm = await manager.create(proj_perm, tmp_path / "copies" / "perm1")
        os.chmod(proj_perm / "secret.txt", 0o600)
        _write(cp_perm.path / "secret.txt", "v2\n")
        land_perm = await manager.merge_back(cp_perm)
        assert land_perm.status == "landed", land_perm.detail
        assert (os.lstat(proj_perm / "secret.txt").st_mode & 0o777) == 0o600
        await manager.remove(cp_perm)

    # Stale conflict snapshot must be rejected when base_manifest already advanced even if meta.start lagged.
    proj_stale = tmp_path / "stale_conflict_proj"
    _write(proj_stale / "a.txt", "base\n")
    cp_stale = await manager.create(proj_stale, tmp_path / "copies" / "stale1")
    _write(cp_stale.path / "a.txt", "W\n")
    _write(proj_stale / "a.txt", "P\n")
    old_clash = await manager.merge_back(cp_stale)
    assert old_clash.status == "conflict"
    # User sets project to W; merge_back advances base_manifest.json, fails on meta.json.
    _write(proj_stale / "a.txt", "W\n")
    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", fail_meta_only)
        stale_fail = await manager.merge_back(cp_stale)
    assert stale_fail.status == "failed" and "simulated meta write failure" in stale_fail.detail
    with pytest.raises(WorktreeError, match="landed or was prepared"):
        await manager.prepare_conflicts(cp_stale, old_clash)
    assert (cp_stale.path / "a.txt").read_text(encoding="utf-8") == "W\n"
    await manager.remove(cp_stale)

    # If base_manifest.json write fails after project files landed, pre-staged landing_intent.json
    # blocks retrying from replaying stale diffs over a user's subsequent undo.
    proj_intent = tmp_path / "intent_block_proj"
    _write(proj_intent / "a.txt", "v1\n")
    cp_intent = await manager.create(proj_intent, tmp_path / "copies" / "intent1")
    _write(cp_intent.path / "a.txt", "v2\n")

    def fail_base_manifest(path: Path, data: bytes) -> None:
        if path.name == "base_manifest.json":
            raise OSError("simulated base_manifest write failure")
        orig_awb(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_bytes", fail_base_manifest)
        with pytest.raises(OSError, match="simulated base_manifest write failure"):
            await manager.merge_back(cp_intent)
    assert (proj_intent / "a.txt").read_text(encoding="utf-8") == "v2\n"
    _write(proj_intent / "a.txt", "v1\n")
    blocked_intent = await manager.merge_back(cp_intent)
    assert blocked_intent.status == "failed" and "unfinalized landing" in blocked_intent.detail
    assert (proj_intent / "a.txt").read_text(encoding="utf-8") == "v1\n"
    await manager.remove(cp_intent)

    # _remove_copy must preserve copy and recovery metadata when meta.json is corrupt or unreadable.
    proj_rm = tmp_path / "rm_corrupt_proj"
    _write(proj_rm / "a.txt", "v1\n")
    cp_rm = await manager.create(proj_rm, tmp_path / "copies" / "rm_corrupt1")
    rm_meta_dir = _copy_trees.copy_meta_dir(cp_rm.path)
    rm_meta_file = rm_meta_dir / "meta.json"
    saved_meta_bytes = rm_meta_file.read_bytes()
    rm_meta_file.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(WorktreeError, match="reading working-copy metadata"):
        await manager.remove(cp_rm)
    assert cp_rm.path.is_dir() and (rm_meta_dir / "base_manifest.json").is_file()
    rm_meta_file.write_bytes(saved_meta_bytes)
    await manager.remove(cp_rm)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_staged_dep_link_force_unstaged_on_branch_landing(tmp_path: Path) -> None:
    """Staged dependency link differing from HEAD and disk must be force-unstaged and excluded from branch commits."""
    manager = WorktreeManager()
    repo = _make_repo(tmp_path / "dep_stage_repo")
    _write(repo / ".gitignore", "node_modules/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "ignore node_modules")
    _write(repo / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")
    wt = await manager.create(repo, tmp_path / "wt" / "dep1", link_dependencies=True)
    assert wt.linked_dependencies == ("node_modules",)
    # Replace link with a real file and land on a branch so start tracks `node_modules`.
    _copy_trees.remove_dir_link(wt.path / "node_modules")
    _write(wt.path / "node_modules", "placeholder\n")
    _git(wt.path, "add", "-f", "node_modules")
    first_land = await manager.merge_back(wt, BranchCommit(branch="feat/dep-keep", message="track file"))
    assert first_land.status == "landed", first_land.detail
    # Stage a different regular-file content (differs from HEAD), then replace disk entry with active link
    # (differs from both staged and HEAD) so `git rm --cached` requires `--force` on the scratch index.
    _write(wt.path / "node_modules", "staged-differs-from-head\n")
    _git(wt.path, "add", "-f", "node_modules")
    (wt.path / "node_modules").unlink()
    _copy_trees.make_dir_link(repo / "node_modules", wt.path / "node_modules")
    _write(wt.path / "a.txt", "updated-after-link\nline2\nline3\nline4\nline5\n")
    second_land = await manager.merge_back(wt, BranchCommit(branch="feat/dep-keep", message="edit without link"))
    assert second_land.status == "landed", second_land.detail
    assert second_land.commit
    tree_entries = _git(repo, "ls-tree", "-r", "--name-only", second_land.commit).splitlines()
    assert "node_modules" not in tree_entries
    await manager.remove(wt)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_delivery_note_intent_recovery_and_branch_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """First delivery failing on final note write still proves ownership on retry and clears old PRs on branch switch."""
    manager = WorktreeManager()
    local_nd, _bare_nd, _other_nd = _make_repo_with_remote(tmp_path / "nd_atomic")
    wt_first = await manager.create(local_nd, tmp_path / "wt" / "nd_first", RemoteDefaultBranch(fetch=False))
    _write(wt_first.path / "a.txt", "first-only\nline2\nline3\nline4\nline5\n")
    orig_replace = os.replace
    first_calls = {"n": 0}

    def fail_first_final_note(src: Any, dst: Any) -> None:
        if str(dst).endswith("nekopower-delivery.json"):
            first_calls["n"] += 1
            if first_calls["n"] == 2:
                raise OSError("simulated first final note write failure")
        orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_first_final_note)
        with pytest.raises(OSError, match="simulated first final note write failure"):
            await manager.merge_back(wt_first, BranchCommit(branch="feat/first-intent", message="initial"))
    # Direct retry with no further edits promotes pending intent to finalized delivery note,
    # so later edits still land even if the branch advances externally.
    direct_retry = await manager.merge_back(wt_first, BranchCommit(branch="feat/first-intent", message="initial-retry"))
    assert direct_retry.status in ("unchanged", "landed"), direct_retry.detail
    common_nd = Path(_git(local_nd, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    assert worktrees._noted_delivery(common_nd, wt_first.path, strict=True).get("branch") == "feat/first-intent"
    # Verify strict registration lookup propagates gitdir read OSError (fail-closed in has_pending_delivery).
    orig_read_text = Path.read_text

    def fail_gitdir_read(self_path: Path, *args: Any, **kwargs: Any) -> str:
        if self_path.name == "gitdir":
            raise PermissionError("simulated unreadable gitdir")
        return orig_read_text(self_path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", fail_gitdir_read)
        with pytest.raises(PermissionError, match="unreadable gitdir"):
            await manager.has_pending_delivery(wt_first)

    # Externally advance feat/first-intent and land a follow-up edit cleanly using finalized ownership.
    ext_adv = tmp_path / "ext_adv"
    _git(local_nd, "worktree", "add", "-q", str(ext_adv), "feat/first-intent")
    _write(ext_adv / "extra.txt", "branch-side\n")
    _git(ext_adv, "add", "extra.txt")
    _git(ext_adv, "commit", "-q", "--no-gpg-sign", "-m", "external advance")
    _git(local_nd, "worktree", "remove", "--force", str(ext_adv))
    _write(wt_first.path / "a.txt", "after-finalized-retry\nline2\nline3\nline4\nline5\n")
    follow_land = await manager.merge_back(wt_first, BranchCommit(branch="feat/first-intent", message="follow-up"))
    assert follow_land.status == "landed", follow_land.detail

    # If persisting pending_pr_delivery fails before calling create_pr on an already-pushed branch,
    # _land_as_pr must fail without invoking create_pr.
    pushed_first = await manager.merge_back(wt_first, BranchCommit(branch="feat/first-intent", remote="origin", message="push"))
    assert pushed_first.status == "landed", pushed_first.detail
    pr_called = {"flag": False}

    async def should_not_run(_req: PRRequest) -> PRInfo:
        pr_called["flag"] = True
        return PRInfo(url="https://github.com/org/repo/pull/99", number=99)

    def fail_pending_pr_replace(src: Any, dst: Any) -> None:
        if str(dst).endswith("nekopower-delivery.json"):
            raise OSError("simulated pending PR note failure")
        orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_pending_pr_replace)
        pr_fail_note = await manager.merge_back(
            wt_first,
            PullRequest(title="Fail pending write", branch="feat/first-intent", remote="origin", base_branch="main", create_pr=should_not_run),
        )
    assert pr_fail_note.status == "failed" and "recording pending pull request state failed" in pr_fail_note.detail
    assert pr_called["flag"] is False

    # Switching from branch A (which has a PR) to branch B with a failed final note write and then
    # locally retrying branch B must clear A's PR/push fields so a later PR on B opens a fresh PR for B.
    pr_a = await manager.merge_back(
        wt_first,
        PullRequest(
            title="PR A",
            branch="feat/first-intent",
            remote="origin",
            base_branch="main",
            create_pr=lambda _req: asyncio.sleep(0, result=PRInfo(url="https://github.com/org/repo/pull/10", number=10)),
        ),
    )
    assert pr_a.status == "landed" and pr_a.pr_number == 10
    _write(wt_first.path / "b_switch.txt", "for branch B\n")
    first_calls["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_first_final_note)
        with pytest.raises(OSError, match="simulated first final note write failure"):
            await manager.merge_back(wt_first, BranchCommit(branch="feat/branch-b", message="switch to B"))
    retry_b = await manager.merge_back(wt_first, BranchCommit(branch="feat/branch-b", message="retry B"))
    assert retry_b.status in ("unchanged", "landed"), retry_b.detail
    note_b = worktrees._noted_delivery(common_nd, wt_first.path, strict=True)
    assert note_b.get("branch") == "feat/branch-b"
    assert not note_b.get("pr_url") and note_b.get("pr_number") is None and note_b.get("prs") == {}
    assert note_b.get("pushed") is False
    seen_pr_b: list[str] = []

    async def create_pr_b(req: PRRequest) -> PRInfo:
        seen_pr_b.append(req.branch)
        return PRInfo(url="https://github.com/org/repo/pull/20", number=20)

    pr_b = await manager.merge_back(
        wt_first,
        PullRequest(title="PR B", branch="feat/branch-b", remote="origin", base_branch="main", create_pr=create_pr_b),
    )
    assert pr_b.status == "landed" and pr_b.pr_number == 20 and seen_pr_b == ["feat/branch-b"]
    await manager.remove(wt_first)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_delivery_note_mismatch_and_atomic_retry_preserves_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """External OID mismatch after failed note write is refused, while owned-branch note failures preserve ownership."""
    manager = WorktreeManager()
    local_nd, _bare_nd, _other_nd = _make_repo_with_remote(tmp_path / "nd_mismatch_atomic")
    orig_replace = os.replace
    first_calls = {"n": 0}

    def fail_first_final_note(src: Any, dst: Any) -> None:
        if str(dst).endswith("nekopower-delivery.json"):
            first_calls["n"] += 1
            if first_calls["n"] == 2:
                raise OSError("simulated first final note write failure")
        orig_replace(src, dst)

    # If branch OID changed externally after a failed first final note write, ownership is refused.
    wt_mismatch = await manager.create(local_nd, tmp_path / "wt" / "nd_mismatch", RemoteDefaultBranch(fetch=False))
    _write(wt_mismatch.path / "a.txt", "mismatch-edit\nline2\nline3\nline4\nline5\n")
    first_calls["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_first_final_note)
        with pytest.raises(OSError, match="simulated first final note write failure"):
            await manager.merge_back(wt_mismatch, BranchCommit(branch="feat/mismatch-intent", message="initial"))
    # Externally move feat/mismatch-intent to a different commit OID (HEAD of main).
    main_oid = _git(local_nd, "rev-parse", "refs/heads/main").strip()
    _git(local_nd, "update-ref", "refs/heads/feat/mismatch-intent", main_oid)
    _write(wt_mismatch.path / "a.txt", "mismatch-edit-2\nline2\nline3\nline4\nline5\n")
    refused = await manager.merge_back(wt_mismatch, BranchCommit(branch="feat/mismatch-intent", message="should fail"))
    assert refused.status == "failed" and "does not belong to this worktree" in refused.detail
    await manager.remove(wt_mismatch)

    # Failed _note_delivery writes on subsequent delivery preserve prior ownership note for retry.
    wt_nd = await manager.create(local_nd, tmp_path / "wt" / "nd1", RemoteDefaultBranch(fetch=False))
    _write(wt_nd.path / "a.txt", "first-edit\nline2\nline3\nline4\nline5\n")
    land1 = await manager.merge_back(wt_nd, BranchCommit(branch="feat/owned-atomic", message="first"))
    assert land1.status == "landed", land1.detail
    _write(wt_nd.path / "a.txt", "second-edit\nline2\nline3\nline4\nline5\n")
    fail_on_call = {"n": 0, "target": 1}

    def fail_delivery_note_nth(src: Any, dst: Any) -> None:
        if str(dst).endswith("nekopower-delivery.json"):
            fail_on_call["n"] += 1
            if fail_on_call["n"] == fail_on_call["target"]:
                raise OSError("simulated delivery note write failure")
        orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_delivery_note_nth)
        failed_intent = await manager.merge_back(wt_nd, BranchCommit(branch="feat/owned-atomic", message="second"))
        assert failed_intent.status == "failed" and "recording delivery intent failed" in failed_intent.detail
        # Now let the intent write succeed (#2) and fail the final write (#3); ownership via intent survives for retry.
        fail_on_call["target"] = 3
        with pytest.raises(OSError, match="simulated delivery note write failure"):
            await manager.merge_back(wt_nd, BranchCommit(branch="feat/owned-atomic", message="second"))
    # Direct retry advances start_ref and finalizes the delivery note cleanly.
    retry2 = await manager.merge_back(wt_nd, BranchCommit(branch="feat/owned-atomic", message="second-retry"))
    assert retry2.status in ("unchanged", "landed"), retry2.detail
    _write(wt_nd.path / "a.txt", "third-edit\nline2\nline3\nline4\nline5\n")
    land3 = await manager.merge_back(wt_nd, BranchCommit(branch="feat/owned-atomic", message="third-retry"))
    assert land3.status == "landed", land3.detail
    await manager.remove(wt_nd)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_coderabbit_and_greptile_pr_recovery_and_retargeting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR crash recovery (callback, gh CLI, find_pr), remote pushurl retargeting, and active-link _in_the_way."""
    manager = WorktreeManager()
    local_nd, _bare_nd, _other_nd = _make_repo_with_remote(tmp_path / "nd_pr_rec")
    orig_replace = os.replace

    # 1. If PR creation succeeds but writing the final delivery note fails, retrying recovers the
    # already-created PR without invoking PR creation a second time (both same-process callback
    # cache and cross-process recovery via gh pr list / find_pr).
    wt_pr_rec = await manager.create(local_nd, tmp_path / "wt" / "pr_rec1", RemoteDefaultBranch(fetch=False))
    _write(wt_pr_rec.path / "a.txt", "pr-recover-1\nline2\nline3\nline4\nline5\n")
    cb_create_calls = {"n": 0}

    async def create_once_cb(_req: PRRequest) -> PRInfo:
        cb_create_calls["n"] += 1
        return PRInfo(url="https://github.com/org/repo/pull/301", number=301)

    note_writes = {"n": 0}

    def fail_final_pr_note(src: Any, dst: Any) -> None:
        if str(dst).endswith("nekopower-delivery.json"):
            note_writes["n"] += 1
            # 1=pending_branch, 2=after push, 3=pending_pr_delivery, 4=final updated_delivery
            if note_writes["n"] == 4:
                raise OSError("simulated final PR note write failure")
        orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_final_pr_note)
        with pytest.raises(OSError, match="simulated final PR note write failure"):
            await manager.merge_back(
                wt_pr_rec,
                PullRequest(title="Recoverable PR", branch="feat/pr-rec-cb", remote="origin", base_branch="main", create_pr=create_once_cb),
            )
    assert cb_create_calls["n"] == 1
    assert await manager.has_pending_delivery(wt_pr_rec) is True
    # Same-process retry must recover PR #301 without calling create_once_cb again.
    rec_same = await manager.merge_back(
        wt_pr_rec,
        PullRequest(title="Recoverable PR", branch="feat/pr-rec-cb", remote="origin", base_branch="main", create_pr=create_once_cb),
    )
    assert rec_same.status == "landed" and rec_same.pr_number == 301 and cb_create_calls["n"] == 1
    assert await manager.has_pending_delivery(wt_pr_rec) is False
    await manager.remove(wt_pr_rec)

    # Cross-process recovery on the default gh CLI path (fresh WorktreeManager instance after crash):
    # gh pr list runs before gh pr create and recovers the existing PR without calling create twice.
    wt_pr_gh = await manager.create(local_nd, tmp_path / "wt" / "pr_rec_gh", RemoteDefaultBranch(fetch=False))
    _write(wt_pr_gh.path / "a.txt", "pr-recover-gh\nline2\nline3\nline4\nline5\n")
    gh_log = tmp_path / "gh_rec_calls.json"
    gh_shim_py = tmp_path / "fake_gh_rec.py"
    gh_shim_py.write_text(
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(gh_log)!r})\n"
        "calls = json.loads(log.read_text(encoding='utf-8')) if log.exists() else []\n"
        "argv = sys.argv[1:]\n"
        "calls.append(argv)\n"
        "log.write_text(json.dumps(calls), encoding='utf-8')\n"
        "if argv[:2] == ['pr', 'create']:\n"
        "    if sum(1 for c in calls if c[:2] == ['pr', 'create']) > 1:\n"
        "        sys.stderr.write('a pull request for branch already exists\\n')\n"
        "        sys.exit(1)\n"
        "    print('https://github.com/org/repo/pull/302')\n"
        "elif argv[:2] == ['pr', 'list']:\n"
        "    print(json.dumps([{'url': 'https://github.com/org/repo/pull/302', 'number': 302, 'headRefName': 'feat/pr-rec-gh', 'baseRefName': 'main', 'isCrossRepository': False}]))\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        gh_rec_bin = tmp_path / "fake_gh_rec.cmd"
        gh_rec_bin.write_text(f'@echo off\r\n"{sys.executable}" "{gh_shim_py}" %*\r\n', encoding="utf-8")
    else:
        gh_rec_bin = tmp_path / "fake_gh_rec.sh"
        gh_rec_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{gh_shim_py}" "$@"\n', encoding="utf-8")
        os.chmod(gh_rec_bin, 0o755)

    async def _fake_rec_selector(_self: Any, _root: Path, _remote: str) -> str:
        return "org/repo"

    note_writes["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(WorktreeManager, "_gh_repo_selector", _fake_rec_selector)
        mp.setattr(os, "replace", fail_final_pr_note)
        with pytest.raises(OSError, match="simulated final PR note write failure"):
            await manager.merge_back(
                wt_pr_gh,
                PullRequest(title="Recoverable GH PR", branch="feat/pr-rec-gh", remote="origin", base_branch="main", gh=str(gh_rec_bin)),
            )
    # Simulate process restart with a brand-new WorktreeManager (empty in-memory cache).
    fresh_manager = WorktreeManager()
    assert await fresh_manager.has_pending_delivery(wt_pr_gh) is True
    with monkeypatch.context() as mp:
        mp.setattr(WorktreeManager, "_gh_repo_selector", _fake_rec_selector)
        rec_gh = await fresh_manager.merge_back(
            wt_pr_gh,
            PullRequest(title="Recoverable GH PR", branch="feat/pr-rec-gh", remote="origin", base_branch="main", gh=str(gh_rec_bin)),
        )
    assert rec_gh.status == "landed", rec_gh.detail
    assert rec_gh.pr_number == 302 and rec_gh.pr_url == "https://github.com/org/repo/pull/302"
    assert await fresh_manager.has_pending_delivery(wt_pr_gh) is False
    recorded_calls = json.loads(gh_log.read_text(encoding="utf-8"))
    assert [c[:2] for c in recorded_calls] == [["pr", "create"], ["pr", "list"]]
    for call_argv in recorded_calls:
        repo_idx = call_argv.index("--repo")
        assert call_argv[repo_idx + 1] == "org/repo"
    await fresh_manager.remove(wt_pr_gh)

    # Cross-process recovery with custom create_pr + find_pr callback.
    wt_pr_find = await manager.create(local_nd, tmp_path / "wt" / "pr_rec_find", RemoteDefaultBranch(fetch=False))
    _write(wt_pr_find.path / "a.txt", "pr-recover-find\nline2\nline3\nline4\nline5\n")
    find_create_calls = {"create": 0, "find": 0}

    async def create_find_cb(_req: PRRequest) -> PRInfo:
        find_create_calls["create"] += 1
        return PRInfo(url="https://github.com/org/repo/pull/303", number=303)

    async def lookup_pr_cb(_req: PRRequest) -> PRInfo | None:
        find_create_calls["find"] += 1
        return PRInfo(url="https://github.com/org/repo/pull/303", number=303)

    note_writes["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", fail_final_pr_note)
        with pytest.raises(OSError, match="simulated final PR note write failure"):
            await manager.merge_back(
                wt_pr_find,
                PullRequest(
                    title="Recoverable Find PR",
                    branch="feat/pr-rec-find",
                    remote="origin",
                    base_branch="main",
                    create_pr=create_find_cb,
                    find_pr=lookup_pr_cb,
                ),
            )
    fresh_manager_2 = WorktreeManager()
    rec_find = await fresh_manager_2.merge_back(
        wt_pr_find,
        PullRequest(
            title="Recoverable Find PR",
            branch="feat/pr-rec-find",
            remote="origin",
            base_branch="main",
            create_pr=create_find_cb,
            find_pr=lookup_pr_cb,
        ),
    )
    assert rec_find.status == "landed" and rec_find.pr_number == 303
    assert find_create_calls == {"create": 1, "find": 1}
    await fresh_manager_2.remove(wt_pr_find)

    # 5. Remote pushurl retargeting & remote branch ownership:
    # Pushing to a remote where `feat/unowned` already exists (even as a fast-forward ancestor)
    # must be refused; retargeting origin's pushurl from Repo A to Repo B must push to Repo B and
    # open a fresh PR instead of returning Repo A's cached PR.
    local_rt, bare_a, _other_rt = _make_repo_with_remote(tmp_path / "retarget_test")
    bare_b = tmp_path / "retarget_test" / "bare_b.git"
    _git(tmp_path / "retarget_test", "clone", "--bare", "-q", str(bare_a), str(bare_b))
    # Pre-create `feat/unowned` on bare_a pointing to main (a fast-forward ancestor of new commits).
    main_rt_oid = _git(local_rt, "rev-parse", "refs/heads/main").strip()
    _git(bare_a, "update-ref", "refs/heads/feat/unowned", main_rt_oid)
    wt_unowned = await manager.create(local_rt, tmp_path / "wt" / "rt_unowned", RemoteDefaultBranch(fetch=False))
    _write(wt_unowned.path / "a.txt", "attempt-clobber\nline2\nline3\nline4\nline5\n")
    refused_remote = await manager.merge_back(
        wt_unowned, BranchCommit(branch="feat/unowned", remote="origin", message="should refuse")
    )
    assert refused_remote.status == "failed" and "does not belong to this worktree" in refused_remote.detail
    assert _git(bare_a, "rev-parse", "refs/heads/feat/unowned").strip() == main_rt_oid
    await manager.remove(wt_unowned)

    wt_rt = await manager.create(local_rt, tmp_path / "wt" / "rt_retarget", RemoteDefaultBranch(fetch=False))
    _write(wt_rt.path / "a.txt", "deliver-to-a-then-b\nline2\nline3\nline4\nline5\n")
    rt_prs: list[str] = []

    async def make_rt_pr(req: PRRequest) -> PRInfo:
        idx = len(rt_prs) + 1
        url = f"https://github.com/org/repo-{idx}/pull/{idx}"
        rt_prs.append(url)
        return PRInfo(url=url, number=idx)

    pr_on_a = await manager.merge_back(
        wt_rt, PullRequest(title="PR A", branch="feat/retarget", remote="origin", base_branch="main", create_pr=make_rt_pr)
    )
    assert pr_on_a.status == "landed" and pr_on_a.pr_number == 1
    assert _git(bare_a, "rev-parse", "refs/heads/feat/retarget").strip() == pr_on_a.commit
    # Retarget origin's pushurl to bare_b with no new file changes: must push to bare_b and open PR #2.
    _git(local_rt, "remote", "set-url", "--push", "origin", str(bare_b))
    pr_on_b = await manager.merge_back(
        wt_rt, PullRequest(title="PR B", branch="feat/retarget", remote="origin", base_branch="main", create_pr=make_rt_pr)
    )
    assert pr_on_b.status == "landed", pr_on_b.detail
    assert pr_on_b.pr_number == 2 and len(rt_prs) == 2
    assert _git(bare_b, "rev-parse", "refs/heads/feat/retarget").strip() == pr_on_a.commit
    await manager.remove(wt_rt)

    # 6. _in_the_way must ignore paths under active dependency links without touching disk,
    # while still blocking once a link is replaced with a real directory.
    wt_inway_root = tmp_path / "inway_proj"
    wt_inway_copy = tmp_path / "inway_wt"
    _write(wt_inway_root / "vendor" / "config.json", "{}\n")
    wt_inway_copy.mkdir()
    _copy_trees.make_dir_link(wt_inway_root / "vendor", wt_inway_copy / "vendor")
    assert worktrees._in_the_way(wt_inway_copy, ["vendor/config.json"], set(), set(), {"vendor"}) == []
    _copy_trees.remove_dir_link(wt_inway_copy / "vendor")
    _write(wt_inway_copy / "vendor" / "config.json", '{"real": true}\n')
    assert worktrees._in_the_way(wt_inway_copy, ["vendor/config.json"], set(), set(), set()) == ["vendor/config.json"]


async def test_round14_greptile_followup_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify execute-bit preservation, stage-cancel intent cleanup, and existing-branch push-intent recovery."""
    # 1. _merged_file_mode preserves existing execute bits when owner-execute did not change.
    assert _copy_trees._merged_file_mode(0o744, 0o755) == 0o744
    assert _copy_trees._merged_file_mode(0o740, 0o755) == 0o740
    assert _copy_trees._merged_file_mode(0o700, 0o755) == 0o700
    assert _copy_trees._merged_file_mode(0o744, 0o644) == 0o644
    assert _copy_trees._merged_file_mode(0o640, 0o755) == 0o750
    assert _copy_trees._merged_file_mode(0o600, 0o755) == 0o700

    # 2. Cancelling _land_copy during stage_copy_landing clears landing_intent.json so later merges work.
    proj = tmp_path / "stage_cancel_proj"
    _write(proj / "app.txt", "base\n")
    mgr = WorktreeManager()
    wt_copy = await mgr.create(proj, tmp_path / "copies" / "sc1")
    _write(wt_copy.path / "app.txt", "updated\n")
    orig_stage = _copy_trees.stage_copy_landing
    staging_started = asyncio.Event()
    allow_stage_finish = threading.Event()
    loop = asyncio.get_running_loop()

    def slow_stage(copy_path: Path, result_scan: Any) -> dict[str, Any]:
        result = orig_stage(copy_path, result_scan)
        loop.call_soon_threadsafe(staging_started.set)
        allow_stage_finish.wait(timeout=10.0)
        return result

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "stage_copy_landing", slow_stage)
        merge_task = asyncio.create_task(mgr.merge_back(wt_copy))
        try:
            await _reached(staging_started, merge_task, "the copy being staged for landing")
            merge_task.cancel()
            allow_stage_finish.set()
            with pytest.raises(asyncio.CancelledError):
                await merge_task
        finally:
            allow_stage_finish.set()
            if not merge_task.done():
                merge_task.cancel()
            await asyncio.gather(merge_task, return_exceptions=True)
    assert (proj / "app.txt").read_text(encoding="utf-8") == "base\n"
    assert _copy_trees._read_landing_intent(_copy_trees.copy_meta_dir(wt_copy.path)) is None
    retried = await mgr.merge_back(wt_copy)
    assert retried.status == "landed", retried.detail
    assert (proj / "app.txt").read_text(encoding="utf-8") == "updated\n"
    await mgr.remove(wt_copy)

    # 3. Pushing an existing local branch persists push intent before git push so retrying after a
    # post-push delivery-note failure recovers ownership instead of rejecting the remote branch.
    if not REAL_GIT_TOO_OLD:
        local, bare, _other = _make_repo_with_remote(tmp_path / "existing_push_intent")
        wt = await mgr.create(local, tmp_path / "wt" / "epi1", RemoteDefaultBranch(fetch=False))
        _write(wt.path / "a.txt", "local-first\nline2\nline3\nline4\nline5\n")
        local_land = await mgr.merge_back(wt, BranchCommit(branch="feat/local-then-push", message="local only"))
        assert local_land.status == "landed" and local_land.commit

        orig_replace = os.replace
        note_writes = {"n": 0}

        def fail_second_note(src: Any, dst: Any) -> None:
            if str(dst).endswith("nekopower-delivery.json"):
                note_writes["n"] += 1
                # 1 = intent_delivery before git push, 2 = updated_delivery after git push
                if note_writes["n"] == 2:
                    raise OSError("simulated post-push note write failure")
            orig_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(os, "replace", fail_second_note)
            with pytest.raises(OSError, match="simulated post-push note write failure"):
                await mgr.merge_back(
                    wt, BranchCommit(branch="feat/local-then-push", remote="origin", message="push existing")
                )
        assert _git(bare, "rev-parse", "refs/heads/feat/local-then-push").strip() == local_land.commit
        recovered = await mgr.merge_back(
            wt, BranchCommit(branch="feat/local-then-push", remote="origin", message="push existing retry")
        )
        assert recovered.status == "landed", recovered.detail
        assert recovered.commit == local_land.commit
        await mgr.remove(wt)


async def test_round14_coderabbit_followup_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify skipped-baseline retention, missing-blob fail-closed, open() lock recheck, reconcile intent guard, port-aware push_target, and non-empty meta_dir preservation."""
    mgr = WorktreeManager()

    # 1. Skipped path in copy retains its old baseline entry & blob across landing so later
    # re-inclusion does not resurrect a file deleted in the project, while new files still land.
    proj_skip = tmp_path / "skip_retain_proj"
    _write(proj_skip / "sub" / "a.txt", "original-a\n")
    _write(proj_skip / "other.txt", "v1\n")
    wt_skip = await mgr.create(proj_skip, tmp_path / "copies" / "skip_ret")
    _write(wt_skip.path / "sub" / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write(wt_skip.path / "other.txt", "v2\n")
    first_skip_land = await mgr.merge_back(wt_skip)
    assert first_skip_land.status == "landed", first_skip_land.detail
    assert (proj_skip / "sub" / "a.txt").read_text(encoding="utf-8") == "original-a\n"
    retained_base = _copy_trees.read_base_manifest(wt_skip.path)
    assert retained_base is not None and "sub/a.txt" in retained_base["files"]
    # User deletes sub/a.txt in project; copy removes nested .git (leaving sub/a.txt untouched) and adds sub/new.txt.
    (proj_skip / "sub" / "a.txt").unlink()
    shutil.rmtree(wt_skip.path / "sub" / ".git")
    _write(wt_skip.path / "sub" / "new.txt", "brand-new\n")
    second_skip_land = await mgr.merge_back(wt_skip)
    assert second_skip_land.status == "landed", second_skip_land.detail
    assert not (proj_skip / "sub" / "a.txt").exists()
    assert (proj_skip / "sub" / "new.txt").read_text(encoding="utf-8") == "brand-new\n"
    await mgr.remove(wt_skip)

    # 2. If a newly added file in the copy vanishes before stage_copy_landing stores its blob,
    # landing fails closed BEFORE writing project_dir or landing_intent.json.
    proj_blob = tmp_path / "missing_blob_proj"
    _write(proj_blob / "base.txt", "hello\n")
    wt_blob = await mgr.create(proj_blob, tmp_path / "copies" / "blob_vanish")
    _write(wt_blob.path / "fresh.txt", "only-in-copy\n")
    orig_stage = _copy_trees.stage_copy_landing

    def vanish_before_stage(copy_path: Path, new_scan: Any) -> None:
        (copy_path / "fresh.txt").unlink()
        orig_stage(copy_path, new_scan)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "stage_copy_landing", vanish_before_stage)
        vanished = await mgr.merge_back(wt_blob)
    assert vanished.status == "failed" and "vanished" in vanished.detail
    assert not (proj_blob / "fresh.txt").exists()
    assert _copy_trees._read_landing_intent(_copy_trees.copy_meta_dir(wt_blob.path)) is None
    await mgr.remove(wt_blob)

    # 3. open() re-validates copy metadata's project_dir and id under the copy lock.
    proj_a = tmp_path / "open_a"
    proj_b = tmp_path / "open_b"
    _write(proj_a / "x.txt", "a\n")
    _write(proj_b / "x.txt", "b\n")
    wt_a = await mgr.create(proj_a, tmp_path / "copies" / "reused_slot")
    orig_read_meta = _copy_trees.read_copy_meta
    read_calls = {"n": 0}

    def swapped_under_lock(copy_path: Path, *, strict: bool = False) -> dict[str, Any] | None:
        meta = orig_read_meta(copy_path, strict=strict)
        read_calls["n"] += 1
        if meta is not None and read_calls["n"] == 2:
            return {**meta, "project_dir": str(proj_b.resolve()), "token": "other-project-token"}
        return meta

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "read_copy_meta", swapped_under_lock)
        with pytest.raises(WorktreeError, match="not a working copy"):
            await mgr.open(proj_a, wt_a.path)
    await mgr.remove(wt_a)

    # 4. Unfinalized landing_intent.json makes copy_has_changes return True so orphan reconcile keeps it,
    # while a finalized landed manifest matching the intent digest allows cleanup.
    proj_rec = tmp_path / "reconcile_intent_proj"
    _write(proj_rec / "f.txt", "v1\n")
    copies_base = tmp_path / "reconcile_intent_copies"
    wt_rec = await mgr.create(proj_rec, copies_base / "orphan1")
    meta_dir_rec = _copy_trees.copy_meta_dir(wt_rec.path)
    intent_path = meta_dir_rec / "pending" / "landing_intent.json"
    intent_path.parent.mkdir(parents=True, exist_ok=True)
    intent_path.write_text(json.dumps({"status": "applying", "digest": "unfinalized-digest"}), encoding="utf-8")
    assert await mgr.has_changes(wt_rec) is True
    kept_report = await mgr.reconcile(proj_rec, copies_base, known=())
    assert wt_rec.path in kept_report.kept and wt_rec.path.is_dir() and intent_path.exists()
    # Once base_manifest.json is marked source="landed" with the same digest, reconcile can remove it.
    base_data = _copy_trees.read_base_manifest(wt_rec.path)
    assert base_data is not None
    base_data["source"] = "landed"
    (meta_dir_rec / "base_manifest.json").write_text(json.dumps(base_data), encoding="utf-8")
    intent_path.write_text(json.dumps({"status": "applying", "digest": base_data["digest"]}), encoding="utf-8")
    assert await mgr.has_changes(wt_rec) is False
    cleaned_report = await mgr.reconcile(proj_rec, copies_base, known=())
    assert wt_rec.id in cleaned_report.removed and not wt_rec.path.exists()

    # 5. _normalize_push_target preserves explicit non-default ports while keeping gh selector untouched.
    t_2222 = WorktreeManager._normalize_push_target("ssh://git@forge.example:2222/team/repo.git", "origin")
    t_2223 = WorktreeManager._normalize_push_target("ssh://git@forge.example:2223/team/repo.git", "origin")
    assert t_2222 != t_2223
    assert WorktreeManager._normalize_push_target("https://github.com/Org/Repo.git", "origin") == (
        WorktreeManager._normalize_push_target("git@github.com:org/repo.git", "origin")
    )
    assert WorktreeManager._github_repo_from_remote_url("ssh://git@forge.example:2222/team/repo.git") == (
        "forge.example/team/repo"
    )

    # 6. Missing meta.json refuses to remove a non-empty meta_dir (base_manifest.json / blobs/),
    # and only prunes meta_dir once it is actually empty.
    proj_meta = tmp_path / "missing_meta_nonempty"
    _write(proj_meta / "k.txt", "keep\n")
    wt_meta = await mgr.create(proj_meta, tmp_path / "copies" / "mm1")
    meta_dir_mm = _copy_trees.copy_meta_dir(wt_meta.path)
    (meta_dir_mm / "meta.json").unlink()
    with pytest.raises(WorktreeError, match="missing meta.json"):
        await mgr.remove(wt_meta)
    assert wt_meta.path.is_dir() and (meta_dir_mm / "base_manifest.json").exists() and (meta_dir_mm / "blobs").is_dir()
    # Empty meta_dir -> remove() prunes only the empty meta_dir cleanly.
    (meta_dir_mm / "base_manifest.json").unlink()
    shutil.rmtree(meta_dir_mm / "blobs")
    await mgr.remove(wt_meta)
    assert not meta_dir_mm.exists() and wt_meta.path.is_dir()
    shutil.rmtree(wt_meta.path)


async def test_round15_greptile_and_codex_followup_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify pending_pr reconcile guard, case-sensitive push targets, file-over-dir conflict prep, push-cancel recovery, and stale PR revalidation."""
    mgr = WorktreeManager()

    # 1. _normalize_push_target preserves repo path case on non-GitHub SSH/HTTP hosts.
    assert WorktreeManager._normalize_push_target("git@forge.example:team/Repo.git", "origin") != (
        WorktreeManager._normalize_push_target("git@forge.example:team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("ssh://git@forge.example:2222/team/Repo.git", "origin") != (
        WorktreeManager._normalize_push_target("ssh://git@forge.example:2222/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("https://github.com/Team/Repo.git", "origin") == (
        WorktreeManager._normalize_push_target("git@github.com:team/repo.git", "origin")
    )

    # 2. Non-git copy replacing directory `d/` with file `d` while project modifies `d/a` relocates
    # the colliding file to `d.nekopower-conflict` so prepare_conflicts writes `d/a` without FileExistsError.
    proj_fd = tmp_path / "file_over_dir_proj"
    _write(proj_fd / "d" / "a", "base-a\n")
    wt_fd = await mgr.create(proj_fd, tmp_path / "copies" / "fd1")
    shutil.rmtree(wt_fd.path / "d")
    _write(wt_fd.path / "d", "copy-replaced-dir-with-file\n")
    _write(proj_fd / "d" / "a", "project-modified-a\n")
    conflict_fd = await mgr.merge_back(wt_fd)
    assert conflict_fd.status == "conflict" and "d" in conflict_fd.conflicts and "d/a" in conflict_fd.conflicts
    prepared_fd = await mgr.prepare_conflicts(wt_fd, conflict_fd)
    assert prepared_fd.start == conflict_fd.current
    assert (wt_fd.path / "d").is_dir()
    assert (wt_fd.path / "d" / "a").read_text(encoding="utf-8") == "project-modified-a\n"
    assert (wt_fd.path / "d.nekopower-conflict").read_text(encoding="utf-8") == "copy-replaced-dir-with-file\n"
    await mgr.remove(wt_fd)

    if REAL_GIT_TOO_OLD:
        return

    # 3. reconcile() keeps a clean orphan git worktree when delivery metadata records pending_pr=True.
    local_r, bare_r, _other_r = _make_repo_with_remote(tmp_path / "reconcile_pending_pr")
    wt_base = tmp_path / "wt_rec_ppr"
    wt_ppr = await mgr.create(local_r, wt_base / "ppr1", RemoteDefaultBranch(fetch=False))
    common_r = Path(_git(local_r, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    worktrees._note_delivery(common_r, wt_ppr.path, {"branch": "feat/ppr", "pending_pr": True})
    rec_ppr = await mgr.reconcile(local_r, wt_base, known=())
    assert wt_ppr.path in rec_ppr.kept and wt_ppr.path.is_dir()
    await mgr.remove(wt_ppr)

    # 4. Cancelling during git push after the remote accepts the first push preserves local branch +
    # pending intent so direct retry recovers ownership and finishes PR creation.
    wt_cancel = await mgr.create(local_r, tmp_path / "wt" / "push_cancel", RemoteDefaultBranch(fetch=False))
    _write(wt_cancel.path / "a.txt", "cancel-after-push\nline2\nline3\nline4\nline5\n")
    orig_git = mgr._git
    cancel_once = {"done": False}

    async def cancel_after_push(cwd: Path, *args: str, **kwargs: Any) -> Any:
        res = await orig_git(cwd, *args, **kwargs)
        if not cancel_once["done"] and args and args[0] == "push":
            cancel_once["done"] = True
            raise asyncio.CancelledError
        return res

    pr_cancel_calls = {"n": 0}

    async def create_after_cancel(_req: PRRequest) -> PRInfo:
        pr_cancel_calls["n"] += 1
        return PRInfo(url="https://github.com/org/repo/pull/501", number=501)

    with monkeypatch.context() as mp:
        mp.setattr(mgr, "_git", cancel_after_push)
        with pytest.raises(asyncio.CancelledError):
            await mgr.merge_back(
                wt_cancel,
                PullRequest(title="Cancel Push PR", branch="feat/cancel-push", remote="origin", base_branch="main", create_pr=create_after_cancel),
            )
    assert cancel_once["done"] is True
    assert _git(bare_r, "rev-parse", "refs/heads/feat/cancel-push").strip() != ""
    assert await mgr.has_pending_delivery(wt_cancel) is True
    recovered_cancel = await mgr.merge_back(
        wt_cancel,
        PullRequest(title="Cancel Push PR", branch="feat/cancel-push", remote="origin", base_branch="main", create_pr=create_after_cancel),
    )
    assert recovered_cancel.status == "landed", recovered_cancel.detail
    assert recovered_cancel.pr_number == 501 and pr_cancel_calls["n"] == 1
    assert await mgr.has_pending_delivery(wt_cancel) is False
    await mgr.remove(wt_cancel)

    # 5. Cached PRs are revalidated via find_pr/gh before reuse: if the previous PR was closed/merged,
    # delivering new edits opens a fresh PR; if lookup errors, fails closed with pr_pending=True.
    wt_reval = await mgr.create(local_r, tmp_path / "wt" / "pr_reval", RemoteDefaultBranch(fetch=False))
    _write(wt_reval.path / "a.txt", "pr-v1\nline2\nline3\nline4\nline5\n")
    pr_state: dict[str, Any] = {"open": None, "fail_find": False, "created": []}

    async def create_reval_pr(_req: PRRequest) -> PRInfo:
        num = 600 + len(pr_state["created"]) + 1
        info = PRInfo(url=f"https://github.com/org/repo/pull/{num}", number=num)
        pr_state["created"].append(info)
        pr_state["open"] = info
        return info

    async def find_reval_pr(_req: PRRequest) -> PRInfo | None:
        if pr_state["fail_find"]:
            raise RuntimeError("github api unavailable")
        return pr_state["open"]

    pr_cfg = PullRequest(
        title="Revalidated PR",
        branch="feat/reval-pr",
        remote="origin",
        base_branch="main",
        create_pr=create_reval_pr,
        find_pr=find_reval_pr,
    )
    land_1 = await mgr.merge_back(wt_reval, pr_cfg)
    assert land_1.status == "landed" and land_1.pr_number == 601
    # Still open -> reuses PR #601 without opening a duplicate.
    _write(wt_reval.path / "a.txt", "pr-v2\nline2\nline3\nline4\nline5\n")
    land_2 = await mgr.merge_back(wt_reval, pr_cfg)
    assert land_2.status == "landed" and land_2.pr_number == 601 and len(pr_state["created"]) == 1
    # Lookup fails transiently -> fails closed and keeps pr_pending=True.
    pr_state["fail_find"] = True
    _write(wt_reval.path / "a.txt", "pr-v3\nline2\nline3\nline4\nline5\n")
    land_err = await mgr.merge_back(wt_reval, pr_cfg)
    assert land_err.status == "failed" and "verifying existing pull request failed" in land_err.detail
    assert await mgr.has_pending_delivery(wt_reval) is True
    # Old PR #601 is now closed/merged -> retry detects no open PR and opens fresh PR #602.
    pr_state["fail_find"] = False
    pr_state["open"] = None
    land_3 = await mgr.merge_back(wt_reval, pr_cfg)
    assert land_3.status == "landed", land_3.detail
    assert land_3.pr_number == 602 and len(pr_state["created"]) == 2
    assert await mgr.has_pending_delivery(wt_reval) is False
    await mgr.remove(wt_reval)


async def test_round15_coderabbit_copy_followup_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify conflict snapshots omit project-only skipped paths and unchanged baseline advance fails closed on missing blobs."""
    mgr = WorktreeManager()

    # 1. Project-only file under a copy-skipped directory (sub/.git) must not enter conflict baseline
    # so removing sub/.git later does not delete the project's file.
    proj_sk = tmp_path / "conflict_skip_proj"
    _write(proj_sk / "conflict.txt", "base\n")
    wt_sk = await mgr.create(proj_sk, tmp_path / "copies" / "csk1")
    _write(wt_sk.path / "sub" / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write(wt_sk.path / "conflict.txt", "copy-side\n")
    _write(proj_sk / "conflict.txt", "proj-side\n")
    _write(proj_sk / "sub" / "new.txt", "project-only-new\n")
    c_sk = await mgr.merge_back(wt_sk)
    assert c_sk.status == "conflict" and "conflict.txt" in c_sk.conflicts
    await mgr.prepare_conflicts(wt_sk, c_sk)
    base_after_prep = _copy_trees.read_base_manifest(wt_sk.path)
    assert base_after_prep is not None and "sub/new.txt" not in base_after_prep["files"]
    # Remove sub/.git and resolve conflict.txt -> project's sub/new.txt must remain intact.
    shutil.rmtree(wt_sk.path / "sub")
    _write(wt_sk.path / "conflict.txt", "resolved\n")
    final_sk = await mgr.merge_back(wt_sk)
    assert final_sk.status == "landed", final_sk.detail
    assert (proj_sk / "sub" / "new.txt").read_text(encoding="utf-8") == "project-only-new\n"
    await mgr.remove(wt_sk)

    # 2. On an unchanged merge where both sides wrote identical v2, if the copy file vanishes before
    # advance_copy_baseline stores v2's blob, merge_back fails closed and preserves the old baseline.
    proj_ub = tmp_path / "unchanged_blob_proj"
    _write(proj_ub / "same.txt", "v1\n")
    wt_ub = await mgr.create(proj_ub, tmp_path / "copies" / "ub1")
    old_base = _copy_trees.read_base_manifest(wt_ub.path)
    assert old_base is not None
    _write(proj_ub / "same.txt", "v2\n")
    _write(wt_ub.path / "same.txt", "v2\n")
    orig_advance = _copy_trees.advance_copy_baseline

    def vanish_before_advance(copy_path: Path, new_scan: Any) -> None:
        (copy_path / "same.txt").unlink()
        orig_advance(copy_path, new_scan)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "advance_copy_baseline", vanish_before_advance)
        res_ub = await mgr.merge_back(wt_ub)
    assert res_ub.status == "failed" and "vanished" in res_ub.detail
    assert _copy_trees.read_base_manifest(wt_ub.path) == old_base
    await mgr.remove(wt_ub)


def test_normalize_push_target_ssh_user_and_path_form() -> None:
    """Verify _normalize_push_target keeps SSH user and path form distinct on non-GitHub hosts."""
    # Relative SCP vs absolute SCP / ssh:// on non-GitHub hosts.
    assert WorktreeManager._normalize_push_target("git@forge.example:team/repo.git", "origin") != (
        WorktreeManager._normalize_push_target("ssh://git@forge.example/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("git@forge.example:/team/repo.git", "origin") == (
        WorktreeManager._normalize_push_target("ssh://git@forge.example/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("git@forge.example:/team/repo.git", "origin") == (
        WorktreeManager._normalize_push_target("ssh://git@forge.example:22/team/repo.git", "origin")
    )
    # Different SSH users on the same non-GitHub host produce distinct keys across SCP, ssh://, and custom ports.
    assert WorktreeManager._normalize_push_target("alice@forge.example:/team/repo.git", "origin") != (
        WorktreeManager._normalize_push_target("bob@forge.example:/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("ssh://alice@forge.example/team/repo.git", "origin") != (
        WorktreeManager._normalize_push_target("ssh://bob@forge.example/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("ssh://alice@forge.example:2222/team/repo.git", "origin") != (
        WorktreeManager._normalize_push_target("ssh://bob@forge.example:2222/team/repo.git", "origin")
    )
    assert WorktreeManager._normalize_push_target("alice@forge.example:/team/repo.git", "origin") == (
        WorktreeManager._normalize_push_target("ssh://alice@forge.example/team/repo.git", "origin")
    )
    # Password part in ssh://user:pass@host is stripped while preserving the SSH user.
    norm_with_pw = WorktreeManager._normalize_push_target("ssh://alice:secret@forge.example/team/repo.git", "origin")
    assert "secret" not in norm_with_pw
    assert norm_with_pw == WorktreeManager._normalize_push_target("alice@forge.example:/team/repo.git", "origin")
    # Relative SCP keeps user distinct as well.
    assert WorktreeManager._normalize_push_target("alice@forge.example:team/repo.git", "origin") != (
        WorktreeManager._normalize_push_target("bob@forge.example:team/repo.git", "origin")
    )
    # GitHub URLs still collapse to a single canonical repository key on default ports.
    assert WorktreeManager._normalize_push_target("git@github.com:Org/Repo.git", "origin") == (
        WorktreeManager._normalize_push_target("ssh://git@github.com/org/repo.git", "origin")
    )


async def test_copy_conflict_relocation_avoids_merged_parents(tmp_path: Path) -> None:
    """Verify file-vs-dir conflict relocation skips names needed as parent directories by merged files."""
    mgr = WorktreeManager()
    proj = tmp_path / "reloc_parent_proj"
    _write(proj / "d" / "a", "base-a\n")
    wt_c = await mgr.create(proj, tmp_path / "copies" / "rp1")
    shutil.rmtree(wt_c.path / "d")
    _write(wt_c.path / "d", "copy-file-d\n")
    _write(proj / "d" / "a", "proj-a\n")
    _write(proj / "d.nekopower-conflict" / "x", "proj-x\n")
    conf = await mgr.merge_back(wt_c)
    assert conf.status == "conflict"
    await mgr.prepare_conflicts(wt_c, conf)
    assert (wt_c.path / "d" / "a").read_text(encoding="utf-8") == "proj-a\n"
    assert (wt_c.path / "d.nekopower-conflict" / "x").read_text(encoding="utf-8") == "proj-x\n"
    assert (wt_c.path / "d.nekopower-conflict.2").read_text(encoding="utf-8") == "copy-file-d\n"
    await mgr.remove(wt_c)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_pr_revalidation_on_unchanged_and_cancelled_lookup(tmp_path: Path) -> None:
    """Verify closed cached PRs revalidate on unchanged retries and preserve pr_pending if find_pr is cancelled."""
    mgr = WorktreeManager()
    local, _bare, _other = _make_repo_with_remote(tmp_path / "cancel_find_pr")
    wt = await mgr.create(local, tmp_path / "wt" / "cfp1", RemoteDefaultBranch(fetch=False))
    _write(wt.path / "a.txt", "v1\nline2\nline3\nline4\nline5\n")
    state: dict[str, Any] = {"open": None, "cancel_find": False, "created": []}

    async def create_cb(_req: PRRequest) -> PRInfo:
        num = 700 + len(state["created"]) + 1
        info = PRInfo(url=f"https://github.com/org/repo/pull/{num}", number=num)
        state["created"].append(info)
        state["open"] = info
        return info

    async def find_cb(_req: PRRequest) -> PRInfo | None:
        if state["cancel_find"]:
            state["cancel_find"] = False
            raise asyncio.CancelledError
        return state["open"]

    cfg = PullRequest(
        title="Cancel Find PR",
        branch="feat/cancel-find",
        remote="origin",
        base_branch="main",
        create_pr=create_cb,
        find_pr=find_cb,
    )
    first = await mgr.merge_back(wt, cfg)
    assert first.status == "landed" and first.pr_number == 701
    # Close PR #701 and retry with NO file edits -> unchanged branch still revalidates and opens #702.
    state["open"] = None
    reopened = await mgr.merge_back(wt, cfg)
    assert reopened.status == "landed", reopened.detail
    assert reopened.pr_number == 702 and len(state["created"]) == 2
    assert await mgr.has_pending_delivery(wt) is False
    # Close PR #702, push new edit, and cancel during find_pr -> pr_pending stays True; retry opens #703.
    state["open"] = None
    state["cancel_find"] = True
    _write(wt.path / "a.txt", "v2\nline2\nline3\nline4\nline5\n")
    with pytest.raises(asyncio.CancelledError):
        await mgr.merge_back(wt, cfg)
    assert await mgr.has_pending_delivery(wt) is True
    retried = await mgr.merge_back(wt, cfg)
    assert retried.status == "landed", retried.detail
    assert retried.pr_number == 703 and len(state["created"]) == 3
    assert await mgr.has_pending_delivery(wt) is False
    await mgr.remove(wt)


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git missing or below minimum version")
async def test_recovered_ownership_persists_across_cancel_and_clears_old_branch_prs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify recovered remote ownership survives a second cancel without inheriting an earlier branch's PR record."""
    mgr = WorktreeManager()
    local, bare, _other = _make_repo_with_remote(tmp_path / "recover_branch_pr")
    wt = await mgr.create(local, tmp_path / "wt" / "ab_cancel", RemoteDefaultBranch(fetch=False))
    created_prs: list[tuple[str, PRInfo]] = []

    async def create_only_cb(req: PRRequest) -> PRInfo:
        num = 800 + len(created_prs) + 1
        info = PRInfo(url=f"https://github.com/org/repo/pull/{num}", number=num)
        created_prs.append((req.branch, info))
        return info

    # First deliver feat/old with a PR (create_pr-only strategy so cached PR metadata would be reused if leaked).
    _write(wt.path / "old.txt", "old-branch\n")
    old_res = await mgr.merge_back(
        wt,
        PullRequest(
            title="Old PR",
            branch="feat/old",
            remote="origin",
            base_branch="main",
            create_pr=create_only_cb,
        ),
    )
    assert old_res.status == "landed" and old_res.pr_number == 801

    # Switch to feat/new: push A succeeds on remote then cancels; edit to B and cancel push B BEFORE remote gets B.
    _write(wt.path / "a.txt", "commit-A\nline2\nline3\nline4\nline5\n")
    orig_git = mgr._git
    phase = {"step": "cancel_after_A"}

    async def scripted_git(cwd: Path, *args: str, **kwargs: Any) -> Any:
        if args and args[0] == "push":
            if phase["step"] == "cancel_after_A":
                await orig_git(cwd, *args, **kwargs)
                phase["step"] = "cancel_before_B"
                raise asyncio.CancelledError
            if phase["step"] == "cancel_before_B":
                phase["step"] = "allow"
                raise asyncio.CancelledError
        return await orig_git(cwd, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(mgr, "_git", scripted_git)
        with pytest.raises(asyncio.CancelledError):
            await mgr.merge_back(wt, BranchCommit(branch="feat/new", remote="origin", message="A"))
        oid_a = _git(bare, "rev-parse", "refs/heads/feat/new").strip()
        assert oid_a != ""
        _write(wt.path / "b.txt", "commit-B\n")
        with pytest.raises(asyncio.CancelledError):
            await mgr.merge_back(wt, BranchCommit(branch="feat/new", remote="origin", message="B"))
        assert _git(bare, "rev-parse", "refs/heads/feat/new").strip() == oid_a

    # Retry with normal git: remote is still at A while local/pending is B; must advance bare to B.
    final_ab = await mgr.merge_back(wt, BranchCommit(branch="feat/new", remote="origin", message="B retry"))
    assert final_ab.status == "landed", final_ab.detail
    assert _git(bare, "rev-parse", "refs/heads/feat/new").strip() == final_ab.commit
    assert final_ab.commit != oid_a

    # Now deliver feat/new with create_pr-only: must open a new PR (#802) instead of reusing feat/old's #801.
    new_pr = await mgr.merge_back(
        wt,
        PullRequest(
            title="New PR",
            branch="feat/new",
            remote="origin",
            base_branch="main",
            create_pr=create_only_cb,
        ),
    )
    assert new_pr.status == "landed", new_pr.detail
    assert new_pr.pr_number == 802 and new_pr.pr_url != old_res.pr_url
    assert [branch for branch, _ in created_prs] == ["feat/old", "feat/new"]

    # Same-branch recovery onto a second remote preserves feat/new's own PR record for origin.
    bare2 = tmp_path / "recover_branch_pr_bare2.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(bare2))
    _git(local, "remote", "add", "mirror", str(bare2))
    _git(local, "push", "mirror", "main")
    phase2 = {"step": "cancel_after_mirror"}

    async def scripted_mirror(cwd: Path, *args: str, **kwargs: Any) -> Any:
        if args and args[0] == "push" and phase2["step"] == "cancel_after_mirror":
            await orig_git(cwd, *args, **kwargs)
            phase2["step"] = "done"
            raise asyncio.CancelledError
        return await orig_git(cwd, *args, **kwargs)

    _write(wt.path / "c.txt", "mirror-A\n")
    with monkeypatch.context() as mp:
        mp.setattr(mgr, "_git", scripted_mirror)
        with pytest.raises(asyncio.CancelledError):
            await mgr.merge_back(wt, BranchCommit(branch="feat/new", remote="mirror", message="mirror A"))
    _write(wt.path / "d.txt", "mirror-B\n")
    mirror_b = await mgr.merge_back(wt, BranchCommit(branch="feat/new", remote="mirror", message="mirror B"))
    assert mirror_b.status == "landed", mirror_b.detail

    # Switching back to origin for feat/new with create_pr-only still reuses feat/new's PR #802.
    reused_origin = await mgr.merge_back(
        wt,
        PullRequest(
            title="New PR",
            branch="feat/new",
            remote="origin",
            base_branch="main",
            create_pr=create_only_cb,
        ),
    )
    assert reused_origin.status == "landed", reused_origin.detail
    assert reused_origin.pr_number == 802 and len(created_prs) == 2
    await mgr.remove(wt)


async def test_copy_remove_if_untouched_and_forget_gone(tmp_path: Path) -> None:
    """Verify remove_if_untouched and forget_gone support non-git working copies and preserve dependency links on abort."""
    mgr = WorktreeManager()
    proj = tmp_path / "copy_storage_proj"
    _write(proj / "app.txt", "hello\n")
    _write(proj / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")

    wt1 = await mgr.create(proj, tmp_path / "wt" / "copy-u1")
    assert wt1.kind == "copy"
    # Aborting remove_if_untouched must leave copy files, dependency link, and metadata untouched.
    aborted = await mgr.remove_if_untouched(wt1, lambda _p: False)
    assert aborted == "aborted"
    assert (wt1.path / "app.txt").read_text(encoding="utf-8") == "hello\n"
    if "node_modules" in wt1.linked_dependencies:
        assert (wt1.path / "node_modules").exists()
    assert _copy_trees.copy_meta_dir(wt1.path).is_dir()

    # Approving remove_if_untouched removes copy + metadata without harming project node_modules.
    removed = await mgr.remove_if_untouched(wt1, lambda _p: True)
    assert removed == "removed"
    assert not wt1.path.exists()
    assert not _copy_trees.copy_meta_dir(wt1.path).exists()
    assert (proj / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8") == "module.exports = 1;\n"

    # forget_gone drops metadata for a copy whose directory was already deleted externally.
    wt2 = await mgr.create(proj, tmp_path / "wt" / "copy-u2")
    _copy_trees.unlink_dependencies(wt2.path, wt2.linked_dependencies)
    _copy_trees.remove_tree_safe(wt2.path)
    assert not wt2.path.exists()
    assert _copy_trees.copy_meta_dir(wt2.path).is_dir()
    await mgr.forget_gone(proj, wt2.path, wt2.id, token=wt2.token)
    assert not _copy_trees.copy_meta_dir(wt2.path).exists()


async def test_copy_excludes_root_git_dir_and_file(tmp_path: Path) -> None:
    """Verify root-level .git directories and files created in a non-git copy never land or enter conflicts."""
    mgr = WorktreeManager()
    proj = tmp_path / "no_git_init_proj"
    _write(proj / "app.txt", "base\n")

    # 1. Agent initializes a .git directory inside the copy alongside a real file edit.
    wt = await mgr.create(proj, tmp_path / "wt" / "git-dir-copy")
    _write(wt.path / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write(wt.path / ".git" / "config", "[core]\n\trepositoryformatversion = 0\n")
    _write(wt.path / "app.txt", "copy-change\n")
    landed = await mgr.merge_back(wt)
    assert landed.status == "landed", landed.detail
    assert (proj / "app.txt").read_text(encoding="utf-8") == "copy-change\n"
    assert not (proj / ".git").exists()
    assert ".git/" in landed.skipped
    # Because .git/ remained unlanded in the copy, has_changes stays True so cleanup does not silently drop it.
    assert await mgr.has_changes(wt) is True

    # Conflict preparation also keeps project .git and copy .git out of merged files.
    _write(proj / "app.txt", "project-conflict\n")
    _write(wt.path / "app.txt", "copy-conflict\n")
    conf = await mgr.merge_back(wt)
    assert conf.status == "conflict"
    assert ".git/" in conf.skipped
    await mgr.prepare_conflicts(wt, conf)
    assert not (proj / ".git").exists()
    assert (wt.path / ".git" / "HEAD").is_file()
    await mgr.remove(wt)

    # 2. Agent creates a root-level .git file (gitfile) inside the copy.
    wt_file = await mgr.create(proj, tmp_path / "wt" / "git-file-copy")
    _write(wt_file.path / ".git", "gitdir: /tmp/external-repo\n")
    _write(wt_file.path / "notes.txt", "ok\n")
    landed_file = await mgr.merge_back(wt_file)
    assert landed_file.status == "landed", landed_file.detail
    assert (proj / "notes.txt").read_text(encoding="utf-8") == "ok\n"
    assert not (proj / ".git").exists()
    assert ".git" in landed_file.skipped
    await mgr.remove(wt_file)


async def test_round18_copy_drift_forget_gone_and_tree_work_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify round-18 copy-tree drift checks, forget_gone guards, _remove_what_is_left safety, and binary conflict gating."""
    from config.prompts import prompts_nekopower_brain as texts
    from nekopower.host import tree_work

    # 1. Neutral PR landing templates must not imply creation (safe for reused PRs).
    assert "Opened" not in texts.TREE_LANDED_PR and "Opened" not in texts.TREE_LANDED_PR_NO_FILES
    assert "{branch}" in texts.TREE_LANDED_PR and "{pr_url}" in texts.TREE_LANDED_PR and "{files}" in texts.TREE_LANDED_PR
    assert "{branch}" in texts.TREE_LANDED_PR_NO_FILES and "{pr_url}" in texts.TREE_LANDED_PR_NO_FILES

    # 2. Per-file drift verification in apply_copy_changes preserves the drifted file's new content
    #    while rolling back any earlier files already mutated in the same landing.
    proj = tmp_path / "drift_proj"
    _write(proj / "a.txt", "a-v1\n")
    _write(proj / "b.txt", "b-v1\n")
    mgr = WorktreeManager()
    wt = await mgr.create(proj, tmp_path / "wt" / "drift1")
    _write(wt.path / "a.txt", "a-v2\n")
    _write(wt.path / "b.txt", "b-v2\n")

    orig_verify = _copy_trees.verify_project_unchanged
    injected = {"done": False}

    def drift_before_b(project_dir: Path, expected: Any) -> list[str]:
        if not injected["done"] and list(expected.keys()) == ["b.txt"]:
            injected["done"] = True
            _write(project_dir / "b.txt", "user-v3\n")
        return orig_verify(project_dir, expected)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "verify_project_unchanged", drift_before_b)
        failed = await mgr.merge_back(wt)
    assert failed.status == "failed" and "b.txt" in failed.detail
    assert (proj / "a.txt").read_text(encoding="utf-8") == "a-v1\n"
    assert (proj / "b.txt").read_text(encoding="utf-8") == "user-v3\n"
    await mgr.remove(wt)

    # 3. forget_gone blocks on pending landing intent unless force=True; TreeWork._forget_gone_metadata
    #    raises WorktreeError on corrupt meta.json instead of falling through to git-only probe.
    proj2 = tmp_path / "forget_proj"
    _write(proj2 / "f.txt", "base\n")
    wt2 = await mgr.create(proj2, tmp_path / "wt" / "forget1")
    meta_dir2 = _copy_trees.copy_meta_dir(wt2.path)
    (meta_dir2 / "pending").mkdir(parents=True, exist_ok=True)
    (meta_dir2 / "pending" / "landing_intent.json").write_text('{"status": "applying"}', encoding="utf-8")
    _copy_trees.remove_tree_safe(wt2.path)
    with pytest.raises(WorktreeError, match="pending recovery data"):
        await mgr.forget_gone(proj2, wt2.path, wt2.id, token=wt2.token)
    assert meta_dir2.is_dir()
    await mgr.forget_gone(proj2, wt2.path, wt2.id, token=wt2.token, force=True)
    assert not meta_dir2.exists()

    # 4. TreeWork._forget_gone_metadata strict read + _remove_what_is_left empty-copy protection & surviving sidecar.
    host = make_host(tmp_path / "data_r18", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        # 4a. Corrupt meta.json for a gone copy must raise WorktreeError (deferred, not dropped).
        corrupt_proj = tmp_path / "corrupt_proj"
        _write(corrupt_proj / "c.txt", "hi\n")
        wt_corrupt = await host.task_agents.worktrees.create(corrupt_proj, host.paths.worktree_dir("corrupt1"))
        await host.ledger.add_tree(
            id=wt_corrupt.id,
            project="Corrupt",
            project_dir=str(corrupt_proj),
            repo_root="",
            path=str(wt_corrupt.path),
            workdir=str(wt_corrupt.workdir),
            token=wt_corrupt.token,
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        _copy_trees.remove_tree_safe(wt_corrupt.path)
        (_copy_trees.copy_meta_dir(wt_corrupt.path) / "meta.json").write_text("{corrupt", encoding="utf-8")
        row_corrupt = await host.ledger.get_tree(wt_corrupt.id)
        assert row_corrupt is not None
        with pytest.raises(WorktreeError, match="reading working-copy metadata"):
            await host.task_agents._forget_gone_metadata(row_corrupt)

        # 4b. Reused empty copy directory from another project must NOT have its sidecar deleted by a stale row.
        old_proj = tmp_path / "old_empty_proj"
        new_proj = tmp_path / "new_empty_proj"
        old_proj.mkdir()
        new_proj.mkdir()
        reused_path = host.paths.worktree_dir("reusedempty1")
        new_wt = await host.task_agents.worktrees.create(new_proj, reused_path)
        assert list(reused_path.iterdir()) == []
        await host.ledger.add_tree(
            id="old_stale_id",
            project="OldProj",
            project_dir=str(old_proj),
            repo_root="",
            path=str(reused_path),
            workdir=str(reused_path),
            token="stale-token",
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        shutil.rmtree(old_proj)
        stale_row = await host.ledger.get_tree("old_stale_id")
        assert stale_row is not None
        assert await host.task_agents._remove_what_is_left(stale_row) is None
        assert reused_path.is_dir() and _copy_trees.copy_meta_dir(reused_path).is_dir()
        await host.task_agents.worktrees.remove(new_wt)

        # 4c. If copy directory is deleted but sidecar removal fails, _remove_what_is_left returns False (incomplete).
        gone_proj = tmp_path / "sidecar_locked_proj"
        _write(gone_proj / "x.txt", "x\n")
        wt_locked = await host.task_agents.worktrees.create(gone_proj, host.paths.worktree_dir("locked1"))
        await host.ledger.add_tree(
            id=wt_locked.id,
            project="Locked",
            project_dir=str(gone_proj),
            repo_root="",
            path=str(wt_locked.path),
            workdir=str(wt_locked.workdir),
            token=wt_locked.token,
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        shutil.rmtree(gone_proj)
        locked_meta = _copy_trees.copy_meta_dir(wt_locked.path)
        orig_rm = _copy_trees.remove_tree_safe

        def fail_sidecar_rm(p: Path) -> None:
            if Path(p) == locked_meta:
                raise PermissionError("sidecar locked")
            orig_rm(p)

        row_locked = await host.ledger.get_tree(wt_locked.id)
        assert row_locked is not None
        with monkeypatch.context() as mp:
            mp.setattr(_copy_trees, "remove_tree_safe", fail_sidecar_rm)
            went = await host.task_agents._remove_what_is_left(row_locked)
        assert went is False
        assert not wt_locked.path.exists() and locked_meta.is_dir()

        # 4d. TreeWork._merge_or_markers blocks untouched binary copy conflict until resolved.
        bin_proj = tmp_path / "bin_tw_proj"
        (bin_proj).mkdir()
        (bin_proj / "blob.bin").write_bytes(b"\x00\x01base")
        wt_bin = await host.task_agents.worktrees.create(bin_proj, host.paths.worktree_dir("bintw1"))
        (bin_proj / "blob.bin").write_bytes(b"\x00\x02proj")
        (wt_bin.path / "blob.bin").write_bytes(b"\x00\x03copy")
        clash = await host.task_agents.worktrees.merge_back(wt_bin)
        assert clash.status == "conflict"
        wt_bin = await host.task_agents.worktrees.prepare_conflicts(wt_bin, clash)
        await host.ledger.add_tree(
            id=wt_bin.id,
            project="BinTW",
            project_dir=str(bin_proj),
            repo_root="",
            path=str(wt_bin.path),
            workdir=str(wt_bin.workdir),
            token=wt_bin.token,
            state="resolving",
            reason="",
            conflicts=("blob.bin",),
            lanlan_name="Lan",
        )
        row_bin = await host.ledger.get_tree(wt_bin.id)
        assert row_bin is not None
        blocked = await host.task_agents._merge_or_markers(row_bin, wt_bin)
        assert blocked.status == "conflict" and blocked.detail == tree_work._UNRESOLVED_CONFLICTS
        assert "blob.bin" in blocked.conflicts
        assert (bin_proj / "blob.bin").read_bytes() == b"\x00\x02proj"
        await host.task_agents.worktrees.resolve_conflict(wt_bin, "blob.bin", choose="project")
        settled = await host.task_agents._merge_or_markers(row_bin, wt_bin)
        assert settled.status == "unchanged" and (bin_proj / "blob.bin").read_bytes() == b"\x00\x02proj"
        assert await host.task_agents.worktrees.has_changes(wt_bin) is False
        await host.task_agents.worktrees.remove(wt_bin)
    finally:
        await host.shutdown()


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git >= 2.38 required")
async def test_round18_git_push_flags_oid_note_delivery_and_dep_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify round-18 git push (--no-follow-tags, OID source), strict _note_delivery, nested dep links, and prompt selection."""
    from config.prompts import prompts_nekopower_brain as texts

    # 1. --no-follow-tags: annotated tag on pushed commit must NOT be pushed even with push.followTags=true.
    local, bare, _other = _make_repo_with_remote(tmp_path / "tags_repo")
    _git(local, "config", "push.followTags", "true")
    _git(local, "tag", "-a", "v0.1-unreleased", "-m", "unreleased tag")
    mgr = WorktreeManager()
    wt = await mgr.create(local, tmp_path / "wt" / "tags1", RemoteDefaultBranch(fetch=False))
    _write(wt.path / "feat.txt", "hello\n")
    res = await mgr.merge_back(wt, BranchCommit(branch="feat/no-tags", remote="origin", message="add feat"))
    assert res.status == "landed", res.detail
    assert _git(bare, "tag", "-l").strip() == ""

    # 2. Push uses commit_to_push OID as source so a concurrent local branch fast-forward does not leak.
    _write(wt.path / "feat.txt", "v2\n")
    orig_git = mgr._git
    injected_ff = {"extra_oid": ""}

    async def ff_before_push(cwd: Path, *args: str, **kwargs: Any) -> Any:
        if args and args[0] == "push" and not injected_ff["extra_oid"]:
            # Fast-forward local refs/heads/feat/no-tags to an extra commit right before push executes.
            base_oid = _git(local, "rev-parse", "refs/heads/feat/no-tags").strip()
            tree_oid = _git(local, "rev-parse", f"{base_oid}^{{tree}}").strip()
            extra = _git(local, "commit-tree", tree_oid, "-p", base_oid, "-m", "concurrent local commit").strip()
            _git(local, "update-ref", "refs/heads/feat/no-tags", extra, base_oid)
            injected_ff["extra_oid"] = extra
        return await orig_git(cwd, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(mgr, "_git", ff_before_push)
        res2 = await mgr.merge_back(wt, BranchCommit(branch="feat/no-tags", remote="origin", message="v2"))
    assert res2.status == "landed", res2.detail
    assert injected_ff["extra_oid"] and res2.commit != injected_ff["extra_oid"]
    assert _git(bare, "rev-parse", "refs/heads/feat/no-tags").strip() == res2.commit

    # 3. _note_delivery raises OSError when worktree registration is missing (strict lookup).
    with pytest.raises(OSError, match="registration"):
        worktrees._note_delivery(local / ".git", tmp_path / "nonexistent-wt", {"branch": "feat/x"})
    await mgr.remove(wt)

    # 4. _holds_unsaved ignores active nested dependency link while catching real unsaved files.
    proj_dir = tmp_path / "nested_link_proj"
    wt_dir = tmp_path / "nested_link_wt"
    _write(proj_dir / "packages" / "demo" / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")
    (wt_dir / "packages" / "demo").mkdir(parents=True)
    _copy_trees.make_dir_link(
        proj_dir / "packages" / "demo" / "node_modules",
        wt_dir / "packages" / "demo" / "node_modules",
    )
    assert worktrees._in_the_way(
        wt_dir, ["packages/demo"], set(), set(), {"packages/demo/node_modules"}
    ) == []
    _write(wt_dir / "packages" / "demo" / "local.env", "SECRET=1\n")
    assert worktrees._in_the_way(
        wt_dir, ["packages/demo"], set(), set(), {"packages/demo/node_modules"}
    ) == ["packages/demo"]
    _copy_trees.remove_dir_link(wt_dir / "packages" / "demo" / "node_modules")

    # 4b. prepare_conflicts must filter active dependency links out of touched before _back_up.
    repo_link = _make_repo(tmp_path / "repo_prep_link")
    _write(repo_link / ".gitignore", "vendor/\n")
    _git(repo_link, "add", ".gitignore")
    _git(repo_link, "commit", "-q", "--no-gpg-sign", "-m", "ignore vendor")
    _write(repo_link / "vendor" / "config.json", '{"origin": true}\n')
    wt_link = await mgr.create(repo_link, tmp_path / "wt" / "prep_link")
    assert "vendor" in wt_link.linked_dependencies
    _write(wt_link.path / "a.txt", "wt-side\nline2\nline3\nline4\nline5\n")
    _write(repo_link / "a.txt", "proj-side\nline2\nline3\nline4\nline5\n")
    _git(repo_link, "add", "-f", "vendor/config.json")
    _git(repo_link, "add", "a.txt")
    _git(repo_link, "commit", "-q", "--no-gpg-sign", "-m", "track vendor and edit a")
    clash_link = await mgr.merge_back(wt_link)
    assert clash_link.status == "conflict" and "a.txt" in clash_link.conflicts
    backed_up_names: list[str] = []
    orig_backup = worktrees._back_up

    def spy_backup(root: Path, names: list[str], into: Path) -> Any:
        backed_up_names.extend(names)
        return orig_backup(root, names, into)

    with monkeypatch.context() as mp:
        mp.setattr(worktrees, "_back_up", spy_backup)
        wt_link = await mgr.prepare_conflicts(wt_link, clash_link)
    assert not any(n == "vendor" or n.startswith("vendor/") for n in backed_up_names), backed_up_names
    await mgr.remove(wt_link)

    # 5. TreeWork._tree_said selects TASK_AGENT_IN_TREE_WITH_DEPS for git worktrees with linked deps,
    #    avoiding contradictory in-tree reinstall instructions, and keeps TASK_AGENT_IN_TREE without links.
    repo_deps = _make_repo(tmp_path / "repo_prompt_deps")
    _write(repo_deps / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")
    host = make_host(tmp_path / "data_prompt", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        wt_with = await host.task_agents.worktrees.create(repo_deps, host.paths.worktree_dir("pdeps1"))
        opened = await host.open_session("Lan", name="PromptDemo", workdir=str(repo_deps))
        comm, _ = await host.ledger.create(
            lanlan_name="Lan", title="check", dispatch_text="check", user_text="check",
            source="task_agent", route="task_agent", session_id=opened["session_id"],
        )
        await host.ledger.add_tree(
            id=wt_with.id,
            commission_id=comm.id,
            session_id=opened["session_id"],
            project="PromptDemo",
            project_dir=str(repo_deps),
            repo_root=str(wt_with.repo_root),
            path=str(wt_with.path),
            workdir=str(wt_with.workdir),
            token=wt_with.token,
            state="active",
            reason="",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt_with.id] = wt_with
        host.task_agents._tree_of[comm.id] = wt_with.id
        said_with = await host.task_agents._tree_said(comm)
        assert "install what you need there" not in said_with
        assert "outside any shared dependency link" in said_with
        assert "node_modules" in said_with

        # Without linked deps, TASK_AGENT_IN_TREE is still used.
        host.task_agents._tree_handles[wt_with.id] = dataclasses.replace(wt_with, linked_dependencies=())
        said_without = await host.task_agents._tree_said(comm)
        assert "install what you need there" in said_without
        assert texts.TASK_AGENT_TREE_LINKED_DEPS[:20] not in said_without
        await host.task_agents.worktrees.remove(wt_with)
    finally:
        await host.shutdown()


async def test_round19_greptile_copy_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify dir-to-file replacement landing, atomic conflict resolution staging, and non-blocking FIFO snapshot."""
    import stat as stat_mod

    mgr = WorktreeManager()

    # 1. Replacing directory `docs/a.txt` with regular file `docs` lands cleanly (pruned dir accounted for),
    #    and concurrent external recreation after pruning still triggers drift detection.
    proj_dir_rep = tmp_path / "dir_rep_proj"
    _write(proj_dir_rep / "docs" / "a.txt", "nested\n")
    wt_rep = await mgr.create(proj_dir_rep, tmp_path / "wt" / "dir_rep1")
    shutil.rmtree(wt_rep.path / "docs")
    _write(wt_rep.path / "docs", "now-a-file\n")
    landed = await mgr.merge_back(wt_rep)
    assert landed.status == "landed", landed.detail
    assert (proj_dir_rep / "docs").is_file()
    assert (proj_dir_rep / "docs").read_text(encoding="utf-8") == "now-a-file\n"
    await mgr.remove(wt_rep)

    # 2. Failed resolve_conflict copy writes to a temp file first, leaving the original conflicted file
    #    intact and still blocked as unresolved rather than landing a truncated file.
    proj_bin = tmp_path / "atomic_resolve_proj"
    proj_bin.mkdir()
    (proj_bin / "data.bin").write_bytes(b"\x00\x01base")
    wt_bin = await mgr.create(proj_bin, tmp_path / "wt" / "atomic_res1")
    (proj_bin / "data.bin").write_bytes(b"\x00\x02project")
    (wt_bin.path / "data.bin").write_bytes(b"\x00\x03worktree")
    clash = await mgr.merge_back(wt_bin)
    assert clash.status == "conflict"
    wt_bin = await mgr.prepare_conflicts(wt_bin, clash)

    orig_copyfile = shutil.copyfile

    def fail_mid_copy(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        if str(dst).endswith(".tmp"):
            Path(dst).write_bytes(b"\x00")
            raise OSError("simulated ENOSPC mid-copy")
        return orig_copyfile(src, dst, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", fail_mid_copy)
        with pytest.raises(WorktreeError, match="simulated ENOSPC mid-copy"):
            await mgr.resolve_conflict(wt_bin, "data.bin", choose="project")
    # Original conflicted file stays untouched, no stray .tmp file remains, and landing stays blocked.
    assert (wt_bin.path / "data.bin").read_bytes() == b"\x00\x03worktree"
    assert not list(wt_bin.path.glob("*.tmp"))
    still_blocked = await mgr.merge_back(wt_bin)
    assert still_blocked.status == "conflict" and "data.bin" in still_blocked.conflicts
    assert (proj_bin / "data.bin").read_bytes() == b"\x00\x02project"

    # 3. _snapshot_conflict_path checks stat.S_ISREG before hashing so a FIFO never blocks/hangs.
    orig_lstat = os.lstat

    class _FakeFifoStat:
        def __init__(self, real: Any) -> None:
            self.st_mode = stat_mod.S_IFIFO | 0o600
            self.st_size = 0
            self.st_dev = real.st_dev
            self.st_ino = real.st_ino

    def fake_fifo_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
        real = orig_lstat(p, *args, **kwargs)
        if str(p).endswith("data.bin"):
            return _FakeFifoStat(real)
        return real

    def forbid_hash(_p: Any) -> str:
        pytest.fail("_hash_file must not be called for non-regular special files")

    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", fake_fifo_lstat)
        mp.setattr(_copy_trees, "_hash_file", forbid_hash)
        snap = _copy_trees._snapshot_conflict_path(wt_bin.path, "data.bin")
        assert snap == {"kind": "special", "mode": stat_mod.S_IFIFO}
        # FIFO replacement must keep the conflict unresolved (manual intervention required).
        assert "data.bin" in _copy_trees.unresolved_non_marker_conflicts(wt_bin.path)

    # 4. resolve_copy_conflict_sync preserves literal backslashes on POSIX (exact match before OS sep).
    proj_bs = tmp_path / "backslash_resolve_proj"
    (proj_bs / "sub").mkdir(parents=True)
    (proj_bs / "sub" / "data.bin").write_bytes(b"\x00\x01base-slash")
    if sys.platform != "win32":
        (proj_bs / "sub\\data.bin").write_bytes(b"\x00\x01base-bs")
    wt_bs = await mgr.create(proj_bs, tmp_path / "wt" / "bs_res1")
    (proj_bs / "sub" / "data.bin").write_bytes(b"\x00\x02proj-slash")
    (wt_bs.path / "sub" / "data.bin").write_bytes(b"\x00\x03wt-slash")
    if sys.platform != "win32":
        (proj_bs / "sub\\data.bin").write_bytes(b"\x00\x02proj-bs")
        (wt_bs.path / "sub\\data.bin").write_bytes(b"\x00\x03wt-bs")
    wt_bs = await mgr.prepare_conflicts(wt_bs, await mgr.merge_back(wt_bs))
    if sys.platform != "win32":
        _copy_trees.resolve_copy_conflict_sync(wt_bs.path, "sub\\data.bin", choose="project")
        assert (wt_bs.path / "sub\\data.bin").read_bytes() == b"\x00\x02proj-bs"
        rem = _copy_trees.unresolved_non_marker_conflicts(wt_bs.path)
        assert "sub\\data.bin" not in rem and "sub/data.bin" in rem
        assert (wt_bs.path / "sub" / "data.bin").read_bytes() == b"\x00\x03wt-slash"
    else:
        with monkeypatch.context() as mp:
            mp.setattr(os, "sep", "/")
            with pytest.raises(ValueError, match="no unresolved"):
                _copy_trees.resolve_copy_conflict_sync(wt_bs.path, "sub\\data.bin", choose="project")
        _copy_trees.resolve_copy_conflict_sync(wt_bs.path, "sub\\data.bin", choose="project")
        assert (wt_bs.path / "sub" / "data.bin").read_bytes() == b"\x00\x02proj-slash"
        assert "sub/data.bin" not in _copy_trees.unresolved_non_marker_conflicts(wt_bs.path)
    await mgr.remove(wt_bs)
    await mgr.remove(wt_bin)

    # 5. External recreation of a pruned replaced_dir right before writing triggers CopyProjectDrifted.
    proj_rep_drift = tmp_path / "dir_rep_drift_proj"
    _write(proj_rep_drift / "docs" / "a.txt", "nested\n")
    wt_rep_drift = await mgr.create(proj_rep_drift, tmp_path / "wt" / "dir_rep_drift1")
    shutil.rmtree(wt_rep_drift.path / "docs")
    _write(wt_rep_drift.path / "docs", "now-a-file\n")
    orig_verify = _copy_trees.verify_project_unchanged
    recreated = {"done": False}

    def recreate_pruned_docs(project_dir: Path, expected: Any) -> list[str]:
        if not recreated["done"] and list(expected.keys()) == ["docs"] and expected["docs"] is None:
            recreated["done"] = True
            _write(project_dir / "docs", "external-file\n")
        return orig_verify(project_dir, expected)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "verify_project_unchanged", recreate_pruned_docs)
        drifted_rep = await mgr.merge_back(wt_rep_drift)
    assert drifted_rep.status == "failed" and "docs" in drifted_rep.detail
    assert (proj_rep_drift / "docs").read_text(encoding="utf-8") == "external-file\n"
    await mgr.remove(wt_rep_drift)

    # 6. Rollback in _land_copy preserves a file edited to v3 by the user AFTER apply_copy_changes wrote v2,
    #    reporting it in left_changed and keeping backup copies.
    proj_rb = tmp_path / "rb_v3_proj"
    _write(proj_rb / "a.txt", "a-v1\n")
    _write(proj_rb / "b.txt", "b-v1\n")
    wt_rb = await mgr.create(proj_rb, tmp_path / "wt" / "rb_v3_1")
    _write(wt_rb.path / "a.txt", "a-v2\n")
    _write(wt_rb.path / "b.txt", "b-v2\n")
    injected_rb = {"done": False}

    def edit_both_before_b(project_dir: Path, expected: Any) -> list[str]:
        if not injected_rb["done"] and list(expected.keys()) == ["b.txt"]:
            injected_rb["done"] = True
            _write(project_dir / "a.txt", "a-user-v3\n")
            _write(project_dir / "b.txt", "b-user-v3\n")
        return orig_verify(project_dir, expected)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "verify_project_unchanged", edit_both_before_b)
        rb_res = await mgr.merge_back(wt_rb)
    assert rb_res.status == "failed" and "a.txt" in rb_res.left_changed and rb_res.kept_copies
    assert (proj_rb / "a.txt").read_text(encoding="utf-8") == "a-user-v3\n"
    assert (proj_rb / "b.txt").read_text(encoding="utf-8") == "b-user-v3\n"
    await mgr.remove(wt_rb)

    # 6b. Replacing file `d` with `d/a` then user editing `d/a` before a later file drifts:
    #     rollback must NOT restore old file `d` over directory `d/` (preserving newer `d/a` + backup).
    proj_rb_anc = tmp_path / "rb_anc_proj"
    _write(proj_rb_anc / "d", "old-file-d\n")
    _write(proj_rb_anc / "z.txt", "z-v1\n")
    wt_rb_anc = await mgr.create(proj_rb_anc, tmp_path / "wt" / "rb_anc1")
    (wt_rb_anc.path / "d").unlink()
    _write(wt_rb_anc.path / "d" / "a", "new-d-a-v2\n")
    _write(wt_rb_anc.path / "z.txt", "z-v2\n")
    injected_anc = {"done": False}

    def edit_da_and_z_before_z(project_dir: Path, expected: Any) -> list[str]:
        if not injected_anc["done"] and list(expected.keys()) == ["z.txt"]:
            injected_anc["done"] = True
            _write(project_dir / "d" / "a", "user-newer-d-a-v3\n")
            _write(project_dir / "z.txt", "z-user-v3\n")
        return orig_verify(project_dir, expected)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "verify_project_unchanged", edit_da_and_z_before_z)
        rb_anc_res = await mgr.merge_back(wt_rb_anc)
    assert rb_anc_res.status == "failed" and rb_anc_res.kept_copies
    assert "d/a" in rb_anc_res.left_changed and "d" in rb_anc_res.left_changed
    assert (proj_rb_anc / "d" / "a").read_text(encoding="utf-8") == "user-newer-d-a-v3\n"
    assert (proj_rb_anc / "z.txt").read_text(encoding="utf-8") == "z-user-v3\n"
    await mgr.remove(wt_rb_anc)

    # 7. forget_gone allows cleanup when landing_intent.json is already finalized in base_manifest.json,
    #    and _remove_what_is_left returns False (incomplete) when copy_matches_identity returns "unknown".
    proj_fin = tmp_path / "fin_intent_proj"
    _write(proj_fin / "f.txt", "v1\n")
    wt_fin = await mgr.create(proj_fin, tmp_path / "wt" / "fin_intent1")
    _write(wt_fin.path / "f.txt", "v2\n")
    assert (await mgr.merge_back(wt_fin)).status == "landed"
    meta_fin = _copy_trees.copy_meta_dir(wt_fin.path)
    base_fin = _copy_trees.read_base_manifest(wt_fin.path)
    assert base_fin is not None
    (meta_fin / "pending").mkdir(parents=True, exist_ok=True)
    (meta_fin / "pending" / "landing_intent.json").write_text(
        json.dumps({"status": "applying", "digest": base_fin["digest"]}), encoding="utf-8"
    )
    _copy_trees.remove_tree_safe(wt_fin.path)
    await mgr.forget_gone(proj_fin, wt_fin.path, wt_fin.id, token=wt_fin.token)
    assert not meta_fin.exists()

    host_u = make_host(tmp_path / "data_unknown", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        proj_unk = tmp_path / "unk_proj"
        _write(proj_unk / "u.txt", "u\n")
        wt_unk = await host_u.task_agents.worktrees.create(proj_unk, host_u.paths.worktree_dir("unk1"))
        await host_u.ledger.add_tree(
            id=wt_unk.id,
            project="Unk",
            project_dir=str(proj_unk),
            repo_root="",
            path=str(wt_unk.path),
            workdir=str(wt_unk.workdir),
            token=wt_unk.token,
            state="unlanded",
            reason="stopped",
            lanlan_name="Lan",
        )
        shutil.rmtree(proj_unk)
        row_unk = await host_u.ledger.get_tree(wt_unk.id)
        assert row_unk is not None
        with monkeypatch.context() as mp:
            mp.setattr(_copy_trees, "copy_matches_identity", lambda *_a, **_kw: "unknown")
            assert await host_u.task_agents._remove_what_is_left(row_unk) is False
        assert wt_unk.path.is_dir() and _copy_trees.copy_meta_dir(wt_unk.path).is_dir()
    finally:
        await host_u.shutdown()


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git >= 2.38 required")
async def test_round19_coderabbit_git_and_tree_work_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify live dep-link prompt check, pr_pending WorkingFiles/expiry guards, and explicit conflict target persistence."""
    local, _bare, _other = _make_repo_with_remote(tmp_path / "r19_git")
    _write(local / ".gitignore", "node_modules/\n")
    _git(local, "add", ".gitignore")
    _git(local, "commit", "-q", "--no-gpg-sign", "-m", "ignore node_modules")
    _git(local, "push", "-q", "origin", "main")
    _write(local / "node_modules" / "pkg" / "index.js", "module.exports = 1;\n")

    host = make_host(tmp_path / "data_r19_git", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        # 1. Replacing a cached dependency link with a real directory drops it from _tree_said prompt.
        wt_dep = await host.task_agents.worktrees.create(local, host.paths.worktree_dir("r19dep1"))
        opened = await host.open_session("Lan", name="R19", workdir=str(local))
        comm, _ = await host.ledger.create(
            lanlan_name="Lan", title="work", dispatch_text="work", user_text="work",
            source="task_agent", route="task_agent", session_id=opened["session_id"],
        )
        await host.ledger.add_tree(
            id=wt_dep.id,
            commission_id=comm.id,
            session_id=opened["session_id"],
            project="R19",
            project_dir=str(local),
            repo_root=str(wt_dep.repo_root),
            path=str(wt_dep.path),
            workdir=str(wt_dep.workdir),
            token=wt_dep.token,
            state="active",
            reason="",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt_dep.id] = wt_dep
        host.task_agents._tree_of[comm.id] = wt_dep.id
        assert "outside any shared dependency link" in await host.task_agents._tree_said(comm)
        _copy_trees.remove_dir_link(wt_dep.path / "node_modules")
        _write(wt_dep.path / "node_modules" / "local.js", "export const x = 1;\n")
        said_after_replace = await host.task_agents._tree_said(comm)
        assert "install what you need there" in said_after_replace
        assert "outside any shared dependency link" not in said_after_replace
        await host.task_agents.worktrees.remove(wt_dep)

        # 2. When pr_pending is True, WorkingFiles landing refuses BEFORE touching project files
        #    and expire_tree skips deletion (both on True and on fail-closed error).
        wt_pr = await host.task_agents.worktrees.create(
            local, host.paths.worktree_dir("r19pr1"), RemoteDefaultBranch(fetch=False)
        )
        _write(wt_pr.path / "a.txt", "pr-change\nline2\nline3\nline4\nline5\n")
        orig_a = (local / "a.txt").read_text(encoding="utf-8")

        async def fail_pr(_req: PRRequest) -> PRInfo:
            raise RuntimeError("transient github 503")

        pr_fail = await host.task_agents.worktrees.merge_back(
            wt_pr, PullRequest(title="Pending PR", branch="feat/r19-pending", remote="origin", base_branch="main", create_pr=fail_pr)
        )
        assert pr_fail.status == "failed"
        assert await host.task_agents.worktrees.has_pending_delivery(wt_pr) is True
        await host.ledger.add_tree(
            id=wt_pr.id,
            project="R19",
            project_dir=str(local),
            repo_root=str(wt_pr.repo_root),
            path=str(wt_pr.path),
            workdir=str(wt_pr.workdir),
            token=wt_pr.token,
            state="unlanded",
            reason="failed",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt_pr.id] = wt_pr
        _write(wt_pr.path / "extra.txt", "must-not-write-to-project\n")
        wf_refused = await host.land_worktree(wt_pr.id)
        assert wf_refused["status"] == "failed" and "pending pull request" in wf_refused["detail"]
        assert not (local / "extra.txt").exists() and (local / "a.txt").read_text(encoding="utf-8") == orig_a
        assert wt_pr.path.is_dir()

        exp_res = await host.task_agents.expire_tree(wt_pr.id, until=time.time() + 3600)
        assert exp_res == {"expired": False, "reason": "pending_delivery"}
        assert wt_pr.path.is_dir()
        await host.task_agents.worktrees.remove(wt_pr)

        # 3. After explicit branch conflict preparation, retrying without `landing` (WorkingFiles)
        #    or with another branch is refused (never returns unchanged or deletes the worktree).
        wt_cf = await host.task_agents.worktrees.create(
            local, host.paths.worktree_dir("r19cf1"), RemoteDefaultBranch(fetch=False)
        )
        _write(wt_cf.path / "a.txt", "branch-v1\nline2\nline3\nline4\nline5\n")
        assert (await host.task_agents.worktrees.merge_back(wt_cf, BranchCommit(branch="feat/r19-cf", message="v1"))).status == "landed"
        ext = tmp_path / "ext_r19_cf"
        _git(local, "worktree", "add", "-q", str(ext), "feat/r19-cf")
        _write(ext / "a.txt", "branch-v2\nline2\nline3\nline4\nline5\n")
        _git(ext, "add", "a.txt")
        _git(ext, "commit", "-q", "--no-gpg-sign", "-m", "ext v2")
        _git(local, "worktree", "remove", "--force", str(ext))
        _write(wt_cf.path / "a.txt", "wt-v2\nline2\nline3\nline4\nline5\n")
        await host.ledger.add_tree(
            id=wt_cf.id,
            project="R19",
            project_dir=str(local),
            repo_root=str(wt_cf.repo_root),
            path=str(wt_cf.path),
            workdir=str(wt_cf.workdir),
            token=wt_cf.token,
            state="unlanded",
            reason="conflict",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt_cf.id] = wt_cf
        cf_ans = await host.land_worktree(wt_cf.id, landing=BranchCommit(branch="feat/r19-cf", message="v2"))
        assert cf_ans["status"] == "conflict" and cf_ans["resolving"] is False
        # Resolve back to original project content: default WorkingFiles retry MUST be refused, not unchanged!
        _write(wt_cf.path / "a.txt", orig_a)
        no_target = await host.land_worktree(wt_cf.id)
        assert no_target["status"] == "failed" and "feat/r19-cf" in no_target["detail"]
        assert wt_cf.path.is_dir()
        wrong_target = await host.land_worktree(wt_cf.id, landing=BranchCommit(branch="feat/other", message="wrong"))
        assert wrong_target["status"] == "failed" and "feat/r19-cf" in wrong_target["detail"]
        right_target = await host.land_worktree(wt_cf.id, landing=BranchCommit(branch="feat/r19-cf", message="resolved"))
        assert right_target["status"] == "landed", right_target
        assert _git(local, "show", "feat/r19-cf:a.txt") == orig_a
    finally:
        await host.shutdown()


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git >= 2.38 required")
async def test_round20_pending_conflict_strategy_remote_and_restart_reconcile(tmp_path: Path) -> None:
    """Verify pending explicit conflict guards strategy/remote/base and survives restart reconcile when target version is chosen."""
    local, bare, _other = _make_repo_with_remote(tmp_path / "r20_pr_cf")
    upstream_bare = tmp_path / "r20_upstream.git"
    _git(tmp_path, "init", "-q", "--bare", str(upstream_bare))
    _git(local, "remote", "add", "upstream", str(upstream_bare))
    _git(local, "push", "-q", "upstream", "main")
    _git(upstream_bare, "symbolic-ref", "HEAD", "refs/heads/main")

    data_dir = tmp_path / "data_r20_cf"
    host = make_host(data_dir, None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    try:
        # 1. PR conflict on an owned local branch -> user picks target branch's exact version (no diff left).
        wt = await host.task_agents.worktrees.create(
            local, host.paths.worktree_dir("r20prcf"), RemoteDefaultBranch(fetch=False)
        )
        _write(wt.path / "a.txt", "branch-v1\nline2\nline3\nline4\nline5\n")
        assert (
            await host.task_agents.worktrees.merge_back(wt, BranchCommit(branch="feat/r20-pr", message="v1"))
        ).status == "landed"
        ext = tmp_path / "ext_r20_pr"
        _git(local, "worktree", "add", "-q", str(ext), "feat/r20-pr")
        target_text = "branch-v2\nline2\nline3\nline4\nline5\n"
        _write(ext / "a.txt", target_text)
        _git(ext, "add", "a.txt")
        _git(ext, "commit", "-q", "--no-gpg-sign", "-m", "ext v2")
        _git(local, "worktree", "remove", "--force", str(ext))
        _write(wt.path / "a.txt", "wt-v2\nline2\nline3\nline4\nline5\n")
        await host.ledger.add_tree(
            id=wt.id,
            project="R20",
            project_dir=str(local),
            repo_root=str(wt.repo_root),
            path=str(wt.path),
            workdir=str(wt.workdir),
            token=wt.token,
            state="unlanded",
            reason="conflict",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt.id] = wt

        pr_calls: list[PRRequest] = []

        async def create_pr_ok(req: PRRequest) -> PRInfo:
            pr_calls.append(req)
            return PRInfo(url="https://example.test/org/repo/pull/20", number=20)

        pr_target = PullRequest(
            title="R20 PR",
            branch="feat/r20-pr",
            remote="origin",
            base_branch="main",
            create_pr=create_pr_ok,
        )
        cf_ans = await host.land_worktree(wt.id, landing=pr_target)
        assert cf_ans["status"] == "conflict" and cf_ans["resolving"] is False

        # Resolve conflict by choosing the target branch's exact content: has_changes becomes False.
        _write(wt.path / "a.txt", target_text)
        assert await host.task_agents.worktrees.has_changes(wt) is False
        assert await host.task_agents.worktrees.has_pending_delivery(wt) is True

        # Restart reconciliation AND expiry MUST keep the worktree instead of deleting it!
        rec = await host.task_agents.reconcile_trees()
        assert wt.id in rec["kept"] and wt.id not in rec["removed"]
        assert wt.path.is_dir()
        exp = await host.task_agents.expire_tree(wt.id, until=time.time() + 3600)
        assert exp == {"expired": False, "reason": "pending_delivery"}
        assert wt.path.is_dir()

        # Retrying with same branch under wrong strategy, remote, or base MUST be refused.
        for bad_landing in (
            None,
            BranchCommit(branch="feat/r20-pr", message="local downgrade"),
            BranchCommit(branch="feat/r20-pr", remote="origin", message="branch downgrade"),
            PullRequest(
                title="R20 PR",
                branch="feat/r20-pr",
                remote="upstream",
                base_branch="main",
                create_pr=create_pr_ok,
            ),
            PullRequest(
                title="R20 PR",
                branch="feat/r20-pr",
                remote="origin",
                base_branch="release",
                create_pr=create_pr_ok,
            ),
        ):
            refused = await host.land_worktree(wt.id, landing=bad_landing)
            assert refused["status"] == "failed", (bad_landing, refused)
            assert "feat/r20-pr" in refused["detail"], (bad_landing, refused)
            assert wt.path.is_dir()
        assert not pr_calls

        # Retrying with the original PullRequest target pushes the branch, creates the PR, and cleans up.
        ok = await host.land_worktree(wt.id, landing=pr_target)
        assert ok["status"] == "landed" and ok["pr_url"] == "https://example.test/org/repo/pull/20", ok
        assert len(pr_calls) == 1 and pr_calls[0].remote == "origin" and pr_calls[0].branch == "feat/r20-pr"
        assert _git(bare, "show", "refs/heads/feat/r20-pr:a.txt") == target_text
        assert not wt.path.exists()

        # 2. When no branch existed yet (synthetic dirty CurrentState vs HEAD conflict) and user picks HEAD,
        #    restart reconcile keeps the worktree and retrying the original PR target cleanly clears pending state.
        head_a = (local / "a.txt").read_text(encoding="utf-8")
        _write(local / "a.txt", "dirty-local\nline2\nline3\nline4\nline5\n")
        wt2 = await host.task_agents.worktrees.create(local, host.paths.worktree_dir("r20dirtcf"))
        _write(wt2.path / "a.txt", "wt-from-dirty\nline2\nline3\nline4\nline5\n")
        await host.ledger.add_tree(
            id=wt2.id,
            project="R20",
            project_dir=str(local),
            repo_root=str(wt2.repo_root),
            path=str(wt2.path),
            workdir=str(wt2.workdir),
            token=wt2.token,
            state="unlanded",
            reason="conflict",
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt2.id] = wt2
        pr_target2 = PullRequest(
            title="R20 Dirty PR",
            branch="feat/r20-dirty",
            remote="origin",
            base_branch="main",
            create_pr=create_pr_ok,
        )
        cf2 = await host.land_worktree(wt2.id, landing=pr_target2)
        assert cf2["status"] == "conflict" and cf2["resolving"] is False
        _write(wt2.path / "a.txt", head_a)
        assert await host.task_agents.worktrees.has_changes(wt2) is False
        assert await host.task_agents.worktrees.has_pending_delivery(wt2) is True
        rec2 = await host.task_agents.reconcile_trees()
        assert wt2.id in rec2["kept"] and wt2.path.is_dir()
        ok2 = await host.land_worktree(wt2.id, landing=pr_target2)
        assert ok2["status"] == "unchanged" and not ok2.get("pending_delivery"), ok2
        assert not wt2.path.exists()
    finally:
        await host.shutdown()


async def test_round20_codex_copy_rollback_hardlink_structural_and_console_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Codex Round-20 fixes: rollback preserves concurrent dir descendants, hard links stay isolated, structural clashes block landing, and console/sidecar binary resolution works."""
    mgr = WorktreeManager()

    # 1. File `d` replaced by `d/a`, concurrent user file `d/user-data` created before failure:
    #    rollback must remove `d/a` but preserve `d/user-data`, report `d` in left_changed, and keep backup.
    proj_conc = tmp_path / "r20_conc_dir"
    _write(proj_conc / "d", "orig-d\n")
    _write(proj_conc / "z.txt", "orig-z\n")
    wt_conc = await mgr.create(proj_conc, tmp_path / "copies" / "r20_conc")
    (wt_conc.path / "d").unlink()
    _write(wt_conc.path / "d" / "a", "new-a\n")
    _write(wt_conc.path / "z.txt", "new-z\n")

    orig_apply = _copy_trees.apply_copy_changes

    def fail_after_dir_write(project_dir: Path, changes: Any, merged_entries: Any, merged_contents: Any, **kw: Any) -> None:
        changes_list = list(changes)
        first = [c for c in changes_list if c[0] != "z.txt"]
        orig_apply(project_dir, first, merged_entries, merged_contents, **kw)
        _write(project_dir / "d" / "user-data", "concurrent-user-file\n")
        raise OSError("simulated late write failure")

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "apply_copy_changes", fail_after_dir_write)
        rb_res = await mgr.merge_back(wt_conc)
    assert rb_res.status == "failed"
    assert "d" in rb_res.left_changed and rb_res.kept_copies
    assert not (proj_conc / "d" / "a").exists()
    assert (proj_conc / "d" / "user-data").read_text(encoding="utf-8") == "concurrent-user-file\n"
    await mgr.remove(wt_conc)

    # 2. Hard-linked project files: editing only `a.txt` in copy must replace `a.txt` atomically
    #    without modifying its hard-linked sibling `b.txt`.
    proj_hl = tmp_path / "r20_hardlink"
    _write(proj_hl / "a.txt", "shared-v1\n")
    os.link(proj_hl / "a.txt", proj_hl / "b.txt")
    wt_hl = await mgr.create(proj_hl, tmp_path / "copies" / "r20_hl")
    _write(wt_hl.path / "a.txt", "edited-only-a\n")
    hl_res = await mgr.merge_back(wt_hl)
    assert hl_res.status == "landed"
    assert (proj_hl / "a.txt").read_text(encoding="utf-8") == "edited-only-a\n"
    assert (proj_hl / "b.txt").read_text(encoding="utf-8") == "shared-v1\n"
    assert os.stat(proj_hl / "a.txt").st_ino != os.stat(proj_hl / "b.txt").st_ino
    await mgr.remove(wt_hl)

    # 2b. Concurrent user save during temp-file write in apply_copy_changes is caught BEFORE
    #     os.replace so the newer user save is preserved instead of overwritten.
    proj_race = tmp_path / "r21_tmp_race"
    _write(proj_race / "a.txt", "v1\n")
    wt_race = await mgr.create(proj_race, tmp_path / "copies" / "r21_race")
    _write(wt_race.path / "a.txt", "copy-v2\n")
    orig_replace = os.replace
    orig_fdopen = os.fdopen
    injected_open = {"done": False}

    def save_during_tmp_write(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = orig_fdopen(fd, mode, *args, **kwargs)
        if not injected_open["done"] and mode == "wb":
            injected_open["done"] = True
            _write(proj_race / "a.txt", "user-newer-v3\n")
        return fh

    with monkeypatch.context() as mp:
        mp.setattr(os, "fdopen", save_during_tmp_write)
        race_res = await mgr.merge_back(wt_race)
    assert injected_open["done"] is True
    assert race_res.status == "failed" and "changed" in race_res.detail
    assert (proj_race / "a.txt").read_text(encoding="utf-8") == "user-newer-v3\n"
    await mgr.remove(wt_race)

    # 3. Structural clash: project adds file `d` while copy adds `d/a`.
    #    prepare_conflicts must preserve project's `d` as `d.nekopower-conflict` and block immediate retry.
    proj_st = tmp_path / "r20_structural"
    _write(proj_st / "base.txt", "ok\n")
    wt_st = await mgr.create(proj_st, tmp_path / "copies" / "r20_st")
    _write(proj_st / "d", "project-file-d\n")
    _write(wt_st.path / "d" / "a", "copy-file-da\n")
    st_cf = await mgr.merge_back(wt_st)
    assert st_cf.status == "conflict" and "d" in st_cf.conflicts and "d/a" in st_cf.conflicts
    wt_st = await mgr.prepare_conflicts(wt_st, st_cf)
    assert (wt_st.path / "d.nekopower-conflict").read_text(encoding="utf-8") == "project-file-d\n"
    assert (wt_st.path / "d" / "a").read_text(encoding="utf-8") == "copy-file-da\n"
    # Immediate retry without resolving MUST stay blocked and must NOT delete project's `d`.
    st_retry = await mgr.merge_back(wt_st)
    assert st_retry.status == "conflict" and "d" in st_retry.conflicts
    assert (proj_st / "d").read_text(encoding="utf-8") == "project-file-d\n"
    # Choosing project's file `d` refuses if an unowned file exists under `d/`, then restores manual
    # edits in `d/a` if os.replace fails mid-resolution, and finally succeeds once clean.
    _write(wt_st.path / "d" / "a", "manually-edited-da\n")
    _write(wt_st.path / "d" / "unowned.txt", "keep-me\n")
    with pytest.raises(WorktreeError, match="unowned entry"):
        await mgr.resolve_conflict(wt_st, "d", choose="project")
    assert (wt_st.path / "d" / "unowned.txt").is_file() and (wt_st.path / "d" / "a").is_file()
    (wt_st.path / "d" / "unowned.txt").unlink()

    orig_link = os.link
    orig_open_os = os.open

    def fail_link_d(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if str(dst).endswith(os.sep + "d") and ".tmp" in str(src):
            raise OSError(errno.EPERM, "simulated link unsupported")
        orig_link(src, dst, *args, **kwargs)

    def fail_open_d(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if os.fspath(path).endswith(os.sep + "d") and (flags & os.O_EXCL):
            raise OSError("simulated replace failure")
        return orig_open_os(path, flags, mode, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", fail_link_d)
        mp.setattr(os, "open", fail_open_d)
        with pytest.raises(WorktreeError, match="simulated replace failure"):
            await mgr.resolve_conflict(wt_st, "d", choose="project")
    assert (wt_st.path / "d" / "a").read_text(encoding="utf-8") == "manually-edited-da\n"
    assert (wt_st.path / "d.nekopower-conflict").read_text(encoding="utf-8") == "project-file-d\n"
    await mgr.resolve_conflict(wt_st, "d", choose="project")
    assert (wt_st.path / "d").read_text(encoding="utf-8") == "project-file-d\n"
    assert not (wt_st.path / "d.nekopower-conflict").exists()
    st_done = await mgr.merge_back(wt_st)
    assert st_done.status == "unchanged" and (proj_st / "d").read_text(encoding="utf-8") == "project-file-d\n"
    await mgr.remove(wt_st)

    # 3b. Structural clash resolved in favor of copy's `d/a` by deleting `d.nekopower-conflict` sidecar.
    proj_st2 = tmp_path / "r20_structural_wt"
    _write(proj_st2 / "base.txt", "ok\n")
    wt_st2 = await mgr.create(proj_st2, tmp_path / "copies" / "r20_st2")
    _write(proj_st2 / "d", "project-file-d\n")
    _write(wt_st2.path / "d" / "a", "copy-file-da\n")
    wt_st2 = await mgr.prepare_conflicts(wt_st2, await mgr.merge_back(wt_st2))
    (wt_st2.path / "d.nekopower-conflict").unlink()
    st2_done = await mgr.merge_back(wt_st2)
    assert st2_done.status == "landed"
    assert (proj_st2 / "d" / "a").read_text(encoding="utf-8") == "copy-file-da\n"
    assert not (proj_st2 / "d.nekopower-conflict").exists()
    await mgr.remove(wt_st2)

    # 3c. Full directory state preserved in structural clash: baseline has d/a.txt + d/b.txt,
    #     project edits only d/a.txt while copy replaces d/ with file d.
    #     Choosing project preserves both d/a.txt and untouched d/b.txt (plus unowned user file),
    #     and choosing worktree replaces d/ cleanly with file d.
    for chosen_side in ("project", "worktree"):
        proj_fd_full = tmp_path / f"r21_full_dir_{chosen_side}"
        _write(proj_fd_full / "d" / "a.txt", "base-a\n")
        _write(proj_fd_full / "d" / "b.txt", "base-b\n")
        wt_fd_full = await mgr.create(proj_fd_full, tmp_path / "copies" / f"r21_fd_{chosen_side}")
        _write(proj_fd_full / "d" / "a.txt", "proj-a-v2\n")
        shutil.rmtree(wt_fd_full.path / "d")
        _write(wt_fd_full.path / "d", "copy-file-d\n")
        cf_full = await mgr.merge_back(wt_fd_full)
        assert cf_full.status == "conflict" and {"d", "d/a.txt", "d/b.txt"} <= set(cf_full.conflicts)
        wt_fd_full = await mgr.prepare_conflicts(wt_fd_full, cf_full)
        assert (wt_fd_full.path / "d" / "a.txt").read_text(encoding="utf-8") == "proj-a-v2\n"
        assert (wt_fd_full.path / "d" / "b.txt").read_text(encoding="utf-8") == "base-b\n"
        assert (wt_fd_full.path / "d.nekopower-conflict").read_text(encoding="utf-8") == "copy-file-d\n"
        if chosen_side == "project":
            # Even if d/b.txt was removed and an unowned user file exists, choosing project restores
            # d/b.txt while preserving the unowned file so d/b.txt is never deleted on next landing.
            (wt_fd_full.path / "d" / "b.txt").unlink()
            _write(wt_fd_full.path / "d" / "user.txt", "keep-user\n")
            await mgr.resolve_conflict(wt_fd_full, "d", choose="project")
            assert (wt_fd_full.path / "d" / "b.txt").read_text(encoding="utf-8") == "base-b\n"
            assert (wt_fd_full.path / "d" / "user.txt").read_text(encoding="utf-8") == "keep-user\n"
            landed_full = await mgr.merge_back(wt_fd_full)
            assert landed_full.status == "landed"
            assert (proj_fd_full / "d" / "b.txt").read_text(encoding="utf-8") == "base-b\n"
            assert (proj_fd_full / "d" / "user.txt").read_text(encoding="utf-8") == "keep-user\n"
        else:
            await mgr.resolve_conflict(wt_fd_full, "d", choose="worktree")
            assert (wt_fd_full.path / "d").read_text(encoding="utf-8") == "copy-file-d\n"
            landed_full = await mgr.merge_back(wt_fd_full)
            assert landed_full.status == "landed"
            assert (proj_fd_full / "d").read_text(encoding="utf-8") == "copy-file-d\n"
        await mgr.remove(wt_fd_full)

    # 3d. Rollback exception in _land_copy preserves kept_copies backup on disk instead of deleting it.
    proj_rb_exc = tmp_path / "r21_rb_exc"
    _write(proj_rb_exc / "a.txt", "orig-a\n")
    wt_rb_exc = await mgr.create(proj_rb_exc, tmp_path / "copies" / "r21_rb_exc")
    _write(wt_rb_exc.path / "a.txt", "new-a\n")

    def boom_restore(*_a: Any, **_kw: Any) -> list[str]:
        raise RuntimeError("simulated restore boom")

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "verify_copy_changes", lambda *_a, **_kw: False)
        mp.setattr(worktrees, "_restore", boom_restore)
        res_boom = await mgr.merge_back(wt_rb_exc)
    assert res_boom.status == "failed" and res_boom.kept_copies
    assert Path(res_boom.kept_copies).is_dir()
    assert "putting back failed" in res_boom.detail
    shutil.rmtree(res_boom.kept_copies, ignore_errors=True)
    await mgr.remove(wt_rb_exc)

    # 3e. Sidecar allocation rejects a skipped/linked ancestor directory upfront instead of looping.
    proj_jl = tmp_path / "r21_junc_loop"
    ext_target = tmp_path / "r21_ext_target"
    _write(proj_jl / "d" / "a.txt", "base\n")
    _write(ext_target / "secret.txt", "outside\n")
    wt_jl = await mgr.create(proj_jl, tmp_path / "copies" / "r21_jl")
    _write(proj_jl / "d" / "a.txt", "project-edited\n")
    shutil.rmtree(wt_jl.path / "d")
    _copy_trees.make_dir_link(ext_target, wt_jl.path / "d")
    cf_jl = await mgr.merge_back(wt_jl)
    assert cf_jl.status == "conflict"
    with pytest.raises(WorktreeError, match="skipped or linked directory|directory link"):
        await mgr.prepare_conflicts(wt_jl, cf_jl)
    _copy_trees.remove_dir_link(wt_jl.path / "d")
    await mgr.remove(wt_jl)

    # 4. Binary conflict resolution via BOTH console endpoint (`POST /console/worktrees/{id}/resolve-conflict`)
    #    AND task-agent sidecar removal (keeping copy's exact binary bytes without modifying them).
    from fastapi import FastAPI
    from app.agent_server.api_console import TOKEN_HEADER, build_console_router

    proj_bin = tmp_path / "r20_bin_console"
    (proj_bin / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_bin / "img.bin").write_bytes(b"\x00\x01base")
    host = make_host(tmp_path / "data_r20_bin", None, task_agent_model=fake_model, decision_llm=FakeDecisionLLM())
    token = "r20-console-token"
    headers = {TOKEN_HEADER: token}
    app = FastAPI()
    app.include_router(build_console_router(lambda: asyncio.sleep(0, result=host), lambda: token))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent.test")
    try:
        # 4a. Console API resolves binary conflict choosing `worktree` and then `/land` succeeds.
        wt_b1 = await host.task_agents.worktrees.create(proj_bin, host.paths.worktree_dir("r20bin1"))
        (proj_bin / "img.bin").write_bytes(b"\x00\x02project")
        (wt_b1.path / "img.bin").write_bytes(b"\x00\x03worktree")
        clash1 = await host.task_agents.worktrees.merge_back(wt_b1)
        assert clash1.status == "conflict"
        wt_b1 = await host.task_agents.worktrees.prepare_conflicts(wt_b1, clash1)
        assert (wt_b1.path / "img.bin.nekopower-conflict").read_bytes() == b"\x00\x02project"
        await host.ledger.add_tree(
            id=wt_b1.id,
            project="R20Bin",
            project_dir=str(proj_bin),
            repo_root=str(wt_b1.repo_root),
            path=str(wt_b1.path),
            workdir=str(wt_b1.workdir),
            token=wt_b1.token,
            state="unlanded",
            reason="conflict",
            conflicts=("img.bin",),
            lanlan_name="Lan",
        )
        host.task_agents._tree_handles[wt_b1.id] = wt_b1
        # Rewriting identical copy bytes while `.nekopower-conflict` remains is still blocked.
        (wt_b1.path / "img.bin").write_bytes(b"\x00\x03worktree")
        still = await client.post(f"/console/worktrees/{wt_b1.id}/land", headers=headers)
        assert still.status_code == 200 and still.json()["status"] == "conflict"
        # Invalid choice returns 400.
        bad = await client.post(
            f"/console/worktrees/{wt_b1.id}/resolve-conflict",
            headers=headers,
            json={"path": "img.bin", "choose": "invalid"},
        )
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_resolution"
        # Valid console resolution chooses `worktree`, removes sidecar, clears conflicts, and lands cleanly.
        res_api = await client.post(
            f"/console/worktrees/{wt_b1.id}/resolve-conflict",
            headers=headers,
            json={"path": "img.bin", "choose": "worktree"},
        )
        assert res_api.status_code == 200, res_api.text
        assert res_api.json()["resolved"] is True and res_api.json()["conflicts"] == []
        assert not (wt_b1.path / "img.bin.nekopower-conflict").exists()
        landed1 = await client.post(f"/console/worktrees/{wt_b1.id}/land", headers=headers)
        assert landed1.status_code == 200 and landed1.json()["status"] == "landed", landed1.text
        assert (proj_bin / "img.bin").read_bytes() == b"\x00\x03worktree"
        assert not (proj_bin / "img.bin.nekopower-conflict").exists()

        # 4b. Task-agent flow: deleting `.nekopower-conflict` sidecar explicitly accepts the unchanged
        #     copy binary without requiring modifying the binary file's bytes.
        wt_b2 = await host.task_agents.worktrees.create(proj_bin, host.paths.worktree_dir("r20bin2"))
        (proj_bin / "img.bin").write_bytes(b"\x00\x04project2")
        (wt_b2.path / "img.bin").write_bytes(b"\x00\x05worktree2")
        wt_b2 = await host.task_agents.worktrees.prepare_conflicts(
            wt_b2, await host.task_agents.worktrees.merge_back(wt_b2)
        )
        assert (wt_b2.path / "img.bin.nekopower-conflict").read_bytes() == b"\x00\x04project2"
        (wt_b2.path / "img.bin.nekopower-conflict").unlink()
        landed2 = await host.task_agents.worktrees.merge_back(wt_b2)
        assert landed2.status == "landed"
        assert (proj_bin / "img.bin").read_bytes() == b"\x00\x05worktree2"
        assert not (proj_bin / "img.bin.nekopower-conflict").exists()
        await host.task_agents.worktrees.remove(wt_b2)
    finally:
        await client.aclose()
        await host.shutdown()


async def test_round22_coderabbit_and_codex_copy_and_gh_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-22 fixes: hard-link-safe conflict prep, incomplete-write rollback guard, incompatible child rejection, deferred backup cleanup, dir-link staging, and host-qualified gh selectors."""
    mgr = WorktreeManager()

    # 1. Hard-linked file in working copy stays isolated from external hard link during prepare_conflicts.
    proj_hl = tmp_path / "r22_prep_hl"
    _write(proj_hl / "a.txt", "base\n")
    wt_hl = await mgr.create(proj_hl, tmp_path / "copies" / "r22_hl")
    _write(proj_hl / "a.txt", "project-edit\n")
    _write(wt_hl.path / "a.txt", "copy-edit\n")
    ext_link = tmp_path / "r22_external_hardlink.txt"
    os.link(wt_hl.path / "a.txt", ext_link)
    cf_hl = await mgr.merge_back(wt_hl)
    assert cf_hl.status == "conflict" and "a.txt" in cf_hl.conflicts
    wt_hl = await mgr.prepare_conflicts(wt_hl, cf_hl)
    assert "<<<<<<<" in (wt_hl.path / "a.txt").read_text(encoding="utf-8")
    assert ext_link.read_text(encoding="utf-8") == "copy-edit\n"
    assert os.stat(wt_hl.path / "a.txt").st_ino != os.stat(ext_link).st_ino
    await mgr.remove(wt_hl)

    # 2. Incomplete write failure (PermissionError at os.replace + concurrent user save) preserves
    #    the user's newer content instead of overwriting it with stale backup.
    proj_inc = tmp_path / "r22_incomplete_write"
    _write(proj_inc / "a.txt", "baseline-a\n")
    wt_inc = await mgr.create(proj_inc, tmp_path / "copies" / "r22_inc")
    _write(wt_inc.path / "a.txt", "copy-a\n")
    orig_replace = os.replace
    injected_perm = {"done": False}

    def save_and_fail_replace(src: Any, dst: Any) -> None:
        if not injected_perm["done"] and str(dst).endswith(os.sep + "a.txt") and ".tmp" in str(src):
            injected_perm["done"] = True
            _write(proj_inc / "a.txt", "user-concurrent-save\n")
            raise PermissionError("simulated locked destination")
        orig_replace(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", save_and_fail_replace)
        inc_res = await mgr.merge_back(wt_inc)
    assert injected_perm["done"] is True
    assert inc_res.status == "failed"
    assert (proj_inc / "a.txt").read_text(encoding="utf-8") == "user-concurrent-save\n"

    # 2b. Even if a partial mutation WAS recorded in mutated_paths without reaching completed_paths
    #     (e.g. failed after mutating or custom worker), _restore_owned_mutations verifies ownership
    #     and preserves a concurrent user save in left_changed + kept_copies.
    def partial_mutated_then_user_save(
        project_dir: Path,
        changes: Any,
        merged_entries: Any,
        merged_contents: Any,
        **kw: Any,
    ) -> None:
        mutated = kw.get("mutated_paths")
        if mutated is not None:
            mutated.append("a.txt")
        _write(project_dir / "a.txt", "user-newer-during-partial\n")
        raise PermissionError("simulated mid-write error")

    _write(proj_inc / "a.txt", "baseline-a\n")
    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "apply_copy_changes", partial_mutated_then_user_save)
        inc_res2 = await mgr.merge_back(wt_inc)
    assert inc_res2.status == "failed"
    assert "a.txt" in inc_res2.left_changed and inc_res2.kept_copies
    assert (proj_inc / "a.txt").read_text(encoding="utf-8") == "user-newer-during-partial\n"
    shutil.rmtree(inc_res2.kept_copies, ignore_errors=True)
    await mgr.remove(wt_inc)

    # 3. Structural conflict resolution rejects incompatible existing child entry type (e.g. empty dir
    #    where a file is expected) without clearing unresolved.json.
    proj_incompat = tmp_path / "r22_incompat_child"
    _write(proj_incompat / "d" / "a.txt", "base-a\n")
    _write(proj_incompat / "d" / "b.txt", "base-b\n")
    wt_incompat = await mgr.create(proj_incompat, tmp_path / "copies" / "r22_incompat")
    _write(proj_incompat / "d" / "a.txt", "proj-a-v2\n")
    shutil.rmtree(wt_incompat.path / "d")
    _write(wt_incompat.path / "d", "copy-file-d\n")
    cf_inc = await mgr.merge_back(wt_incompat)
    assert cf_inc.status == "conflict"
    wt_incompat = await mgr.prepare_conflicts(wt_incompat, cf_inc)
    (wt_incompat.path / "d" / "b.txt").unlink()
    (wt_incompat.path / "d" / "b.txt").mkdir()
    with pytest.raises(WorktreeError, match="incompatible non-file entry"):
        await mgr.resolve_conflict(wt_incompat, "d", choose="project")
    assert _copy_trees.unresolved_non_marker_conflicts(wt_incompat.path)
    assert (wt_incompat.path / "d.nekopower-conflict").is_file()
    (wt_incompat.path / "d" / "b.txt").rmdir()

    # 4. Failed unresolved.json commit after replacing structural directory restores the original
    #    directory (including manual edits) and sidecar instead of deleting the staged backup.
    _write(wt_incompat.path / "d" / "a.txt", "manual-edit-a\n")
    orig_unlink = os.unlink

    def fail_unresolved_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("unresolved.json"):
            raise OSError("simulated unresolved.json commit failure")
        orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_unresolved_unlink)
        with pytest.raises(WorktreeError, match="simulated unresolved.json commit failure"):
            await mgr.resolve_conflict(wt_incompat, "d", choose="worktree")
    assert (wt_incompat.path / "d").is_dir()
    assert (wt_incompat.path / "d" / "a.txt").read_text(encoding="utf-8") == "manual-edit-a\n"
    assert (wt_incompat.path / "d.nekopower-conflict").read_text(encoding="utf-8") == "copy-file-d\n"
    assert _copy_trees.unresolved_non_marker_conflicts(wt_incompat.path)
    # Retry cleanly once unresolved.json commit succeeds.
    await mgr.resolve_conflict(wt_incompat, "d", choose="worktree")
    assert (wt_incompat.path / "d").read_text(encoding="utf-8") == "copy-file-d\n"
    assert not (wt_incompat.path / "d.nekopower-conflict").exists()
    await mgr.remove(wt_incompat)

    # 5. Replacing a directory link (junction/symlink) in resolve_conflict renames the link aside so
    #    replacement failure restores the link intact, and success removes only the link without
    #    harming the external target directory.
    proj_dl = tmp_path / "r22_dir_link_resolve"
    ext_dir = tmp_path / "r22_ext_dir"
    _write(ext_dir / "keep.txt", "external-data\n")
    (proj_dl / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_dl / "img.bin").write_bytes(b"\x00base")
    wt_dl = await mgr.create(proj_dl, tmp_path / "copies" / "r22_dl")
    (proj_dl / "img.bin").write_bytes(b"\x00proj")
    (wt_dl.path / "img.bin").write_bytes(b"\x00copy")
    wt_dl = await mgr.prepare_conflicts(wt_dl, await mgr.merge_back(wt_dl))
    (wt_dl.path / "img.bin").unlink()
    _copy_trees.make_dir_link(ext_dir, wt_dl.path / "img.bin")

    orig_link_dl = os.link
    orig_open_dl = os.open

    def fail_link_img(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if str(dst).endswith(os.sep + "img.bin") and ".tmp" in str(src):
            raise OSError(errno.EPERM, "simulated link unsupported")
        orig_link_dl(src, dst, *args, **kwargs)

    def fail_open_img(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if os.fspath(path).endswith(os.sep + "img.bin") and (flags & os.O_EXCL):
            raise OSError("simulated dir-link replace failure")
        return orig_open_dl(path, flags, mode, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", fail_link_img)
        mp.setattr(os, "open", fail_open_img)
        with pytest.raises(WorktreeError, match="simulated dir-link replace failure"):
            await mgr.resolve_conflict(wt_dl, "img.bin", choose="project")
    assert _copy_trees.is_dir_link(wt_dl.path / "img.bin")
    assert (ext_dir / "keep.txt").read_text(encoding="utf-8") == "external-data\n"
    await mgr.resolve_conflict(wt_dl, "img.bin", choose="project")
    assert (wt_dl.path / "img.bin").read_bytes() == b"\x00proj"
    assert (ext_dir / "keep.txt").read_text(encoding="utf-8") == "external-data\n"
    await mgr.remove(wt_dl)

    # 6. _github_repo_from_remote_url always preserves host (including github.com) so inherited
    #    GH_HOST for Enterprise never hijacks github.com PR operations.
    assert WorktreeManager._github_repo_from_remote_url("git@GITHUB.COM:Org/Repo.git") == "github.com/Org/Repo"
    assert WorktreeManager._github_repo_from_remote_url("https://GITHUB.COM/Org/Repo.git") == "github.com/Org/Repo"
    assert WorktreeManager._github_repo_from_remote_url("ssh://git@github.com:22/Org/Repo.git") == "github.com/Org/Repo"
    assert WorktreeManager._github_repo_from_remote_url("git@GHE.Corp.Local:Team/App.git") == "ghe.corp.local/Team/App"

    # 7. On POSIX, tightening file permissions (0644 -> 0600) while apply_copy_changes stages a
    #    temp file triggers CopyProjectDrifted before os.replace instead of re-widening permissions.
    if sys.platform != "win32":
        proj_perm = tmp_path / "r22_posix_perm"
        _write(proj_perm / "secret.txt", "v1\n")
        os.chmod(proj_perm / "secret.txt", 0o644)
        wt_perm = await mgr.create(proj_perm, tmp_path / "copies" / "r22_perm")
        _write(wt_perm.path / "secret.txt", "v2\n")
        orig_fdopen = os.fdopen
        tightened = {"done": False}

        def tighten_mode_during_write(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            fh = orig_fdopen(fd, mode, *args, **kwargs)
            if not tightened["done"] and mode == "wb":
                tightened["done"] = True
                os.chmod(proj_perm / "secret.txt", 0o600)
            return fh

        with monkeypatch.context() as mp:
            mp.setattr(os, "fdopen", tighten_mode_during_write)
            perm_res = await mgr.merge_back(wt_perm)
        assert tightened["done"] is True
        assert perm_res.status == "failed" and "changed" in perm_res.detail
        assert stat.S_IMODE(os.lstat(proj_perm / "secret.txt").st_mode) == 0o600
        assert (proj_perm / "secret.txt").read_text(encoding="utf-8") == "v1\n"
        await mgr.remove(wt_perm)


async def test_round23_greptile_codex_and_coderabbit_copy_recovery_and_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-23 fixes: journaled resolve recovery, undo absent target on commit failure, in-copy backup cleanup guard, linked-ancestor rollback block, bounded sidecar filenames, and consistent applied POSIX modes."""
    mgr = WorktreeManager()

    # 1. Interrupted conflict resolution (host crash after moving target aside, before unresolved.json
    #    commits) persists rollback_incomplete.json with target binding, protects backup from
    #    has_changes/advance_copy_baseline, automatically restores unambiguous crashes (including
    #    cross-device in-copy `.bak` for target and sidecar), and fails closed on ambiguous crashes.
    proj_crash = tmp_path / "r23_crash_resolve"
    (proj_crash / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_crash / "img.bin").write_bytes(b"\x00base")
    wt_crash = await mgr.create(proj_crash, tmp_path / "copies" / "r23_crash")
    (proj_crash / "img.bin").write_bytes(b"\x00proj")
    (wt_crash.path / "img.bin").write_bytes(b"\x00copy")
    wt_crash = await mgr.prepare_conflicts(wt_crash, await mgr.merge_back(wt_crash))
    (wt_crash.path / "img.bin").write_bytes(b"\x00manual-edit")
    meta_crash = _copy_trees.copy_meta_dir(wt_crash.path)
    pending_crash = meta_crash / "pending"
    actual_merge_id = json.loads(
        (meta_crash / "conflicts" / "unresolved.json").read_text(encoding="utf-8")
    )["entries"]["img.bin"]["merge_id"]
    # 1a. Out-of-copy uncommitted crash: backup survives advance_copy_baseline and restores cleanly on retry.
    tx_dir = pending_crash / "resolve-bak-simulatedcrash"
    tx_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(wt_crash.path / "img.bin"), str(tx_dir / "target"))
    (tx_dir / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": actual_merge_id,
                "choose": "project",
                "copy_path": str(wt_crash.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_dir / "target"), "in_copy": False},
                "sidecar_backups": [],
            }
        ),
        encoding="utf-8",
    )
    assert _copy_trees._has_incomplete_rollback(meta_crash) is True
    assert await mgr.has_changes(wt_crash) is True
    # advance_copy_baseline must NOT delete resolve-bak-* directories.
    scan_now = _copy_trees.scan_copy_directory(
        wt_crash.path, dependency_dirs=(), max_file_bytes=settings.WORKTREE_UNTRACKED_MAX_BYTES, hash_files=True
    )
    _copy_trees.advance_copy_baseline(wt_crash.path, scan_now)
    assert (tx_dir / "target").read_bytes() == b"\x00manual-edit"
    assert (tx_dir / "rollback_incomplete.json").is_file()
    # Unambiguous crash recovery restores img.bin back into copy and keeps conflict blocking landing.
    recovered_merge = await mgr.merge_back(wt_crash)
    assert recovered_merge.status == "conflict" and "img.bin" in recovered_merge.conflicts
    assert (wt_crash.path / "img.bin").read_bytes() == b"\x00manual-edit"
    assert not tx_dir.exists()
    assert _copy_trees._has_incomplete_rollback(meta_crash) is False

    # 1b. Cross-device in-copy `.bak` uncommitted crash for BOTH target AND sidecar restores both cleanly.
    tx_xdev = pending_crash / "resolve-bak-simulatedxdev"
    tx_xdev.mkdir(parents=True, exist_ok=True)
    target_bak = wt_crash.path / ".nekopower-targetxdev.bak"
    sidecar_bak = wt_crash.path / ".nekopower-sidecarxdev.bak"
    shutil.move(str(wt_crash.path / "img.bin"), str(target_bak))
    shutil.move(str(wt_crash.path / "img.bin.nekopower-conflict"), str(sidecar_bak))
    (tx_xdev / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": actual_merge_id,
                "choose": "project",
                "copy_path": str(wt_crash.path),
                "target_backup": {"rel": "img.bin", "backup": str(target_bak), "in_copy": True},
                "sidecar_backups": [
                    {"rel": "img.bin.nekopower-conflict", "backup": str(sidecar_bak), "in_copy": True}
                ],
            }
        ),
        encoding="utf-8",
    )
    _copy_trees.recover_copy_conflict_resolutions(wt_crash.path)
    assert (wt_crash.path / "img.bin").read_bytes() == b"\x00manual-edit"
    assert (wt_crash.path / "img.bin.nekopower-conflict").read_bytes() == b"\x00proj"
    assert not target_bak.exists() and not sidecar_bak.exists() and not tx_xdev.exists()

    # 1c. Stale transaction with the same path but a DIFFERENT merge_id is cleaned as obsolete and
    #     never restored into the newer conflict round.
    tx_stale = pending_crash / "resolve-bak-simulatedstale"
    tx_stale.mkdir(parents=True, exist_ok=True)
    (tx_stale / "target").write_bytes(b"\x00stale-round-bytes")
    (tx_stale / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": "different-earlier-merge-id",
                "choose": "project",
                "copy_path": str(wt_crash.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_stale / "target"), "in_copy": False},
                "sidecar_backups": [],
            }
        ),
        encoding="utf-8",
    )
    _copy_trees.recover_copy_conflict_resolutions(wt_crash.path)
    assert (wt_crash.path / "img.bin").read_bytes() == b"\x00manual-edit"
    assert not tx_stale.exists()

    # 1d. Ambiguous crash (both copy/img.bin AND backup exist for current merge_id) fails closed.
    tx_ambig = pending_crash / "resolve-bak-simulatedambig"
    tx_ambig.mkdir(parents=True, exist_ok=True)
    (tx_ambig / "target").write_bytes(b"\x00older-backup")
    (tx_ambig / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": actual_merge_id,
                "choose": "project",
                "copy_path": str(wt_crash.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_ambig / "target"), "in_copy": False},
                "sidecar_backups": [],
            }
        ),
        encoding="utf-8",
    )
    blocked_merge = await mgr.merge_back(wt_crash)
    assert blocked_merge.status == "failed" and "incomplete rollback" in blocked_merge.detail
    with pytest.raises(WorktreeError, match="incomplete rollback"):
        await mgr.resolve_conflict(wt_crash, "img.bin", choose="project")
    assert (wt_crash.path / "img.bin").read_bytes() == b"\x00manual-edit"
    assert (tx_ambig / "target").read_bytes() == b"\x00older-backup"
    await mgr.remove(wt_crash)

    # 2. If target was absent before resolve_conflict and unresolved.json commit fails, the newly
    #    written target is removed and the sidecar is restored.
    proj_abs = tmp_path / "r23_absent_target"
    (proj_abs / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_abs / "img.bin").write_bytes(b"\x00base")
    wt_abs = await mgr.create(proj_abs, tmp_path / "copies" / "r23_abs")
    (proj_abs / "img.bin").write_bytes(b"\x00proj")
    (wt_abs.path / "img.bin").write_bytes(b"\x00copy")
    wt_abs = await mgr.prepare_conflicts(wt_abs, await mgr.merge_back(wt_abs))
    (wt_abs.path / "img.bin").unlink()
    orig_unlink = os.unlink

    def fail_unresolved_rm(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("unresolved.json"):
            raise OSError("simulated unresolved unlink failure")
        orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_unresolved_rm)
        with pytest.raises(WorktreeError, match="simulated unresolved unlink failure"):
            await mgr.resolve_conflict(wt_abs, "img.bin", choose="project")
    assert not (wt_abs.path / "img.bin").exists()
    assert (wt_abs.path / "img.bin.nekopower-conflict").read_bytes() == b"\x00proj"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_abs.path)) is False
    # Clean retry succeeds once unresolved.json unlink works.
    await mgr.resolve_conflict(wt_abs, "img.bin", choose="project")
    assert (wt_abs.path / "img.bin").read_bytes() == b"\x00proj"
    assert not (wt_abs.path / "img.bin.nekopower-conflict").exists()
    await mgr.remove(wt_abs)

    # 3. Cross-device fallback in-copy `.bak` whose post-commit cleanup fails blocks subsequent
    #    landings via rollback_incomplete.json instead of landing `.nekopower-*.bak` into project.
    proj_bak = tmp_path / "r23_in_copy_bak"
    (proj_bak / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_bak / "img.bin").write_bytes(b"\x00base")
    wt_bak = await mgr.create(proj_bak, tmp_path / "copies" / "r23_bak")
    (proj_bak / "img.bin").write_bytes(b"\x00proj")
    (wt_bak.path / "img.bin").write_bytes(b"\x00copy")
    wt_bak = await mgr.prepare_conflicts(wt_bak, await mgr.merge_back(wt_bak))
    orig_rename = os.rename

    def force_exdev_to_sibling(src: Any, dst: Any) -> None:
        if "resolve-bak-" in str(dst):
            raise OSError(errno.EXDEV, "simulated cross-device rename")
        orig_rename(src, dst)

    def fail_in_copy_bak_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith(".bak") and ".nekopower-" in str(path):
            raise PermissionError("simulated locked in-copy bak")
        orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", force_exdev_to_sibling)
        mp.setattr(os, "unlink", fail_in_copy_bak_unlink)
        with pytest.raises(WorktreeError, match="failed to clean up temporary backup"):
            await mgr.resolve_conflict(wt_bak, "img.bin", choose="project")
        assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_bak.path)) is True
        # While the in-copy `.bak` remains unremovable, landing MUST stay blocked.
        blocked_bak_merge = await mgr.merge_back(wt_bak)
        assert blocked_bak_merge.status == "failed" and "incomplete rollback" in blocked_bak_merge.detail
    assert not any(p.name.endswith(".bak") for p in proj_bak.iterdir())
    # Once the lock clears, recovery automatically cleans up the obsolete in-copy `.bak` and settles cleanly.
    settled_bak = await mgr.merge_back(wt_bak)
    assert settled_bak.status == "unchanged", settled_bak.detail
    assert not any(p.name.endswith(".bak") for p in wt_bak.path.iterdir())
    assert not any(p.name.endswith(".bak") for p in proj_bak.iterdir())
    await mgr.remove(wt_bak)

    # 4. Rollback after landing failure refuses to write through a directory symlink/junction created
    #    at a pruned ancestor directory, preserving the external target, left_changed, and kept_copies.
    proj_la = tmp_path / "r23_linked_ancestor_rb"
    ext_dir = tmp_path / "r23_external_dir"
    ext_dir.mkdir()
    _write(proj_la / "sub" / "a.txt", "orig-a\n")
    _write(proj_la / "z.txt", "orig-z\n")
    wt_la = await mgr.create(proj_la, tmp_path / "copies" / "r23_la")
    (wt_la.path / "sub" / "a.txt").unlink()
    _write(wt_la.path / "z.txt", "new-z\n")
    orig_apply = _copy_trees.apply_copy_changes

    def prune_then_link_and_fail(
        project_dir: Path, changes: Any, merged_entries: Any, merged_contents: Any, **kw: Any
    ) -> None:
        del_only = [c for c in changes if c[1] == "deleted"]
        orig_apply(project_dir, del_only, merged_entries, merged_contents, **kw)
        assert not (project_dir / "sub").exists()
        _copy_trees.make_dir_link(ext_dir, project_dir / "sub")
        raise OSError("simulated late landing error")

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "apply_copy_changes", prune_then_link_and_fail)
        rb_la = await mgr.merge_back(wt_la)
    assert rb_la.status == "failed"
    assert "sub/a.txt" in rb_la.left_changed and rb_la.kept_copies
    assert not (ext_dir / "a.txt").exists()
    shutil.rmtree(rb_la.kept_copies, ignore_errors=True)
    _copy_trees.remove_dir_link(proj_la / "sub")
    await mgr.remove(wt_la)

    # 5. Long filenames near the 255-byte component limit allocate a bounded sidecar filename cleanly
    #    and resolve end-to-end without ENAMETOOLONG.
    proj_long = tmp_path / "r23_long_sidecar"
    proj_long.mkdir(parents=True)
    long_name = "x" * 240 + ".bin"
    Path(_copy_trees.fs_path(proj_long / long_name)).write_bytes(b"\x00base")
    wt_long = await mgr.create(proj_long, tmp_path / "copies" / "r23_long")
    Path(_copy_trees.fs_path(proj_long / long_name)).write_bytes(b"\x00proj-long")
    Path(_copy_trees.fs_path(wt_long.path / long_name)).write_bytes(b"\x00copy-long")
    cf_long = await mgr.merge_back(wt_long)
    assert cf_long.status == "conflict" and long_name in cf_long.conflicts
    wt_long = await mgr.prepare_conflicts(wt_long, cf_long)
    unresolved_raw = json.loads(
        (_copy_trees.copy_meta_dir(wt_long.path) / "conflicts" / "unresolved.json").read_text(encoding="utf-8")
    )
    sidecar_rel = unresolved_raw["entries"][long_name]["conflict_copy"]
    assert len(sidecar_rel.encode("utf-8")) <= 255
    assert Path(_copy_trees.fs_path(wt_long.path / sidecar_rel)).read_bytes() == b"\x00proj-long"
    await mgr.resolve_conflict(wt_long, long_name, choose="project")
    assert Path(_copy_trees.fs_path(wt_long.path / long_name)).read_bytes() == b"\x00proj-long"
    assert not os.path.lexists(_copy_trees.fs_path(wt_long.path / sidecar_rel))
    settled_long = await mgr.merge_back(wt_long)
    assert settled_long.status == "unchanged"
    await mgr.remove(wt_long)

    # 6. On POSIX, tightening file mode (0644 -> 0600) AFTER merge scan and BEFORE apply_copy_changes
    #    is preserved by _merged_file_mode AND accepted by verify_copy_changes via applied_modes.
    if sys.platform != "win32":
        proj_pm = tmp_path / "r23_posix_prescan_chmod"
        _write(proj_pm / "cfg.txt", "v1\n")
        os.chmod(proj_pm / "cfg.txt", 0o644)
        wt_pm = await mgr.create(proj_pm, tmp_path / "copies" / "r23_pm")
        _write(wt_pm.path / "cfg.txt", "v2\n")
        orig_compute = _copy_trees.compute_copy_merge

        def compute_then_chmod(*args: Any, **kwargs: Any) -> dict[str, Any]:
            res = orig_compute(*args, **kwargs)
            os.chmod(proj_pm / "cfg.txt", 0o600)
            return res

        with monkeypatch.context() as mp:
            mp.setattr(_copy_trees, "compute_copy_merge", compute_then_chmod)
            pm_res = await mgr.merge_back(wt_pm)
        assert pm_res.status == "landed", pm_res.detail
        assert (proj_pm / "cfg.txt").read_text(encoding="utf-8") == "v2\n"
        assert stat.S_IMODE(os.lstat(proj_pm / "cfg.txt").st_mode) == 0o600
        await mgr.remove(wt_pm)


async def test_round24_prepare_and_resolve_rollback_reject_linked_ancestors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify prepare_copy_conflicts_sync rollback rejects linked ancestors, preserves external target, and keeps rollback_incomplete.json."""
    mgr = WorktreeManager()
    proj = tmp_path / "r24_prep_rb_link"
    ext_dir = tmp_path / "r24_ext_dir"
    _write(proj / "sub" / "a.txt", "base\n")
    _write(ext_dir / "a.txt", "external-secret\n")
    wt = await mgr.create(proj, tmp_path / "copies" / "r24_prep")
    _write(proj / "sub" / "a.txt", "proj-edit\n")
    _write(wt.path / "sub" / "a.txt", "copy-edit\n")
    cf = await mgr.merge_back(wt)
    assert cf.status == "conflict" and "sub/a.txt" in cf.conflicts

    orig_atomic_json = _copy_trees._atomic_write_json

    def link_and_fail_base_publish(path: Path, payload: Any) -> None:
        if path.name == _copy_trees._BASE_MANIFEST_FILE:
            shutil.rmtree(wt.path / "sub")
            _copy_trees.make_dir_link(ext_dir, wt.path / "sub")
            raise OSError("simulated base publish failure")
        orig_atomic_json(path, payload)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", link_and_fail_base_publish)
        with pytest.raises(OSError, match="simulated base publish failure"):
            await mgr.prepare_conflicts(wt, cf)
    assert (ext_dir / "a.txt").read_text(encoding="utf-8") == "external-secret\n"
    meta_dir = _copy_trees.copy_meta_dir(wt.path)
    assert _copy_trees._has_incomplete_rollback(meta_dir) is True
    _copy_trees.remove_dir_link(wt.path / "sub")
    await mgr.remove(wt)


async def test_round26_coderabbit_and_codex_final_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-26 fixes: EIO-safe absence/unresolved checks, tracked cross-device temp cleanup, materialization undo-failure journaling, and pre-existing empty project dirs."""
    mgr = WorktreeManager()

    # 1. Transient I/O error on lstat / unresolved.json read never falsely clears rollback_incomplete.json
    #    or deletes an uncommitted target backup.
    proj_io = tmp_path / "r26_io_err"
    (proj_io / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_io / "img.bin").write_bytes(b"\x00base")
    wt_io = await mgr.create(proj_io, tmp_path / "copies" / "r26_io")
    (proj_io / "img.bin").write_bytes(b"\x00proj")
    (wt_io.path / "img.bin").write_bytes(b"\x00copy")
    wt_io = await mgr.prepare_conflicts(wt_io, await mgr.merge_back(wt_io))
    meta_io = _copy_trees.copy_meta_dir(wt_io.path)
    merge_id_io = json.loads((meta_io / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))["entries"][
        "img.bin"
    ]["merge_id"]
    tx_io = meta_io / "pending" / "resolve-bak-ioerr"
    tx_io.mkdir(parents=True, exist_ok=True)
    shutil.move(str(wt_io.path / "img.bin"), str(tx_io / "target"))
    (tx_io / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id_io,
                "choose": "project",
                "copy_path": str(wt_io.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_io / "target"), "in_copy": False},
                "sidecar_backups": [],
            }
        ),
        encoding="utf-8",
    )
    orig_open = open

    def fail_unresolved_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if str(file).endswith("unresolved.json"):
            raise OSError(errno.EIO, "simulated transient EIO")
        return orig_open(file, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr("builtins.open", fail_unresolved_open)
        _copy_trees.recover_copy_conflict_resolutions(wt_io.path)
    assert (tx_io / "target").read_bytes() == b"\x00copy"
    assert _copy_trees._has_incomplete_rollback(meta_io) is True

    # Also verify _is_definitely_absent returns False on transient EIO instead of treating as absent.
    orig_lstat = os.lstat

    def fail_lstat_eio(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path).endswith(".bak"):
            raise OSError(errno.EIO, "simulated lstat EIO")
        return orig_lstat(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", fail_lstat_eio)
        assert _copy_trees._is_definitely_absent(str(wt_io.path / "fake.bak")) is False
    # Clean recovery once transient EIO clears.
    _copy_trees.recover_copy_conflict_resolutions(wt_io.path)
    assert (wt_io.path / "img.bin").read_bytes() == b"\x00copy"
    assert not tx_io.exists()
    await mgr.remove(wt_io)

    # 2. Cross-device fallback `.tmp` tracked in `temp_files` is cleaned on recovery (and blocks
    #    clearing the marker while unremovable).
    proj_tmp = tmp_path / "r26_tmp_tx"
    (proj_tmp / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_tmp / "img.bin").write_bytes(b"\x00base")
    wt_tmp = await mgr.create(proj_tmp, tmp_path / "copies" / "r26_tmp")
    (proj_tmp / "img.bin").write_bytes(b"\x00proj")
    (wt_tmp.path / "img.bin").write_bytes(b"\x00copy")
    wt_tmp = await mgr.prepare_conflicts(wt_tmp, await mgr.merge_back(wt_tmp))
    meta_tmp = _copy_trees.copy_meta_dir(wt_tmp.path)
    merge_id_tmp = json.loads((meta_tmp / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))["entries"][
        "img.bin"
    ]["merge_id"]
    tx_tmp = meta_tmp / "pending" / "resolve-bak-tmpcrash"
    tx_tmp.mkdir(parents=True, exist_ok=True)
    shutil.move(str(wt_tmp.path / "img.bin"), str(tx_tmp / "target"))
    stray_tmp = wt_tmp.path / ".nekopower-straytmp.tmp"
    stray_tmp.write_bytes(b"\x00partial-tmp")
    (tx_tmp / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id_tmp,
                "choose": "project",
                "copy_path": str(wt_tmp.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_tmp / "target"), "in_copy": False},
                "sidecar_backups": [],
                "temp_files": [{"backup": str(stray_tmp), "in_copy": True}],
            }
        ),
        encoding="utf-8",
    )
    _copy_trees.recover_copy_conflict_resolutions(wt_tmp.path)
    assert (wt_tmp.path / "img.bin").read_bytes() == b"\x00copy"
    assert not stray_tmp.exists() and not tx_tmp.exists()
    await mgr.remove(wt_tmp)

    # 3. _materialize_missing_children undo failure preserves rollback_incomplete.json with
    #    unremoved_children instead of silently dropping rollback failure.
    proj_mat = tmp_path / "r26_mat_undo"
    _write(proj_mat / "d" / "a.txt", "base-a\n")
    _write(proj_mat / "d" / "b.txt", "base-b\n")
    wt_mat = await mgr.create(proj_mat, tmp_path / "copies" / "r26_mat")
    _write(proj_mat / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt_mat.path / "d")
    _write(wt_mat.path / "d", "copy-file-d\n")
    wt_mat = await mgr.prepare_conflicts(wt_mat, await mgr.merge_back(wt_mat))
    (wt_mat.path / "d" / "a.txt").unlink()
    (wt_mat.path / "d" / "b.txt").unlink()
    orig_copyfile = shutil.copyfile
    orig_remove = os.remove
    copy_calls = {"n": 0}

    def fail_second_child_copy(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        copy_calls["n"] += 1
        if copy_calls["n"] == 2:
            raise OSError("simulated second child write failure")
        return orig_copyfile(src, dst, *args, **kwargs)

    def fail_undo_a_remove(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("a.txt"):
            raise PermissionError("simulated locked a.txt during undo")
        orig_remove(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", fail_second_child_copy)
        mp.setattr(os, "remove", fail_undo_a_remove)
        with pytest.raises(WorktreeError, match="simulated second child write failure"):
            await mgr.resolve_conflict(wt_mat, "d", choose="project")
    meta_mat = _copy_trees.copy_meta_dir(wt_mat.path)
    assert _copy_trees._has_incomplete_rollback(meta_mat) is True
    markers = list((meta_mat / "pending").glob("resolve-bak-*/rollback_incomplete.json"))
    assert len(markers) == 1
    marker_data = json.loads(markers[0].read_text(encoding="utf-8"))
    assert marker_data["status"] == "rollback_failed"
    assert "d/a.txt" in marker_data.get("unremoved_children", [])
    await mgr.remove(wt_mat)

    # 4. Pre-existing empty directories in a non-git project are replicated into the working copy
    #    so scripts writing into them succeed and land back cleanly.
    proj_empty = tmp_path / "r26_empty_dirs"
    _write(proj_empty / "run.py", "print('ok')\n")
    (proj_empty / "data").mkdir(parents=True)
    (proj_empty / "nested" / "logs").mkdir(parents=True)
    wt_empty = await mgr.create(proj_empty, tmp_path / "copies" / "r26_empty")
    assert (wt_empty.path / "data").is_dir()
    assert (wt_empty.path / "nested" / "logs").is_dir()
    assert await mgr.has_changes(wt_empty) is False
    _write(wt_empty.path / "data" / "out.txt", "generated\n")
    landed_empty = await mgr.merge_back(wt_empty)
    assert landed_empty.status == "landed", landed_empty.detail
    assert (proj_empty / "data" / "out.txt").read_text(encoding="utf-8") == "generated\n"
    await mgr.remove(wt_empty)


async def test_round27_copy_limits_child_tx_and_eio_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-27 fixes: combined file+empty-dir limit, non-UTF8 unresolved.json fail-closed, lstat EIO in _restore_staged_path, crash recovery of created_children, non-overwriting child publish, and EXDEV sibling collision safety."""
    mgr = WorktreeManager()

    # 1. Combined max_files counts files + empty_dirs symmetrically regardless of traversal order.
    proj_lim = tmp_path / "r27_limit"
    (proj_lim / "a_empty").mkdir(parents=True)
    _write(proj_lim / "z_dir" / "one.txt", "hello\n")
    with pytest.raises(_copy_trees.CopyTooLarge):
        _copy_trees.scan_copy_directory(proj_lim, dependency_dirs=(), max_file_bytes=1024 * 1024, max_files=1)
    scan_ok = _copy_trees.scan_copy_directory(proj_lim, dependency_dirs=(), max_file_bytes=1024 * 1024, max_files=2)
    assert len(scan_ok.files) == 1 and scan_ok.empty_dirs == ("a_empty",)

    proj_lim_rev = tmp_path / "r27_limit_rev"
    _write(proj_lim_rev / "a_dir" / "one.txt", "hello\n")
    (proj_lim_rev / "z_empty").mkdir(parents=True)
    with pytest.raises(_copy_trees.CopyTooLarge):
        _copy_trees.scan_copy_directory(proj_lim_rev, dependency_dirs=(), max_file_bytes=1024 * 1024, max_files=1)

    # 2. Invalid UTF-8 in unresolved.json fails closed inside recover_copy_conflict_resolutions
    #    instead of raising UnicodeDecodeError or deleting uncommitted backups.
    proj_utf = tmp_path / "r27_utf8"
    (proj_utf / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_utf / "img.bin").write_bytes(b"\x00base")
    wt_utf = await mgr.create(proj_utf, tmp_path / "copies" / "r27_utf")
    (proj_utf / "img.bin").write_bytes(b"\x00proj")
    (wt_utf.path / "img.bin").write_bytes(b"\x00copy")
    wt_utf = await mgr.prepare_conflicts(wt_utf, await mgr.merge_back(wt_utf))
    meta_utf = _copy_trees.copy_meta_dir(wt_utf.path)
    unresolved_utf = meta_utf / "conflicts" / "unresolved.json"
    saved_unresolved = unresolved_utf.read_bytes()
    merge_id_utf = json.loads(saved_unresolved.decode("utf-8"))["entries"]["img.bin"]["merge_id"]
    tx_utf = meta_utf / "pending" / "resolve-bak-badutf"
    tx_utf.mkdir(parents=True, exist_ok=True)
    shutil.move(str(wt_utf.path / "img.bin"), str(tx_utf / "target"))
    (tx_utf / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id_utf,
                "choose": "project",
                "copy_path": str(wt_utf.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx_utf / "target"), "in_copy": False},
                "sidecar_backups": [],
            }
        ),
        encoding="utf-8",
    )
    unresolved_utf.write_bytes(b"\xff\xfe\x80invalid-utf8")
    _copy_trees.recover_copy_conflict_resolutions(wt_utf.path)
    assert (tx_utf / "target").read_bytes() == b"\x00copy"
    assert _copy_trees._has_incomplete_rollback(meta_utf) is True
    unresolved_utf.write_bytes(saved_unresolved)
    _copy_trees.recover_copy_conflict_resolutions(wt_utf.path)
    assert (wt_utf.path / "img.bin").read_bytes() == b"\x00copy"
    assert not tx_utf.exists()
    await mgr.remove(wt_utf)

    # 3. Transient EIO on os.lstat(staged_backup) during rollback keeps rollback_incomplete.json
    #    and preserves the backup rather than treating it as absent.
    proj_eio = tmp_path / "r27_restore_eio"
    (proj_eio / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_eio / "img.bin").write_bytes(b"\x00base")
    wt_eio = await mgr.create(proj_eio, tmp_path / "copies" / "r27_eio")
    (proj_eio / "img.bin").write_bytes(b"\x00proj")
    (wt_eio.path / "img.bin").write_bytes(b"\x00copy")
    wt_eio = await mgr.prepare_conflicts(wt_eio, await mgr.merge_back(wt_eio))
    orig_link = os.link
    orig_open_eio = os.open
    orig_lstat = os.lstat
    orig_rename = os.rename
    fail_phase = {"active": False}

    def fail_target_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if str(dst).endswith("img.bin"):
            raise OSError(errno.EPERM, "simulated link unsupported")
        orig_link(src, dst, *args, **kwargs)

    def fail_target_open(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if os.fspath(path).endswith("img.bin") and (flags & os.O_EXCL):
            fail_phase["active"] = True
            raise OSError("simulated replace boom")
        return orig_open_eio(path, flags, mode, **kwargs)

    def eio_on_target_backup_lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if fail_phase["active"] and "resolve-bak-" in str(path) and str(path).endswith("target"):
            raise OSError(errno.EIO, "simulated lstat EIO on backup")
        return orig_lstat(path, *args, **kwargs)

    def eio_on_target_backup_rename(src: Any, dst: Any) -> None:
        if fail_phase["active"] and "resolve-bak-" in str(src) and str(src).endswith("target"):
            raise OSError(errno.EIO, "simulated rename EIO on backup")
        orig_rename(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", fail_target_link)
        mp.setattr(os, "open", fail_target_open)
        mp.setattr(os, "lstat", eio_on_target_backup_lstat)
        mp.setattr(os, "rename", eio_on_target_backup_rename)
        with pytest.raises(WorktreeError, match="simulated replace boom"):
            await mgr.resolve_conflict(wt_eio, "img.bin", choose="project")
    meta_eio = _copy_trees.copy_meta_dir(wt_eio.path)
    assert _copy_trees._has_incomplete_rollback(meta_eio) is True
    eio_markers = list((meta_eio / "pending").glob("resolve-bak-*/rollback_incomplete.json"))
    assert len(eio_markers) == 1
    assert json.loads(eio_markers[0].read_text(encoding="utf-8"))["status"] == "rollback_failed"
    assert (eio_markers[0].parent / "target").read_bytes() == b"\x00copy"
    # Once transient EIO clears, recovery restores img.bin and cleans the marker.
    _copy_trees.recover_copy_conflict_resolutions(wt_eio.path)
    assert (wt_eio.path / "img.bin").read_bytes() == b"\x00copy"
    assert not _copy_trees._has_incomplete_rollback(meta_eio)
    await mgr.remove(wt_eio)

    # 4. Crash recovery of journaled created_children: uncommitted removes matching materialized child,
    #    leaves edited/ambiguous child fail-closed, and committed preserves materialized child.
    proj_cc = tmp_path / "r27_created_children"
    _write(proj_cc / "d" / "a.txt", "base-a\n")
    _write(proj_cc / "d" / "b.txt", "base-b\n")
    wt_cc = await mgr.create(proj_cc, tmp_path / "copies" / "r27_cc")
    _write(proj_cc / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt_cc.path / "d")
    _write(wt_cc.path / "d", "copy-file-d\n")
    wt_cc = await mgr.prepare_conflicts(wt_cc, await mgr.merge_back(wt_cc))
    meta_cc = _copy_trees.copy_meta_dir(wt_cc.path)
    merge_id_cc = json.loads((meta_cc / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))["entries"][
        "d"
    ]["merge_id"]
    a_sha = _copy_trees._hash_file(_copy_trees.fs_path(wt_cc.path / "d" / "a.txt"))
    a_st = os.lstat(_copy_trees.fs_path(wt_cc.path / "d" / "a.txt"))
    # 4a. Uncommitted crash with edited child stays fail-closed (preserves user edit).
    (wt_cc.path / "d" / "a.txt").write_text("user-edited-after-crash\n", encoding="utf-8")
    tx_cc = meta_cc / "pending" / "resolve-bak-childcrash"
    tx_cc.mkdir(parents=True, exist_ok=True)
    (tx_cc / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "d",
                "merge_id": merge_id_cc,
                "choose": "project",
                "copy_path": str(wt_cc.path),
                "target_backup": None,
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [
                    {"rel": "d/a.txt", "kind": "file", "sha256": a_sha, "dev": a_st.st_dev, "ino": a_st.st_ino}
                ],
            }
        ),
        encoding="utf-8",
    )
    _copy_trees.recover_copy_conflict_resolutions(wt_cc.path)
    assert (wt_cc.path / "d" / "a.txt").read_text(encoding="utf-8") == "user-edited-after-crash\n"
    assert _copy_trees._has_incomplete_rollback(meta_cc) is True
    # 4b. Uncommitted crash with exact matching materialized child (same inode + hash) removes it and clears marker.
    with open(_copy_trees.fs_path(wt_cc.path / "d" / "a.txt"), "wb") as fh_a:
        fh_a.write(b"proj-a\n")
    _copy_trees.recover_copy_conflict_resolutions(wt_cc.path)
    assert not (wt_cc.path / "d" / "a.txt").exists()
    assert not tx_cc.exists()
    # 4c. Committed crash keeps materialized child intact while clearing the marker.
    _write(wt_cc.path / "d" / "a.txt", "proj-a\n")
    a_st_done = os.lstat(_copy_trees.fs_path(wt_cc.path / "d" / "a.txt"))
    (meta_cc / "conflicts" / "unresolved.json").unlink()
    tx_cc_done = meta_cc / "pending" / "resolve-bak-childcommitted"
    tx_cc_done.mkdir(parents=True, exist_ok=True)
    (tx_cc_done / "rollback_incomplete.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "path": "d",
                "merge_id": merge_id_cc,
                "choose": "project",
                "copy_path": str(wt_cc.path),
                "target_backup": None,
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [
                    {
                        "rel": "d/a.txt",
                        "kind": "file",
                        "sha256": a_sha,
                        "dev": a_st_done.st_dev,
                        "ino": a_st_done.st_ino,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    _copy_trees.recover_copy_conflict_resolutions(wt_cc.path)
    assert (wt_cc.path / "d" / "a.txt").read_text(encoding="utf-8") == "proj-a\n"
    assert not tx_cc_done.exists()
    await mgr.remove(wt_cc)

    # 5. Concurrent child appearance during _materialize_missing_children never overwrites a
    #    compatible file and fails cleanly when an incompatible directory appears.
    orig_copyfile = shutil.copyfile
    proj_conc = tmp_path / "r27_conc_child"
    _write(proj_conc / "d" / "a.txt", "base-a\n")
    _write(proj_conc / "d" / "b.txt", "base-b\n")
    wt_conc = await mgr.create(proj_conc, tmp_path / "copies" / "r27_conc")
    _write(proj_conc / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt_conc.path / "d")
    _write(wt_conc.path / "d", "copy-file-d\n")
    wt_conc = await mgr.prepare_conflicts(wt_conc, await mgr.merge_back(wt_conc))
    (wt_conc.path / "d" / "a.txt").unlink()
    (wt_conc.path / "d" / "b.txt").unlink()
    injected_b = {"done": False}

    def appear_b_during_a_copy(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig_copyfile(src, dst, *args, **kwargs)
        if not injected_b["done"]:
            injected_b["done"] = True
            _write(wt_conc.path / "d" / "b.txt", "concurrent-user-b\n")
        return res

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", appear_b_during_a_copy)
        await mgr.resolve_conflict(wt_conc, "d", choose="project")
    assert injected_b["done"] is True
    assert (wt_conc.path / "d" / "a.txt").read_text(encoding="utf-8") == "proj-a\n"
    assert (wt_conc.path / "d" / "b.txt").read_text(encoding="utf-8") == "concurrent-user-b\n"
    assert not (wt_conc.path / "d.nekopower-conflict").exists()
    await mgr.remove(wt_conc)

    # 5b. Incompatible directory appearing concurrently at d/b.txt raises ValueError and rolls back d/a.txt.
    proj_conc2 = tmp_path / "r27_conc_child_dir"
    _write(proj_conc2 / "d" / "a.txt", "base-a\n")
    _write(proj_conc2 / "d" / "b.txt", "base-b\n")
    wt_conc2 = await mgr.create(proj_conc2, tmp_path / "copies" / "r27_conc2")
    _write(proj_conc2 / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt_conc2.path / "d")
    _write(wt_conc2.path / "d", "copy-file-d\n")
    wt_conc2 = await mgr.prepare_conflicts(wt_conc2, await mgr.merge_back(wt_conc2))
    (wt_conc2.path / "d" / "a.txt").unlink()
    (wt_conc2.path / "d" / "b.txt").unlink()
    injected_dir = {"done": False}

    def appear_b_dir_during_a_copy(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig_copyfile(src, dst, *args, **kwargs)
        if not injected_dir["done"]:
            injected_dir["done"] = True
            (wt_conc2.path / "d" / "b.txt").mkdir(parents=True, exist_ok=True)
        return res

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", appear_b_dir_during_a_copy)
        with pytest.raises(WorktreeError, match="incompatible non-file entry"):
            await mgr.resolve_conflict(wt_conc2, "d", choose="project")
    assert injected_dir["done"] is True
    assert not (wt_conc2.path / "d" / "a.txt").exists()
    assert (wt_conc2.path / "d" / "b.txt").is_dir()
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_conc2.path))
    await mgr.remove(wt_conc2)

    # 6. EXDEV sibling temp collision retries with a fresh name without deleting a pre-existing file.
    proj_exdev = tmp_path / "r27_exdev_collision"
    (proj_exdev / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_exdev / "img.bin").write_bytes(b"\x00base")
    wt_exdev = await mgr.create(proj_exdev, tmp_path / "copies" / "r27_exdev")
    (proj_exdev / "img.bin").write_bytes(b"\x00proj")
    (wt_exdev.path / "img.bin").write_bytes(b"\x00copy")
    wt_exdev = await mgr.prepare_conflicts(wt_exdev, await mgr.merge_back(wt_exdev))
    preexisting_tmp = wt_exdev.path / ".nekopower-aaaaaaaaaaaa.tmp"
    preexisting_tmp.write_bytes(b"precious-user-temp")
    orig_uuid4 = _copy_trees.uuid.uuid4
    orig_open_os = os.open

    class _FakeUuid:
        def __init__(self, hex_val: str) -> None:
            self.hex = hex_val

    exdev_hit = {"done": False}
    uuid_seq = iter(
        [
            "aaaaaaaaaaaa11111111111111111111",
            "bbbbbbbbbbbb11111111111111111111",
        ]
    )

    def scripted_uuid4() -> Any:
        if exdev_hit["done"]:
            try:
                return _FakeUuid(next(uuid_seq))
            except StopIteration:
                pass
        return orig_uuid4()

    orig_link_exdev = os.link

    def exdev_on_tx_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if "resolve-bak-" in str(src) and str(dst).endswith("img.bin"):
            exdev_hit["done"] = True
            raise OSError(errno.EXDEV, "simulated cross-device link")
        orig_link_exdev(src, dst, *args, **kwargs)

    # Also test race where FileExistsError happens on O_EXCL even after absence check.
    raced = {"done": False}
    preexisting_race = wt_exdev.path / ".nekopower-bbbbbbbbbbbb.tmp"

    def race_oexcl(path: Any, flags: int, mode: int = 0o777, **kwargs: Any) -> int:
        if (
            not raced["done"]
            and kwargs.get("dir_fd") is None
            and (flags & os.O_EXCL)
            and os.fspath(path).endswith(".nekopower-bbbbbbbbbbbb.tmp")
        ):
            raced["done"] = True
            preexisting_race.write_bytes(b"raced-user-temp")
        return orig_open_os(path, flags, mode, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees.uuid, "uuid4", scripted_uuid4)
        mp.setattr(os, "link", exdev_on_tx_link)
        mp.setattr(os, "open", race_oexcl)
        await mgr.resolve_conflict(wt_exdev, "img.bin", choose="project")
    assert raced["done"] is True
    assert preexisting_tmp.read_bytes() == b"precious-user-temp"
    assert preexisting_race.read_bytes() == b"raced-user-temp"
    assert (wt_exdev.path / "img.bin").read_bytes() == b"\x00proj"
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_exdev.path))
    await mgr.remove(wt_exdev)


async def test_round28_codex_prep_rollback_ownership_and_pending_branch_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-28 Codex fixes: prepare_conflicts rollback preserves concurrent edits and keeps backup, and pending branch pushes block remove_if_untouched/reconcile/WorkingFiles."""
    mgr = WorktreeManager()

    # 1. Saving new contents to a conflicting file while prepare_conflicts is running before a
    #    baseline-publication failure preserves the newer save and retains the recovery backup.
    proj_prep = tmp_path / "r28_prep_ownership"
    _write(proj_prep / "a.txt", "base-a\n")
    _write(proj_prep / "b.txt", "base-b\n")
    wt_prep = await mgr.create(proj_prep, tmp_path / "copies" / "r28_prep")
    _write(proj_prep / "a.txt", "proj-a\n")
    _write(proj_prep / "b.txt", "proj-b\n")
    _write(wt_prep.path / "a.txt", "agent-a\n")
    _write(wt_prep.path / "b.txt", "agent-b\n")
    cf_prep = await mgr.merge_back(wt_prep)
    assert cf_prep.status == "conflict" and {"a.txt", "b.txt"} <= set(cf_prep.conflicts)

    orig_atomic_json = _copy_trees._atomic_write_json

    def edit_a_and_fail_base_publish(path: Path, payload: Any) -> None:
        if path.name == _copy_trees._BASE_MANIFEST_FILE:
            _write(wt_prep.path / "a.txt", "concurrent-user-save-a\n")
            raise OSError("simulated base publish failure")
        orig_atomic_json(path, payload)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", edit_a_and_fail_base_publish)
        with pytest.raises(OSError, match="simulated base publish failure"):
            await mgr.prepare_conflicts(wt_prep, cf_prep)

    # Newer edit to a.txt MUST survive while untouched preparation-owned b.txt rolls back cleanly,
    # and the pre-preparation backup + rollback_incomplete.json remain on disk.
    assert (wt_prep.path / "a.txt").read_text(encoding="utf-8") == "concurrent-user-save-a\n"
    assert (wt_prep.path / "b.txt").read_text(encoding="utf-8") == "agent-b\n"
    meta_prep = _copy_trees.copy_meta_dir(wt_prep.path)
    assert _copy_trees._has_incomplete_rollback(meta_prep) is True
    prep_markers = list((meta_prep / "pending").glob("prep-bak-*/rollback_incomplete.json"))
    assert len(prep_markers) == 1
    prep_marker_data = json.loads(prep_markers[0].read_text(encoding="utf-8"))
    assert prep_marker_data["status"] == "rollback_failed"
    assert "a.txt" in prep_marker_data.get("preserved_paths", [])
    a_entry = next(e for e in prep_marker_data["entries"] if e["rel"] == "a.txt")
    assert (prep_markers[0].parent / a_entry["payload"]).read_text(encoding="utf-8") == "agent-a\n"
    await mgr.remove(wt_prep)

    # 1b. If preparation fails BEFORE reaching a later file in to_write that the user concurrently
    #     edited, rollback skips that untouched path instead of clobbering it with pre-scan backup.
    proj_prep2 = tmp_path / "r28_prep_unreached"
    _write(proj_prep2 / "a.txt", "base-a\n")
    _write(proj_prep2 / "b.txt", "base-b\n")
    wt_prep2 = await mgr.create(proj_prep2, tmp_path / "copies" / "r28_prep2")
    _write(proj_prep2 / "a.txt", "proj-a\n")
    _write(proj_prep2 / "b.txt", "proj-b\n")
    _write(wt_prep2.path / "a.txt", "agent-a\n")
    _write(wt_prep2.path / "b.txt", "agent-b\n")
    cf_prep2 = await mgr.merge_back(wt_prep2)
    orig_atomic_copy = _copy_trees._atomic_copy_file
    hit_b = {"done": False}

    def edit_b_and_fail_before_writing_b(src_fs: str, dst_path: Path, **kw: Any) -> None:
        if not hit_b["done"] and dst_path.name == "b.txt":
            hit_b["done"] = True
            _write(wt_prep2.path / "b.txt", "concurrent-before-prep-b\n")
            raise OSError("simulated failure before writing b")
        orig_atomic_copy(src_fs, dst_path, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_copy_file", edit_b_and_fail_before_writing_b)
        with pytest.raises(OSError, match="simulated failure before writing b"):
            await mgr.prepare_conflicts(wt_prep2, cf_prep2)
    assert hit_b["done"] is True
    assert (wt_prep2.path / "a.txt").read_text(encoding="utf-8") == "agent-a\n"
    assert (wt_prep2.path / "b.txt").read_text(encoding="utf-8") == "concurrent-before-prep-b\n"
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_prep2.path))
    await mgr.remove(wt_prep2)

    # 2. After a local-only BranchCommit, cancelling/timing out a follow-up remote push leaves
    #    pending_branch/pending_commit/pending_push_target; has_pending_delivery(),
    #    remove_if_untouched(), reconcile(), and WorkingFiles landing must all recognize it.
    if not REAL_GIT_TOO_OLD:
        local, bare, _other = _make_repo_with_remote(tmp_path / "r28_pending_push")
        wt_base = tmp_path / "r28_wts"
        wt = await mgr.create(local, wt_base / "wt_push", RemoteDefaultBranch(fetch=False))
        _write(wt.path / "a.txt", "branch-v1\nline2\nline3\nline4\nline5\n")
        local_res = await mgr.merge_back(wt, BranchCommit(branch="feat/r28-push", message="local commit"))
        assert local_res.status == "landed" and local_res.commit
        assert await mgr.has_changes(wt) is False
        assert await mgr.has_pending_delivery(wt) is False

        orig_git = mgr._git
        push_started = {"done": False}

        async def cancel_during_push(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if args and args[0] == "push":
                push_started["done"] = True
                # Simulate push completing on remote just as caller cancels/times out.
                await orig_git(cwd, *args, **kwargs)
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_during_push)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt, BranchCommit(branch="feat/r28-push", remote="origin", message="push commit"))

        assert push_started["done"] is True
        assert await mgr.has_changes(wt) is False
        assert await mgr.has_pending_delivery(wt) is True
        assert await mgr.remove_if_untouched(wt) == "pending_delivery"
        assert wt.path.is_dir()
        rec = await mgr.reconcile(local, wt_base, known=())
        assert wt.path in rec.kept and wt.id not in rec.removed
        wf_refused = await mgr.merge_back(wt)
        assert wf_refused.status == "failed" and "pending branch push" in wf_refused.detail

        # Retrying the remote BranchCommit recovers ownership from pending_push_target and clears pending state.
        retry_res = await mgr.merge_back(wt, BranchCommit(branch="feat/r28-push", remote="origin", message="retry push"))
        assert retry_res.status == "landed", retry_res.detail
        assert await mgr.has_pending_delivery(wt) is False
        assert _git(bare, "rev-parse", "refs/heads/feat/r28-push").strip() == local_res.commit
        assert await mgr.remove_if_untouched(wt) == "removed"
        assert not wt.path.exists()


async def test_round29_greptile_prep_created_dirs_and_unused_pending_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-29 Greptile fixes: rollback prunes empty prep-created directories before restoring deleted parent files, and no-change BranchCommit retry clears an unused pre-update-ref pending record."""
    mgr = WorktreeManager()

    # 1. Copy holds file `docs`, project replaces it with `docs/a.txt`, and another file conflicts.
    #    If writing `docs/a.txt` fails after `os.makedirs("docs")`, rollback removes empty `docs/`
    #    and restores file `docs` cleanly without leaving a blocking recovery marker.
    proj_dir = tmp_path / "r29_prep_dir"
    _write(proj_dir / "docs", "orig-docs-file\n")
    _write(proj_dir / "conflict.txt", "base\n")
    wt_dir = await mgr.create(proj_dir, tmp_path / "copies" / "r29_prep_dir")
    (proj_dir / "docs").unlink()
    _write(proj_dir / "docs" / "a.txt", "proj-docs-a\n")
    _write(proj_dir / "conflict.txt", "proj-conflict\n")
    _write(wt_dir.path / "conflict.txt", "agent-conflict\n")
    cf = await mgr.merge_back(wt_dir)
    assert cf.status == "conflict" and "conflict.txt" in cf.conflicts

    orig_atomic_copy = _copy_trees._atomic_copy_file

    def fail_on_docs_a(src_fs: str, dst_path: Path, **kw: Any) -> None:
        if dst_path.name == "a.txt" and dst_path.parent.name == "docs":
            raise OSError("simulated failure writing docs/a.txt")
        orig_atomic_copy(src_fs, dst_path, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_copy_file", fail_on_docs_a)
        with pytest.raises(OSError, match="simulated failure writing docs/a.txt"):
            await mgr.prepare_conflicts(wt_dir, cf)

    assert (wt_dir.path / "docs").is_file()
    assert (wt_dir.path / "docs").read_text(encoding="utf-8") == "orig-docs-file\n"
    assert (wt_dir.path / "conflict.txt").read_text(encoding="utf-8") == "agent-conflict\n"
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_dir.path))
    # Retrying prepare_conflicts now succeeds cleanly once the write error clears.
    wt_dir = await mgr.prepare_conflicts(wt_dir, await mgr.merge_back(wt_dir))
    assert (wt_dir.path / "docs" / "a.txt").read_text(encoding="utf-8") == "proj-docs-a\n"
    await mgr.remove(wt_dir)

    # 1b. Pre-existing empty directories in the working copy are preserved when prepare_conflicts
    #     writes a file into them and then rolls back on baseline publication failure.
    proj_preempty = tmp_path / "r29_preexisting_empty"
    (proj_preempty / "data").mkdir(parents=True)
    _write(proj_preempty / "a.txt", "base\n")
    wt_preempty = await mgr.create(proj_preempty, tmp_path / "copies" / "r29_preempty")
    assert (wt_preempty.path / "data").is_dir()
    _write(proj_preempty / "data" / "out.txt", "proj-out\n")
    _write(proj_preempty / "a.txt", "proj-a\n")
    _write(wt_preempty.path / "a.txt", "agent-a\n")
    cf_preempty = await mgr.merge_back(wt_preempty)
    orig_atomic_json = _copy_trees._atomic_write_json

    def fail_base_for_preempty(path: Path, payload: Any) -> None:
        if path.name == _copy_trees._BASE_MANIFEST_FILE:
            raise OSError("simulated base failure for preempty")
        orig_atomic_json(path, payload)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", fail_base_for_preempty)
        with pytest.raises(OSError, match="simulated base failure for preempty"):
            await mgr.prepare_conflicts(wt_preempty, cf_preempty)
    assert not (wt_preempty.path / "data" / "out.txt").exists()
    assert (wt_preempty.path / "data").is_dir()
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_preempty.path))
    await mgr.remove(wt_preempty)

    # 2. Absent main target resolved with choose='project': capture the REAL resolver-written
    #    journal right at the publish boundary (verifying pre-publish persistence of sha256 + POSIX
    #    mode), then test uncommitted-edited (fail-closed), uncommitted-matching (removed), and
    #    committed (preserved) recovery using that real journal.
    proj_ct = tmp_path / "r29_created_target"
    (proj_ct / "img.bin").parent.mkdir(parents=True, exist_ok=True)
    (proj_ct / "img.bin").write_bytes(b"\x00base")
    wt_ct = await mgr.create(proj_ct, tmp_path / "copies" / "r29_ct")
    (proj_ct / "img.bin").write_bytes(b"\x00proj")
    (wt_ct.path / "img.bin").write_bytes(b"\x00copy")
    wt_ct = await mgr.prepare_conflicts(wt_ct, await mgr.merge_back(wt_ct))
    (wt_ct.path / "img.bin").unlink()
    meta_ct = _copy_trees.copy_meta_dir(wt_ct.path)
    proj_sha = _copy_trees.hashlib.sha256(b"\x00proj").hexdigest()
    orig_link = os.link
    captured_journal: dict[str, Any] = {}
    saved_inode_link = tmp_path / "r29_saved_inode.bin"

    class _SimulatedHardCrash(BaseException):
        pass

    def capture_pre_publish_and_publish(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst).endswith("img.bin"):
            markers_now = list((meta_ct / "pending").glob("resolve-bak-*/rollback_incomplete.json"))
            assert len(markers_now) == 1
            captured_journal["tx_name"] = markers_now[0].parent.name
            captured_journal["bytes"] = markers_now[0].read_bytes()
            captured_journal["data"] = json.loads(captured_journal["bytes"].decode("utf-8"))
        orig_link(src, dst, *args, **kwargs)
        if os.fspath(dst).endswith("img.bin"):
            orig_link(dst, _copy_trees.fs_path(saved_inode_link))

    orig_rename = os.rename

    def crash_after_target_publish(src: Any, dst: Any) -> None:
        if "sidecar-" in os.fspath(dst):
            raise _SimulatedHardCrash("simulated hard crash after target publish")
        orig_rename(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", capture_pre_publish_and_publish)
        mp.setattr(os, "rename", crash_after_target_publish)
        with pytest.raises(_SimulatedHardCrash):
            _copy_trees.resolve_copy_conflict_sync(wt_ct.path, "img.bin", choose="project")

    # Verify the resolver persisted created_target (including dev/ino + sha256 + POSIX mode) BEFORE os.link.
    assert "data" in captured_journal
    ct_rec = captured_journal["data"]["created_target"]
    assert ct_rec["rel"] == "img.bin" and ct_rec["kind"] == "file" and ct_rec["sha256"] == proj_sha
    assert isinstance(ct_rec.get("dev"), int) and isinstance(ct_rec.get("ino"), int) and ct_rec["ino"] > 0
    if sys.platform != "win32":
        assert isinstance(ct_rec.get("mode"), int)
    # Restore the exact resolver-written journal to simulate hard SIGKILL recovery.
    tx_ct = meta_ct / "pending" / captured_journal["tx_name"]
    tx_ct.mkdir(parents=True, exist_ok=True)
    (tx_ct / "rollback_incomplete.json").write_bytes(captured_journal["bytes"])
    # 2a. User-created file with IDENTICAL content & mode but DIFFERENT inode stays untouched & fail-closed!
    (wt_ct.path / "img.bin").write_bytes(b"\x00proj")
    if sys.platform != "win32":
        os.chmod(wt_ct.path / "img.bin", ct_rec["mode"])
    _copy_trees.recover_copy_conflict_resolutions(wt_ct.path)
    assert (wt_ct.path / "img.bin").read_bytes() == b"\x00proj"
    assert _copy_trees._has_incomplete_rollback(meta_ct) is True
    # 2b. User-edited uncommitted target stays untouched & fail-closed.
    (wt_ct.path / "img.bin").write_bytes(b"\x00user-edited")
    _copy_trees.recover_copy_conflict_resolutions(wt_ct.path)
    assert (wt_ct.path / "img.bin").read_bytes() == b"\x00user-edited"
    assert _copy_trees._has_incomplete_rollback(meta_ct) is True
    # 2c. Exact transaction-created inode (matching dev/ino + sha256 + mode) is removed and marker cleared.
    (wt_ct.path / "img.bin").unlink()
    orig_link(_copy_trees.fs_path(saved_inode_link), _copy_trees.fs_path(wt_ct.path / "img.bin"))
    _copy_trees.recover_copy_conflict_resolutions(wt_ct.path)
    assert not (wt_ct.path / "img.bin").exists()
    assert not tx_ct.exists()
    # 2d. Committed resolution preserves the selected created_target and clears marker.
    orig_link(_copy_trees.fs_path(saved_inode_link), _copy_trees.fs_path(wt_ct.path / "img.bin"))
    saved_inode_link.unlink()
    (meta_ct / "conflicts" / "unresolved.json").unlink()
    tx_ct_done = meta_ct / "pending" / f"{captured_journal['tx_name']}-done"
    tx_ct_done.mkdir(parents=True, exist_ok=True)
    (tx_ct_done / "rollback_incomplete.json").write_bytes(captured_journal["bytes"])
    _copy_trees.recover_copy_conflict_resolutions(wt_ct.path)
    assert (wt_ct.path / "img.bin").read_bytes() == b"\x00proj"
    assert not tx_ct_done.exists()
    await mgr.remove(wt_ct)

    # 3. Live rollback in _undo_created_children preserves a child edited after publication and
    #    keeps rollback_incomplete.json with unremoved_children instead of deleting user content.
    proj_uc = tmp_path / "r29_undo_child_edit"
    _write(proj_uc / "d" / "a.txt", "base-a\n")
    _write(proj_uc / "d" / "b.txt", "base-b\n")
    wt_uc = await mgr.create(proj_uc, tmp_path / "copies" / "r29_uc")
    _write(proj_uc / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt_uc.path / "d")
    _write(wt_uc.path / "d", "copy-file-d\n")
    wt_uc = await mgr.prepare_conflicts(wt_uc, await mgr.merge_back(wt_uc))
    (wt_uc.path / "d" / "a.txt").unlink()
    (wt_uc.path / "d" / "b.txt").unlink()
    orig_copyfile = shutil.copyfile
    uc_calls = {"n": 0}

    def edit_a_and_fail_b(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        uc_calls["n"] += 1
        if uc_calls["n"] == 2:
            _write(wt_uc.path / "d" / "a.txt", "user-saved-over-a\n")
            raise OSError("simulated failure on child b")
        return orig_copyfile(src, dst, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", edit_a_and_fail_b)
        with pytest.raises(WorktreeError, match="simulated failure on child b"):
            await mgr.resolve_conflict(wt_uc, "d", choose="project")
    assert (wt_uc.path / "d" / "a.txt").read_text(encoding="utf-8") == "user-saved-over-a\n"
    meta_uc = _copy_trees.copy_meta_dir(wt_uc.path)
    assert _copy_trees._has_incomplete_rollback(meta_uc) is True
    uc_markers = list((meta_uc / "pending").glob("resolve-bak-*/rollback_incomplete.json"))
    assert len(uc_markers) == 1
    assert "d/a.txt" in json.loads(uc_markers[0].read_text(encoding="utf-8")).get("unremoved_children", [])
    await mgr.remove(wt_uc)

    # 4. Cancelling BranchCommit after writing pending_commit but BEFORE update-ref installs the
    #    branch, then undoing the edits and retrying the same BranchCommit, clears the unused
    #    pending record so default landing and remove_if_untouched are unblocked.
    if not REAL_GIT_TOO_OLD:
        local, _bare, _other = _make_repo_with_remote(tmp_path / "r29_unused_pending")
        wt = await mgr.create(local, tmp_path / "r29_wts" / "wt_cancel", RemoteDefaultBranch(fetch=False))
        orig_a = (wt.path / "a.txt").read_text(encoding="utf-8")
        _write(wt.path / "a.txt", "temp-edit\nline2\nline3\nline4\nline5\n")

        orig_git = mgr._git
        cancelled_update = {"done": False}

        async def cancel_before_update_ref(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not cancelled_update["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r29-cancel" in args:
                cancelled_update["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_before_update_ref)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt, BranchCommit(branch="feat/r29-cancel", remote="origin", message="cancelled"))

        assert cancelled_update["done"] is True
        assert await mgr.has_pending_delivery(wt) is True
        # Undo edits so retry hits the no-change path while branch was never created.
        _write(wt.path / "a.txt", orig_a)
        assert await mgr.has_changes(wt) is False
        retry = await mgr.merge_back(wt, BranchCommit(branch="feat/r29-cancel", remote="origin", message="retry"))
        assert retry.status == "unchanged", retry.detail
        assert await mgr.has_pending_delivery(wt) is False
        assert await mgr.remove_if_untouched(wt) == "removed"
        assert not wt.path.exists()

        # 4b. Local-only BranchCommit cancelled before update-ref also clears cleanly on unchanged retry.
        wt_loc = await mgr.create(local, tmp_path / "r29_wts" / "wt_cancel_local", RemoteDefaultBranch(fetch=False))
        _write(wt_loc.path / "a.txt", "temp-local-edit\nline2\nline3\nline4\nline5\n")
        cancelled_loc = {"done": False}

        async def cancel_local_update_ref(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not cancelled_loc["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r29-local" in args:
                cancelled_loc["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_local_update_ref)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_loc, BranchCommit(branch="feat/r29-local", message="cancelled local"))
        assert cancelled_loc["done"] is True
        assert await mgr.has_pending_delivery(wt_loc) is True
        _write(wt_loc.path / "a.txt", orig_a)
        retry_loc = await mgr.merge_back(wt_loc, BranchCommit(branch="feat/r29-local", message="retry local"))
        assert retry_loc.status == "unchanged", retry_loc.detail
        assert await mgr.has_pending_delivery(wt_loc) is False
        assert await mgr.remove_if_untouched(wt_loc) == "removed"
        assert not wt_loc.path.exists()


@pytest.mark.skipif(REAL_GIT_TOO_OLD, reason="git >= 2.38 required")
async def test_round30_codex_revalidate_remote_ref_before_skipping_push(tmp_path: Path) -> None:
    """Verify retrying remote BranchCommit revalidates the live remote ref instead of trusting cached pushed_targets."""
    mgr = WorktreeManager()
    local, bare, other = _make_repo_with_remote(tmp_path / "r30_reval_remote")
    wt = await mgr.create(local, tmp_path / "r30_wts" / "wt1", RemoteDefaultBranch(fetch=False))
    _write(wt.path / "a.txt", "delivered-v1\nline2\nline3\nline4\nline5\n")
    first = await mgr.merge_back(wt, BranchCommit(branch="feat/r30-remote", remote="origin", message="v1"))
    assert first.status == "landed" and first.commit
    assert _git(bare, "rev-parse", "refs/heads/feat/r30-remote").strip() == first.commit

    # 1. If the remote branch still matches, retrying without edits returns unchanged.
    same = await mgr.merge_back(wt, BranchCommit(branch="feat/r30-remote", remote="origin", message="v1 retry"))
    assert same.status == "unchanged"

    # 2. If the remote branch was deleted on the bare remote, retrying re-pushes it and returns landed.
    _git(bare, "update-ref", "-d", "refs/heads/feat/r30-remote")
    restored = await mgr.merge_back(wt, BranchCommit(branch="feat/r30-remote", remote="origin", message="restore"))
    assert restored.status == "landed", restored.detail
    assert _git(bare, "rev-parse", "refs/heads/feat/r30-remote").strip() == first.commit

    # 3. If the remote branch was reset to a diverged commit, retrying returns a recoverable failure
    #    rather than falsely claiming unchanged or force-overwriting the remote branch.
    _git(other, "fetch", "-q", "origin")
    _git(other, "checkout", "-q", "-B", "feat/r30-remote", "origin/main")
    _write(other / "other.txt", "diverged-remote-work\n")
    _git(other, "add", "other.txt")
    _git(other, "commit", "-q", "--no-gpg-sign", "-m", "diverged")
    diverged_sha = _git(other, "rev-parse", "HEAD").strip()
    _git(other, "push", "-q", "--force", "origin", "feat/r30-remote")
    assert _git(bare, "rev-parse", "refs/heads/feat/r30-remote").strip() == diverged_sha

    failed = await mgr.merge_back(wt, BranchCommit(branch="feat/r30-remote", remote="origin", message="diverged retry"))
    assert failed.status == "failed", failed
    assert _git(bare, "rev-parse", "refs/heads/feat/r30-remote").strip() == diverged_sha
    await mgr.remove(wt)


async def test_round30_coderabbit_exclusive_target_raw_oexcl_and_ambiguous_remote_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Round-30 CodeRabbit fixes: absent target refuses concurrent overwrite (normal & EXDEV), O_EXCL raw partial write rolls back cleanly while preserving external edits, and non-absent differing remote ref keeps pending intent."""
    mgr = WorktreeManager()

    # 1. Absent main target refuses to overwrite a file created concurrently right before publish
    #    on BOTH normal and EXDEV fallback paths, keeping the file and unresolved.json intact.
    for force_exdev in (False, True):
        proj_at = tmp_path / f"r30_absent_target_exdev_{force_exdev}"
        (proj_at / "img.bin").parent.mkdir(parents=True, exist_ok=True)
        (proj_at / "img.bin").write_bytes(b"\x00base")
        wt_at = await mgr.create(proj_at, tmp_path / "copies" / f"r30_at_{force_exdev}")
        (proj_at / "img.bin").write_bytes(b"\x00proj")
        (wt_at.path / "img.bin").write_bytes(b"\x00copy")
        wt_at = await mgr.prepare_conflicts(wt_at, await mgr.merge_back(wt_at))
        (wt_at.path / "img.bin").unlink()
        orig_link = os.link
        calls = {"n": 0}

        def concurrent_appear_on_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            if os.fspath(dst).endswith("img.bin"):
                calls["n"] += 1
                if force_exdev and calls["n"] == 1:
                    raise OSError(errno.EXDEV, "simulated cross-device link")
                (wt_at.path / "img.bin").write_bytes(b"\x00concurrent-user")
            orig_link(src, dst, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(os, "link", concurrent_appear_on_link)
            with pytest.raises(WorktreeError, match="appeared concurrently"):
                await mgr.resolve_conflict(wt_at, "img.bin", choose="project")
        assert (wt_at.path / "img.bin").read_bytes() == b"\x00concurrent-user"
        assert "img.bin" in _copy_trees.unresolved_non_marker_conflicts(wt_at.path)
        assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_at.path))
        await mgr.remove(wt_at)

    # 2. O_EXCL fallback partial write (e.g. ENOSPC after partial raw write) rolls back cleanly when
    #    the partial file still belongs to this write, without leaving unremoved_children.
    proj_pw = tmp_path / "r30_oexcl_partial"
    _write(proj_pw / "d" / "a.txt", "base-a\n")
    _write(proj_pw / "d" / "b.txt", "base-b\n")
    wt_pw = await mgr.create(proj_pw, tmp_path / "copies" / "r30_pw")
    _write(proj_pw / "d" / "a.txt", "proj-a-content\n")
    shutil.rmtree(wt_pw.path / "d")
    _write(wt_pw.path / "d", "copy-file-d\n")
    wt_pw = await mgr.prepare_conflicts(wt_pw, await mgr.merge_back(wt_pw))
    (wt_pw.path / "d" / "a.txt").unlink()
    (wt_pw.path / "d" / "b.txt").unlink()
    orig_write = os.write
    orig_link2 = os.link
    write_state: dict[str, Any] = {"calls": 0, "payload": b""}

    def no_hardlinks(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst).endswith("a.txt"):
            raise OSError(errno.EPERM, "hard links not supported")
        orig_link2(src, dst, *args, **kwargs)

    def partial_enospc_write(fd: int, data: Any) -> int:
        buf = bytes(data)
        write_state["calls"] += 1
        if write_state["calls"] == 1:
            write_state["payload"] = buf
            return orig_write(fd, buf[:4])
        if write_state["calls"] == 2:
            assert buf == write_state["payload"][4:]
            raise OSError(errno.ENOSPC, "simulated disk full mid-write")
        return orig_write(fd, data)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", no_hardlinks)
        mp.setattr(os, "write", partial_enospc_write)
        with pytest.raises(WorktreeError, match="simulated disk full mid-write"):
            await mgr.resolve_conflict(wt_pw, "d", choose="project")
    assert write_state["calls"] == 2
    assert not (wt_pw.path / "d" / "a.txt").exists()
    assert not _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt_pw.path))
    await mgr.remove(wt_pw)

    # 3. When a pending remote branch commit is not installed locally and the remote branch EXISTS
    #    with a different OID, no-change retry keeps the pending intent and returns failed (ambiguous).
    if not REAL_GIT_TOO_OLD:
        local, _bare, other = _make_repo_with_remote(tmp_path / "r30_ambig_remote_pending")
        wt_amb = await mgr.create(local, tmp_path / "r30_wts" / "wt_amb", RemoteDefaultBranch(fetch=False))
        orig_a = (wt_amb.path / "a.txt").read_text(encoding="utf-8")
        _write(wt_amb.path / "a.txt", "pending-c\nline2\nline3\nline4\nline5\n")
        orig_git = mgr._git
        hit_update = {"done": False}

        async def cancel_before_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_update["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r30-amb" in args:
                hit_update["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_before_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_amb, BranchCommit(branch="feat/r30-amb", remote="origin", message="c"))
        assert hit_update["done"] is True
        # Push a different commit D to the remote branch so remote_oid is neither None nor pending_commit.
        _git(other, "fetch", "-q", "origin")
        _git(other, "checkout", "-q", "-B", "feat/r30-amb", "origin/main")
        _write(other / "remote_d.txt", "commit-d\n")
        _git(other, "add", "remote_d.txt")
        _git(other, "commit", "-q", "--no-gpg-sign", "-m", "commit D")
        _git(other, "push", "-q", "origin", "feat/r30-amb")

        _write(wt_amb.path / "a.txt", orig_a)
        amb_res = await mgr.merge_back(wt_amb, BranchCommit(branch="feat/r30-amb", remote="origin", message="retry"))
        assert amb_res.status == "failed", amb_res
        assert "pending commit" in amb_res.detail
        assert await mgr.has_pending_delivery(wt_amb) is True
        assert await mgr.remove_if_untouched(wt_amb) == "pending_delivery"
        await mgr.remove(wt_amb)

        # 3b. When branch A was already delivered to remote and a follow-up commit C is cancelled
        #     before update-ref, undoing edits and retrying confirms both local & remote are still
        #     at A, clears unused pending C, returns unchanged, and unblocks remove_if_untouched().
        wt_cont = await mgr.create(local, tmp_path / "r30_wts" / "wt_cont", RemoteDefaultBranch(fetch=False))
        _write(wt_cont.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        res_a = await mgr.merge_back(wt_cont, BranchCommit(branch="feat/r30-cont", remote="origin", message="commit A"))
        assert res_a.status == "landed" and res_a.commit
        _write(wt_cont.path / "a.txt", "commit-c-cancelled\nline2\nline3\nline4\nline5\n")
        hit_cont = {"done": False}

        async def cancel_cont_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_cont["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r30-cont" in args:
                hit_cont["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_cont_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_cont, BranchCommit(branch="feat/r30-cont", remote="origin", message="commit C"))
        assert hit_cont["done"] is True
        assert await mgr.has_pending_delivery(wt_cont) is True
        _write(wt_cont.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        cont_retry = await mgr.merge_back(wt_cont, BranchCommit(branch="feat/r30-cont", remote="origin", message="retry"))
        assert cont_retry.status == "unchanged", cont_retry.detail
        assert await mgr.has_pending_delivery(wt_cont) is False
        assert await mgr.remove_if_untouched(wt_cont) == "removed"
        assert not wt_cont.path.exists()


async def test_round32_coderabbit_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Round-32 CodeRabbit fixes: fail-closed landing_intent read, tracked created_dirs rollback, copy auto-expiry recovery guard, indeterminate push preservation, and uninstalled pending follow-up reconciliation before re-push."""
    mgr = WorktreeManager()

    # 1 & 3. _read_landing_intent / _has_incomplete_rollback fail closed on EIO, and
    #        remove_if_untouched() refuses auto-expiry when unfinalized landing_intent or
    #        incomplete rollback exists (while manual remove() can still discard).
    proj1 = tmp_path / "r32_proj1"
    _write(proj1 / "a.txt", "base\n")
    wt1 = await mgr.create(proj1, tmp_path / "r32_wts" / "wt1")
    meta1 = _copy_trees.copy_meta_dir(wt1.path)
    assert _copy_trees._read_landing_intent(meta1) is None
    assert _copy_trees._has_unfinalized_landing_intent(meta1, wt1.path) is False
    assert _copy_trees._has_incomplete_rollback(meta1) is False

    # Simulate transient EIO when reading landing_intent.json -> must fail closed (never return None/False).
    orig_open = open
    intent_path_str = _copy_trees.fs_path(meta1 / "pending" / "landing_intent.json")

    def eio_on_intent(file: Any, *args: Any, **kwargs: Any) -> Any:
        if os.fspath(file) == intent_path_str:
            raise OSError(errno.EIO, "simulated EIO on landing_intent")
        return orig_open(file, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr("builtins.open", eio_on_intent)
        assert _copy_trees._read_landing_intent(meta1) == {"status": "corrupt"}
        assert _copy_trees._has_unfinalized_landing_intent(meta1, wt1.path) is True
        assert await mgr.remove_if_untouched(wt1, lambda _p: True) == "pending_delivery"
        assert wt1.path.exists() and meta1.exists()

    # Write a real unfinalized landing_intent.json -> remove_if_untouched returns pending_delivery
    # and keeps both copy directory and recovery metadata; manual remove() still discards.
    (meta1 / "pending").mkdir(parents=True, exist_ok=True)
    _write(meta1 / "pending" / "landing_intent.json", json.dumps({"digest": "stale-unfinalized-digest"}))
    assert _copy_trees._has_unfinalized_landing_intent(meta1, wt1.path) is True
    assert await mgr.remove_if_untouched(wt1, lambda _p: True) == "pending_delivery"
    assert wt1.path.exists() and (meta1 / "pending" / "landing_intent.json").is_file()
    await mgr.remove(wt1)
    assert not wt1.path.exists() and not meta1.exists()

    # Incomplete rollback marker also blocks remove_if_untouched() for working copies.
    wt1b = await mgr.create(proj1, tmp_path / "r32_wts" / "wt1b")
    meta1b = _copy_trees.copy_meta_dir(wt1b.path)
    prep_bak = meta1b / "pending" / "prep-bak-test"
    prep_bak.mkdir(parents=True, exist_ok=True)
    _write(prep_bak / "rollback_incomplete.json", json.dumps({"status": "rollback_failed"}))
    assert _copy_trees._has_incomplete_rollback(meta1b) is True
    assert await mgr.remove_if_untouched(wt1b, lambda _p: True) == "pending_delivery"
    assert wt1b.path.exists() and (prep_bak / "rollback_incomplete.json").is_file()
    await mgr.remove(wt1b)
    assert not wt1b.path.exists() and not meta1b.exists()

    # 2. Structural conflict rollback and crash recovery must preserve pre-existing empty
    #    directories while still pruning directories newly created by the transaction.
    proj2 = tmp_path / "r32_proj2"
    _write(proj2 / "keep.txt", "base\n")
    wt2 = await mgr.create(proj2, tmp_path / "r32_wts" / "wt2")
    _write(proj2 / "d" / "a.txt", "project-child\n")
    _write(wt2.path / "d", "worktree-file\n")
    c2 = await mgr.merge_back(wt2)
    assert c2.status == "conflict"
    await mgr.prepare_conflicts(wt2, c2)
    # Remove materialized d/a.txt so d/ is a pre-existing EMPTY directory before resolve_conflict().
    (wt2.path / "d" / "a.txt").unlink()
    assert (wt2.path / "d").is_dir() and not any((wt2.path / "d").iterdir())

    # 2a. Live rollback when resolving structural conflict: pre-existing empty d/ must survive.
    orig_atomic_json = _copy_trees._atomic_write_json

    def fail_on_unresolved(path: Path, data: Any) -> None:
        if path.name == "unresolved.json":
            raise OSError(errno.EIO, "simulated failure before unresolved commit")
        orig_atomic_json(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", fail_on_unresolved)
        # Note: resolving the last conflict unlinks unresolved.json; add a second dummy entry or fail unlink.
        orig_unlink = os.unlink

        def fail_unresolved_unlink(target_path: Any, *args: Any, **kwargs: Any) -> None:
            if os.fspath(target_path).endswith("unresolved.json"):
                raise OSError(errno.EIO, "simulated unlink failure before commit")
            orig_unlink(target_path, *args, **kwargs)

        mp.setattr(os, "unlink", fail_unresolved_unlink)
        with pytest.raises(WorktreeError, match="simulated unlink failure before commit"):
            await mgr.resolve_conflict(wt2, "d", choose="project")
    assert not (wt2.path / "d" / "a.txt").exists()
    assert (wt2.path / "d").is_dir(), "pre-existing empty directory d/ must be preserved on live rollback"

    # 2b. Crash recovery: pre-existing empty d/ (not in created_dirs) is preserved, whereas a
    #     transaction-created directory (in created_dirs) is pruned once its child is undone.
    meta2 = _copy_trees.copy_meta_dir(wt2.path)
    unresolved_raw = json.loads((meta2 / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))
    merge_id2 = unresolved_raw["entries"]["d"]["merge_id"]
    _write(wt2.path / "d" / "a.txt", "project-child\n")
    st_a = os.lstat(_copy_trees.fs_path(wt2.path / "d" / "a.txt"))
    sha_a = _copy_trees._hash_file(_copy_trees.fs_path(wt2.path / "d" / "a.txt"))
    tx_keep = meta2 / "pending" / "resolve-bak-keepdir"
    tx_keep.mkdir(parents=True, exist_ok=True)
    _write(
        tx_keep / "rollback_incomplete.json",
        json.dumps(
            {
                "status": "in_progress",
                "path": "d",
                "merge_id": merge_id2,
                "choose": "project",
                "copy_path": str(wt2.path),
                "target_backup": None,
                "created_target": None,
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [
                    {
                        "rel": "d/a.txt",
                        "kind": "file",
                        "sha256": sha_a,
                        "dev": st_a.st_dev,
                        "ino": st_a.st_ino,
                        **(
                            {"mode": stat.S_IMODE(st_a.st_mode)}
                            if sys.platform != "win32"
                            else {}
                        ),
                    }
                ],
                "created_dirs": [],
            }
        ),
    )
    _copy_trees.recover_copy_conflict_resolutions(wt2.path)
    assert not (wt2.path / "d" / "a.txt").exists()
    assert (wt2.path / "d").is_dir(), "pre-existing empty directory d/ must be preserved on crash recovery"
    assert not tx_keep.exists()

    # Now remove d/ completely so resolve_conflict creates d/ itself; failing commit must prune created d/.
    (wt2.path / "d").rmdir()
    assert not (wt2.path / "d").exists()
    with monkeypatch.context() as mp:
        orig_unlink2 = os.unlink

        def fail_unresolved_unlink2(target_path: Any, *args: Any, **kwargs: Any) -> None:
            if os.fspath(target_path).endswith("unresolved.json"):
                raise OSError(errno.EIO, "simulated unlink failure 2")
            orig_unlink2(target_path, *args, **kwargs)

        mp.setattr(os, "unlink", fail_unresolved_unlink2)
        with pytest.raises(WorktreeError, match="simulated unlink failure 2"):
            await mgr.resolve_conflict(wt2, "d", choose="project")
    assert not (wt2.path / "d" / "a.txt").exists()
    assert not (wt2.path / "d").exists(), "newly created empty directory d/ should be pruned on rollback"
    await mgr.remove(wt2)

    # 4 & 5. Git remote push indeterminate outcome preservation + uninstalled pending follow-up
    #        reconciliation before re-push when remote was externally rewound to ancestor D.
    if not REAL_GIT_TOO_OLD:
        local, bare, other = _make_repo_with_remote(tmp_path / "r32_git_remote")
        # 4. Remote accepts first push, then connection drops before ack -> git exits non-zero
        #    without porcelain '!' rejection. Local ref & pending intent must be preserved so
        #    retrying detects remote_oid == pending_commit and finishes cleanly.
        wt_drop = await mgr.create(local, tmp_path / "r32_wts" / "wt_drop", RemoteDefaultBranch(fetch=False))
        _write(wt_drop.path / "a.txt", "drop-after-accept\nline2\nline3\nline4\nline5\n")
        orig_git = mgr._git
        dropped_once = {"done": False}

        async def drop_after_remote_accept(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not dropped_once["done"] and args and args[0] == "push":
                dropped_once["done"] = True
                real_res = await orig_git(cwd, *args, **kwargs)
                assert real_res.ok, real_res.stderr
                return dataclasses.replace(
                    real_res,
                    returncode=128,
                    stdout=b"",
                    stderr=b"fatal: connection reset by peer\n",
                )
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", drop_after_remote_accept)
            drop_res = await mgr.merge_back(
                wt_drop, BranchCommit(branch="feat/r32-drop", remote="origin", message="drop push")
            )
        assert dropped_once["done"] is True
        assert drop_res.status == "failed" and "remote outcome unconfirmed" in drop_res.detail
        remote_oid = _git(bare, "rev-parse", "refs/heads/feat/r32-drop").strip()
        local_oid = _git(local, "rev-parse", "refs/heads/feat/r32-drop").strip()
        assert remote_oid and local_oid == remote_oid
        assert await mgr.has_pending_delivery(wt_drop) is True
        assert await mgr.remove_if_untouched(wt_drop) == "pending_delivery"

        recovered = await mgr.merge_back(
            wt_drop, BranchCommit(branch="feat/r32-drop", remote="origin", message="retry drop")
        )
        assert recovered.status == "landed" and recovered.commit == remote_oid, recovered.detail
        assert await mgr.has_pending_delivery(wt_drop) is False
        assert await mgr.remove_if_untouched(wt_drop) == "removed"

        # 5. Branch delivered A; follow-up C is cancelled before update-ref; remote is rewound to
        #    ancestor D; user undoes C and retries. Must NOT fast-forward remote back to A; must
        #    keep pending C intent and report failed until remote matches recorded A.
        wt_rw = await mgr.create(local, tmp_path / "r32_wts" / "wt_rw", RemoteDefaultBranch(fetch=False))
        base_d = _git(bare, "rev-parse", "refs/heads/main").strip()
        _write(wt_rw.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        res_a = await mgr.merge_back(wt_rw, BranchCommit(branch="feat/r32-rw", remote="origin", message="commit A"))
        assert res_a.status == "landed" and res_a.commit
        commit_a = res_a.commit

        _write(wt_rw.path / "a.txt", "commit-c-pending\nline2\nline3\nline4\nline5\n")
        hit_rw = {"done": False}

        async def cancel_rw_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_rw["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r32-rw" in args:
                hit_rw["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_rw_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_rw, BranchCommit(branch="feat/r32-rw", remote="origin", message="commit C"))
        assert hit_rw["done"] is True
        assert await mgr.has_pending_delivery(wt_rw) is True

        # Externally rewind remote branch to ancestor D (base_d).
        _git(other, "fetch", "-q", "origin")
        _git(other, "push", "-q", "--force", "origin", f"{base_d}:refs/heads/feat/r32-rw")
        assert _git(bare, "rev-parse", "refs/heads/feat/r32-rw").strip() == base_d

        # Undo worktree edits back to A and retry -> must refuse to re-push A over D.
        _write(wt_rw.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        rw_retry = await mgr.merge_back(wt_rw, BranchCommit(branch="feat/r32-rw", remote="origin", message="retry"))
        assert rw_retry.status == "failed", rw_retry
        assert "pending commit" in rw_retry.detail
        assert _git(bare, "rev-parse", "refs/heads/feat/r32-rw").strip() == base_d
        assert await mgr.has_pending_delivery(wt_rw) is True
        assert await mgr.remove_if_untouched(wt_rw) == "pending_delivery"

        # Restore remote back to recorded A -> retry confirms A, clears C, and returns unchanged.
        _git(local, "push", "-q", "origin", f"{commit_a}:refs/heads/feat/r32-rw")
        ok_clear = await mgr.merge_back(wt_rw, BranchCommit(branch="feat/r32-rw", remote="origin", message="retry"))
        assert ok_clear.status == "unchanged", ok_clear.detail
        assert await mgr.has_pending_delivery(wt_rw) is False
        assert await mgr.remove_if_untouched(wt_rw) == "removed"
        assert not wt_rw.path.exists()


async def test_round33_coderabbit_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Round-33 CodeRabbit fixes: tracked dir EIO keeps rollback marker while nonempty user dirs clear cleanly, cross-remote delivery refuses overwriting unverified pending push intent, and porcelain [remote failure] preserves delivery intent."""
    mgr = WorktreeManager()

    # 1. Directory rollback I/O failure keeps rollback_incomplete.json on both live rollback and
    #    crash recovery until rmdir succeeds, while user-added files inside the directory are
    #    preserved without recursive deletion and still allow clearing the marker.
    proj = tmp_path / "r33_proj"
    _write(proj / "keep.txt", "base\n")
    wt = await mgr.create(proj, tmp_path / "r33_wts" / "wt1")
    _write(proj / "d" / "sub" / "a.txt", "project-nested\n")
    _write(wt.path / "d", "worktree-file\n")
    conf = await mgr.merge_back(wt)
    assert conf.status == "conflict"
    await mgr.prepare_conflicts(wt, conf)
    shutil.rmtree(wt.path / "d")
    assert not (wt.path / "d").exists()

    meta = _copy_trees.copy_meta_dir(wt.path)
    orig_unlink = os.unlink
    orig_rmdir = os.rmdir

    def fail_commit_unlink(target_path: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(target_path).endswith("unresolved.json"):
            raise OSError(errno.EIO, "simulated commit failure")
        orig_unlink(target_path, *args, **kwargs)

    def eio_on_sub_rmdir(target_path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.fspath(target_path).replace("\\", "/")
        if norm.endswith("/d/sub"):
            raise OSError(errno.EIO, "simulated rmdir EIO")
        orig_rmdir(target_path, *args, **kwargs)

    # 1a. Live rollback hits EIO removing d/sub -> keeps rollback marker with both d and d/sub.
    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_commit_unlink)
        mp.setattr(os, "rmdir", eio_on_sub_rmdir)
        with pytest.raises(WorktreeError, match="simulated commit failure"):
            await mgr.resolve_conflict(wt, "d", choose="project")
    assert not (wt.path / "d" / "sub" / "a.txt").exists()
    assert (wt.path / "d" / "sub").is_dir()
    assert _copy_trees._has_incomplete_rollback(meta) is True

    # 1b. Restart recovery while EIO persists -> keeps rollback marker intact.
    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", eio_on_sub_rmdir)
        _copy_trees.recover_copy_conflict_resolutions(wt.path)
    assert _copy_trees._has_incomplete_rollback(meta) is True
    assert (wt.path / "d" / "sub").is_dir()

    # Once storage recovers -> recovery removes both d/sub and d and clears the marker.
    _copy_trees.recover_copy_conflict_resolutions(wt.path)
    assert _copy_trees._has_incomplete_rollback(meta) is False
    assert not (wt.path / "d").exists()

    # 1c. User adds a file inside newly created d/sub before commit fails -> user file & dir
    #     survive without recursive deletion and rollback marker clears cleanly.
    def add_user_file_and_fail_commit(target_path: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(target_path).endswith("unresolved.json"):
            _write(wt.path / "d" / "sub" / "user_keep.txt", "user-content\n")
            raise OSError(errno.EIO, "simulated commit failure with user file")
        orig_unlink(target_path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", add_user_file_and_fail_commit)
        with pytest.raises(WorktreeError, match="simulated commit failure with user file"):
            await mgr.resolve_conflict(wt, "d", choose="project")
    assert not (wt.path / "d" / "sub" / "a.txt").exists()
    assert (wt.path / "d" / "sub" / "user_keep.txt").read_text(encoding="utf-8") == "user-content\n"
    assert _copy_trees._has_incomplete_rollback(meta) is False
    await mgr.remove(wt)

    # 3 (unit). _push_porcelain_definitely_rejected only treats [rejected] / [remote rejected] as definite rejections.
    ref = "refs/heads/feat/test"
    assert worktrees._push_porcelain_definitely_rejected(
        f"To origin\n!\tdeadbeef:{ref}\t[rejected] (non-fast-forward)\nDone\n".encode(), ref
    ) is True
    assert worktrees._push_porcelain_definitely_rejected(
        f"To origin\n!\tdeadbeef:{ref}\t[rejected] (stale info)\nDone\n".encode(), ref
    ) is True
    assert worktrees._push_porcelain_definitely_rejected(
        f"To origin\n!\tdeadbeef:{ref}\t[remote rejected] (pre-receive hook declined)\nDone\n".encode(), ref
    ) is True
    assert worktrees._push_porcelain_definitely_rejected(
        f"To origin\n!\tdeadbeef:{ref}\t[remote failure] (remote failed to report status)\nDone\n".encode(), ref
    ) is False
    assert worktrees._push_porcelain_definitely_rejected(
        f"To origin\n!\tdeadbeef:{ref}\t[remote failure]\nDone\n".encode(), ref
    ) is False
    assert worktrees._push_porcelain_definitely_rejected(b"", ref) is False

    # 2 & 3 (integration). Cross-remote pending intent protection + [remote failure] preservation.
    if not REAL_GIT_TOO_OLD:
        local, bare_x, other = _make_repo_with_remote(tmp_path / "r33_git")
        bare_y = tmp_path / "r33_bare_y.git"
        _git(tmp_path, "init", "--bare", "-b", "main", str(bare_y))
        _git(local, "remote", "add", "mirror", str(bare_y))
        _git(local, "push", "-q", "mirror", "main")
        orig_git = mgr._git

        # 2. Branch delivered A to origin (X); follow-up C to origin cancelled before update-ref;
        #    origin rewound to ancestor D; user undoes C and attempts delivering to empty mirror (Y).
        #    Must refuse overwriting origin's unverified pending intent, then reject origin retry too.
        wt_x = await mgr.create(local, tmp_path / "r33_wts" / "wt_x", RemoteDefaultBranch(fetch=False))
        base_d = _git(bare_x, "rev-parse", "refs/heads/main").strip()
        _write(wt_x.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        res_a = await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="origin", message="A"))
        assert res_a.status == "landed" and res_a.commit
        commit_a = res_a.commit

        _write(wt_x.path / "a.txt", "commit-c\nline2\nline3\nline4\nline5\n")
        hit_c = {"done": False}

        async def cancel_c_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_c["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r33-cross" in args:
                hit_c["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_c_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="origin", message="C"))
        assert hit_c["done"] is True

        _git(other, "fetch", "-q", "origin")
        _git(other, "push", "-q", "--force", "origin", f"{base_d}:refs/heads/feat/r33-cross")
        _write(wt_x.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")

        # Trying mirror (Y) must be refused and must NOT clear origin's pending C intent.
        y_res = await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="mirror", message="to Y"))
        assert y_res.status == "failed" and "pending branch push" in y_res.detail
        assert _git(bare_y, "show-ref", "--verify", "refs/heads/feat/r33-cross", check=False).strip() == ""
        assert await mgr.has_pending_delivery(wt_x) is True

        # Retrying origin (X) still sees unverified C while X is at D -> still fails, X stays at D.
        x_retry = await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="origin", message="retry X"))
        assert x_retry.status == "failed" and "pending commit" in x_retry.detail
        assert _git(bare_x, "rev-parse", "refs/heads/feat/r33-cross").strip() == base_d

        # Restore X to A -> same-target retry clears C and returns unchanged, unblocking mirror (Y).
        _git(local, "push", "-q", "origin", f"{commit_a}:refs/heads/feat/r33-cross")
        x_ok = await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="origin", message="retry X ok"))
        assert x_ok.status == "unchanged", x_ok.detail
        assert await mgr.has_pending_delivery(wt_x) is False
        y_ok = await mgr.merge_back(wt_x, BranchCommit(branch="feat/r33-cross", remote="mirror", message="to Y ok"))
        assert y_ok.status == "landed" and y_ok.commit == commit_a, y_ok.detail
        assert _git(bare_y, "rev-parse", "refs/heads/feat/r33-cross").strip() == commit_a
        await mgr.remove(wt_x)

        # 3. Integration: [remote failure] porcelain status after remote accepted first push
        #    must preserve local branch and pending delivery intent so retry finishes cleanly.
        wt_rf = await mgr.create(local, tmp_path / "r33_wts" / "wt_rf", RemoteDefaultBranch(fetch=False))
        _write(wt_rf.path / "a.txt", "remote-failure-payload\nline2\nline3\nline4\nline5\n")
        rf_once = {"done": False}

        async def remote_failure_after_accept(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not rf_once["done"] and args and args[0] == "push":
                rf_once["done"] = True
                real_res = await orig_git(cwd, *args, **kwargs)
                assert real_res.ok, real_res.stderr
                oid = _git(bare_x, "rev-parse", "refs/heads/feat/r33-rfail").strip()
                return dataclasses.replace(
                    real_res,
                    returncode=1,
                    stdout=f"To origin\n!\t{oid}:refs/heads/feat/r33-rfail\t[remote failure] (remote failed to report status)\nDone\n".encode(),
                    stderr=b"error: failed to push some refs to 'origin'\n",
                )
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", remote_failure_after_accept)
            rf_res = await mgr.merge_back(
                wt_rf, BranchCommit(branch="feat/r33-rfail", remote="origin", message="remote failure")
            )
        assert rf_once["done"] is True
        assert rf_res.status == "failed" and "remote outcome unconfirmed" in rf_res.detail
        remote_rf = _git(bare_x, "rev-parse", "refs/heads/feat/r33-rfail").strip()
        local_rf = _git(local, "rev-parse", "refs/heads/feat/r33-rfail").strip()
        assert remote_rf and local_rf == remote_rf
        assert await mgr.has_pending_delivery(wt_rf) is True

        rf_recovered = await mgr.merge_back(
            wt_rf, BranchCommit(branch="feat/r33-rfail", remote="origin", message="retry rfail")
        )
        assert rf_recovered.status == "landed" and rf_recovered.commit == remote_rf, rf_recovered.detail
        assert await mgr.has_pending_delivery(wt_rf) is False
        await mgr.remove(wt_rf)


async def test_round34_coderabbit_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Round-34 CodeRabbit fixes: tracked dir identity verification before retry rmdir and pre-divergence reconciliation of uninstalled pending commit on new-edit retries."""
    mgr = WorktreeManager()

    # 1. Directory identity verification on rollback/recovery retry:
    #    1a. If rollback rmdir hits EIO and the user replaces d/sub with a fresh empty directory
    #        before recovery retries, recovery must preserve the new directory, keep the marker,
    #        and report the path; restoring the original directory lets recovery clean it up.
    proj = tmp_path / "r34_proj"
    _write(proj / "keep.txt", "base\n")
    wt = await mgr.create(proj, tmp_path / "r34_wts" / "wt1")
    _write(proj / "d" / "sub" / "a.txt", "project-nested\n")
    _write(wt.path / "d", "worktree-file\n")
    conf = await mgr.merge_back(wt)
    assert conf.status == "conflict"
    await mgr.prepare_conflicts(wt, conf)
    shutil.rmtree(wt.path / "d")

    meta = _copy_trees.copy_meta_dir(wt.path)
    orig_unlink = os.unlink
    orig_rmdir = os.rmdir

    def fail_commit_unlink(target_path: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(target_path).endswith("unresolved.json"):
            raise OSError(errno.EIO, "simulated commit failure")
        orig_unlink(target_path, *args, **kwargs)

    def eio_on_sub_rmdir(target_path: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(target_path).replace("\\", "/").endswith("/d/sub"):
            raise OSError(errno.EIO, "simulated rmdir EIO")
        orig_rmdir(target_path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_commit_unlink)
        mp.setattr(os, "rmdir", eio_on_sub_rmdir)
        with pytest.raises(WorktreeError, match="simulated commit failure"):
            await mgr.resolve_conflict(wt, "d", choose="project")
    assert _copy_trees._has_incomplete_rollback(meta) is True
    markers = list((meta / "pending").glob("resolve-bak-*/rollback_incomplete.json"))
    assert len(markers) == 1
    mdata = json.loads(markers[0].read_text(encoding="utf-8"))
    assert all(rec["status"] == "created" and rec["ino"] > 0 for rec in mdata["created_dirs"])
    assert "d/sub" in mdata.get("unremoved_dirs", [])

    # Move original d/sub aside (keeping its inode allocated) and create a brand-new empty d/sub.
    moved_sub = tmp_path / "r34_moved_orig_sub"
    os.rename(wt.path / "d" / "sub", moved_sub)
    os.mkdir(wt.path / "d" / "sub")
    _copy_trees.recover_copy_conflict_resolutions(wt.path)
    assert (wt.path / "d" / "sub").is_dir(), "user's replacement empty directory must NOT be deleted"
    assert _copy_trees._has_incomplete_rollback(meta) is True
    mdata_after = json.loads(markers[0].read_text(encoding="utf-8"))
    assert "d/sub" in mdata_after.get("unremoved_dirs", [])

    # Put the original directory back -> identity matches again, so recovery removes d/sub and d.
    os.rmdir(wt.path / "d" / "sub")
    os.rename(moved_sub, wt.path / "d" / "sub")
    _copy_trees.recover_copy_conflict_resolutions(wt.path)
    assert _copy_trees._has_incomplete_rollback(meta) is False
    assert not (wt.path / "d").exists()

    # 1b. A journal entry stuck in "creating" (unconfirmed ownership) while directory exists
    #     must stay fail-closed and preserve both directory and marker.
    unresolved_raw = json.loads((meta / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))
    merge_id = unresolved_raw["entries"]["d"]["merge_id"]
    (wt.path / "d").mkdir()
    tx_creating = meta / "pending" / "resolve-bak-creating"
    tx_creating.mkdir(parents=True, exist_ok=True)
    _write(
        tx_creating / "rollback_incomplete.json",
        json.dumps(
            {
                "status": "in_progress",
                "path": "d",
                "merge_id": merge_id,
                "choose": "project",
                "copy_path": str(wt.path),
                "target_backup": None,
                "created_target": None,
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [],
                "created_dirs": [{"rel": "d", "status": "creating"}],
            }
        ),
    )
    _copy_trees.recover_copy_conflict_resolutions(wt.path)
    assert (wt.path / "d").is_dir(), "directory with unconfirmed 'creating' status must be preserved"
    assert _copy_trees._has_incomplete_rollback(meta) is True
    c_data = json.loads((tx_creating / "rollback_incomplete.json").read_text(encoding="utf-8"))
    assert c_data.get("unremoved_dirs") == ["d"]
    await mgr.remove(wt)

    # 2. Pre-divergence reconciliation when user makes NEW edits after an uninstalled pending
    #    follow-up C and remote was externally rewound to ancestor D: must reject without pushing
    #    or overwriting C, and once remote is restored to A, allow delivering the new edits.
    if not REAL_GIT_TOO_OLD:
        local, bare, other = _make_repo_with_remote(tmp_path / "r34_git")
        wt_e = await mgr.create(local, tmp_path / "r34_wts" / "wt_e", RemoteDefaultBranch(fetch=False))
        base_d = _git(bare, "rev-parse", "refs/heads/main").strip()
        _write(wt_e.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        res_a = await mgr.merge_back(wt_e, BranchCommit(branch="feat/r34-edit", remote="origin", message="A"))
        assert res_a.status == "landed" and res_a.commit
        commit_a = res_a.commit

        _write(wt_e.path / "a.txt", "commit-c-pending\nline2\nline3\nline4\nline5\n")
        orig_git = mgr._git
        hit_c = {"done": False}

        async def cancel_c_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_c["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r34-edit" in args:
                hit_c["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_c_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_e, BranchCommit(branch="feat/r34-edit", remote="origin", message="C"))
        assert hit_c["done"] is True
        common_r34 = Path(_git(local, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        saved_pending = worktrees._noted_delivery(common_r34, wt_e.path, strict=True)
        expected_pending_triple = (
            saved_pending.get("pending_branch"),
            saved_pending.get("pending_commit"),
            saved_pending.get("pending_push_target"),
        )
        assert all(expected_pending_triple), expected_pending_triple

        # Externally rewind remote branch to ancestor D.
        _git(other, "fetch", "-q", "origin")
        _git(other, "push", "-q", "--force", "origin", f"{base_d}:refs/heads/feat/r34-edit")
        assert _git(bare, "rev-parse", "refs/heads/feat/r34-edit").strip() == base_d

        # User makes NEW edits (diverging into the new-commit path) and retries same target:
        # must fail BEFORE creating/pushing a new commit and preserve pending C unchanged.
        _write(wt_e.path / "a.txt", "commit-e-new-edit\nline2\nline3\nline4\nline5\n")
        blocked = await mgr.merge_back(wt_e, BranchCommit(branch="feat/r34-edit", remote="origin", message="E"))
        assert blocked.status == "failed" and "pending commit" in blocked.detail
        assert _git(bare, "rev-parse", "refs/heads/feat/r34-edit").strip() == base_d
        assert _git(local, "rev-parse", "refs/heads/feat/r34-edit").strip() == commit_a
        assert await mgr.has_pending_delivery(wt_e) is True
        after_blocked = worktrees._noted_delivery(common_r34, wt_e.path, strict=True)
        assert (
            after_blocked.get("pending_branch"),
            after_blocked.get("pending_commit"),
            after_blocked.get("pending_push_target"),
        ) == expected_pending_triple

        # Restore remote to confirmed A -> retrying with the new edits now succeeds and pushes E.
        _git(local, "push", "-q", "origin", f"{commit_a}:refs/heads/feat/r34-edit")
        delivered = await mgr.merge_back(wt_e, BranchCommit(branch="feat/r34-edit", remote="origin", message="E"))
        assert delivered.status == "landed" and delivered.commit and delivered.commit != commit_a, delivered.detail
        assert _git(bare, "rev-parse", "refs/heads/feat/r34-edit").strip() == delivered.commit
        assert await mgr.has_pending_delivery(wt_e) is False
        await mgr.remove(wt_e)


async def test_round35_codex_and_coderabbit_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Round-35 Codex + CodeRabbit fixes: prepare_conflicts forward revalidation preserves newer saves on writes and deletions, recorded remote OID reconciliation allows locally fast-forwarded branches, and owned-branch pushes bind observed remote OID with lease."""
    mgr = WorktreeManager()

    # 1a. Codex P2 (forward write): if a file is saved after scan/backup and before prepare_conflicts
    #     replaces it, preparation must abort, preserve the newer save, and roll back other edits.
    proj1 = tmp_path / "r35_proj1"
    _write(proj1 / "0_other.txt", "other-base\n")
    _write(proj1 / "a.txt", "line1\nline2\nline3\n")
    wt1 = await mgr.create(proj1, tmp_path / "r35_wts" / "wt1")
    _write(proj1 / "0_other.txt", "other-proj\n")
    _write(proj1 / "a.txt", "proj-line1\nline2\nline3\n")
    _write(wt1.path / "a.txt", "wt-line1\nline2\nline3\n")
    conf1 = await mgr.merge_back(wt1)
    assert conf1.status == "conflict"

    orig_copy2 = shutil.copy2
    mutated_after_bak = {"done": False}
    a_fs = _copy_trees.fs_path(wt1.path / "a.txt")

    def save_newer_after_backup(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig_copy2(src, dst, *args, **kwargs)
        if not mutated_after_bak["done"] and os.fspath(src) == a_fs:
            mutated_after_bak["done"] = True
            _write(wt1.path / "a.txt", "newer-user-save\nline2\nline3\n")
        return res

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copy2", save_newer_after_backup)
        with pytest.raises(WorktreeError, match="changed at 'a.txt' during conflict preparation"):
            await mgr.prepare_conflicts(wt1, conf1)
    assert mutated_after_bak["done"] is True
    assert (wt1.path / "a.txt").read_text(encoding="utf-8") == "newer-user-save\nline2\nline3\n"
    assert (wt1.path / "0_other.txt").read_text(encoding="utf-8") == "other-base\n"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt1.path)) is False
    await mgr.remove(wt1)

    # 1b. Codex P2 (forward deletion): if a file slated for deletion is edited after backup,
    #     prepare_conflicts must abort and preserve the newer edit instead of deleting it.
    proj1b = tmp_path / "r35_proj1b"
    _write(proj1b / "a.txt", "base\n")
    _write(proj1b / "drop.txt", "drop-base\n")
    wt1b = await mgr.create(proj1b, tmp_path / "r35_wts" / "wt1b")
    _write(proj1b / "a.txt", "proj-a\n")
    (proj1b / "drop.txt").unlink()
    _write(wt1b.path / "a.txt", "wt-a\n")
    conf1b = await mgr.merge_back(wt1b)
    assert conf1b.status == "conflict"

    mutated_drop = {"done": False}
    drop_fs = _copy_trees.fs_path(wt1b.path / "drop.txt")

    def edit_drop_after_backup(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig_copy2(src, dst, *args, **kwargs)
        if not mutated_drop["done"] and os.fspath(src) == drop_fs:
            mutated_drop["done"] = True
            _write(wt1b.path / "drop.txt", "user-saved-drop\n")
        return res

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copy2", edit_drop_after_backup)
        with pytest.raises(WorktreeError, match="changed at 'drop.txt' during conflict preparation"):
            await mgr.prepare_conflicts(wt1b, conf1b)
    assert mutated_drop["done"] is True
    assert (wt1b.path / "drop.txt").read_text(encoding="utf-8") == "user-saved-drop\n"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt1b.path)) is False
    await mgr.remove(wt1b)

    # 2 & 3. Git remote delivery fixes:
    if not REAL_GIT_TOO_OLD:
        local, bare, other = _make_repo_with_remote(tmp_path / "r35_git")
        common_r35 = Path(_git(local, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
        orig_git = mgr._git

        # 2. Branch delivered A to remote; user manually fast-forwarded local branch to B while
        #    remote stays at A; follow-up C cancelled before update-ref; retrying with new edits
        #    reconciles remote against recorded A (not local B) and succeeds.
        wt_ff = await mgr.create(local, tmp_path / "r35_wts" / "wt_ff", RemoteDefaultBranch(fetch=False))
        _write(wt_ff.path / "a.txt", "commit-a\nline2\nline3\nline4\nline5\n")
        res_a = await mgr.merge_back(wt_ff, BranchCommit(branch="feat/r35-ff", remote="origin", message="A"))
        assert res_a.status == "landed" and res_a.commit
        commit_a = res_a.commit

        # Fast-forward local refs/heads/feat/r35-ff to B while origin stays at A.
        tree_a = _git(local, "rev-parse", f"{commit_a}^{{tree}}").strip()
        commit_b = _git(local, "commit-tree", tree_a, "-p", commit_a, "-m", "manual local B").strip()
        _git(local, "update-ref", "refs/heads/feat/r35-ff", commit_b, commit_a)
        assert _git(bare, "rev-parse", "refs/heads/feat/r35-ff").strip() == commit_a

        _write(wt_ff.path / "a.txt", "commit-c-cancelled\nline2\nline3\nline4\nline5\n")
        hit_ff = {"done": False}

        async def cancel_ff_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_ff["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r35-ff" in args:
                hit_ff["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_ff_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_ff, BranchCommit(branch="feat/r35-ff", remote="origin", message="C"))
        assert hit_ff["done"] is True

        _write(wt_ff.path / "a.txt", "commit-d-after-b\nline2\nline3\nline4\nline5\n")
        ff_res = await mgr.merge_back(wt_ff, BranchCommit(branch="feat/r35-ff", remote="origin", message="D"))
        assert ff_res.status == "landed" and ff_res.commit and ff_res.commit != commit_b, ff_res.detail
        assert _git(local, "rev-parse", f"{ff_res.commit}^").strip() == commit_b
        assert _git(bare, "rev-parse", "refs/heads/feat/r35-ff").strip() == ff_res.commit
        assert await mgr.has_pending_delivery(wt_ff) is False
        await mgr.remove(wt_ff)

        # 3. Intervening remote rewind between precheck (observing A) and push must be rejected by
        #    --force-with-lease=<ref>:A, rolling back local commit and preserving pending C intent.
        wt_ls = await mgr.create(local, tmp_path / "r35_wts" / "wt_ls", RemoteDefaultBranch(fetch=False))
        base_d = _git(bare, "rev-parse", "refs/heads/main").strip()
        _write(wt_ls.path / "a.txt", "lease-a\nline2\nline3\nline4\nline5\n")
        ls_a = await mgr.merge_back(wt_ls, BranchCommit(branch="feat/r35-lease", remote="origin", message="A"))
        assert ls_a.status == "landed" and ls_a.commit
        ls_commit_a = ls_a.commit

        _write(wt_ls.path / "a.txt", "lease-c-pending\nline2\nline3\nline4\nline5\n")
        hit_ls = {"done": False}

        async def cancel_ls_update(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not hit_ls["done"] and args and args[0] == "update-ref" and "refs/heads/feat/r35-lease" in args:
                hit_ls["done"] = True
                raise asyncio.CancelledError()
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", cancel_ls_update)
            with pytest.raises(asyncio.CancelledError):
                await mgr.merge_back(wt_ls, BranchCommit(branch="feat/r35-lease", remote="origin", message="C"))
        assert hit_ls["done"] is True
        ls_pending_before = worktrees._noted_delivery(common_r35, wt_ls.path, strict=True)
        ls_triple = (
            ls_pending_before.get("pending_branch"),
            ls_pending_before.get("pending_commit"),
            ls_pending_before.get("pending_push_target"),
        )
        assert all(ls_triple), ls_triple

        # Rewind remote to ancestor D right after precheck succeeds and right before git push runs.
        _write(wt_ls.path / "a.txt", "lease-e-new\nline2\nline3\nline4\nline5\n")
        rewound_mid_push = {"done": False}

        async def rewind_before_push(cwd: Path, *args: str, **kwargs: Any) -> Any:
            if not rewound_mid_push["done"] and args and args[0] == "push":
                rewound_mid_push["done"] = True
                _git(other, "fetch", "-q", "origin")
                _git(other, "push", "-q", "--force", "origin", f"{base_d}:refs/heads/feat/r35-lease")
            return await orig_git(cwd, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(mgr, "_git", rewind_before_push)
            ls_blocked = await mgr.merge_back(
                wt_ls, BranchCommit(branch="feat/r35-lease", remote="origin", message="E")
            )
        assert rewound_mid_push["done"] is True
        assert ls_blocked.status == "failed", ls_blocked
        assert _git(bare, "rev-parse", "refs/heads/feat/r35-lease").strip() == base_d
        assert _git(local, "rev-parse", "refs/heads/feat/r35-lease").strip() == ls_commit_a
        ls_pending_after = worktrees._noted_delivery(common_r35, wt_ls.path, strict=True)
        assert (
            ls_pending_after.get("pending_branch"),
            ls_pending_after.get("pending_commit"),
            ls_pending_after.get("pending_push_target"),
        ) == ls_triple
        await mgr.remove(wt_ls)


async def test_round36_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression coverage for round-36 Greptile, Codex, and CodeRabbit findings."""
    mgr = WorktreeManager()

    # 1. Clean file-to-directory transition (`docs` -> `docs/a.txt`) alongside an unrelated conflict
    #    must prepare cleanly without double-processing `docs` in `to_delete` and `colliding_relocations`.
    proj1 = tmp_path / "r36_proj1"
    _write(proj1 / "docs", "old doc\n")
    _write(proj1 / "other.txt", "base\n")
    wt1 = await mgr.create(proj1, tmp_path / "r36_wts" / "wt1")
    (proj1 / "docs").unlink()
    _write(proj1 / "docs" / "a.txt", "proj a\n")
    _write(proj1 / "other.txt", "proj other\n")
    _write(wt1.path / "other.txt", "wt other\n")

    conf1 = await mgr.merge_back(wt1)
    assert conf1.status == "conflict"
    await mgr.prepare_conflicts(wt1, conf1)
    assert (wt1.path / "docs" / "a.txt").read_text(encoding="utf-8") == "proj a\n"
    assert not (wt1.path / "docs.nekopower-conflict").exists()
    assert "<<<<<<<" in (wt1.path / "other.txt").read_text(encoding="utf-8")
    _write(wt1.path / "other.txt", "resolved other\n")
    landed1 = await mgr.merge_back(wt1)
    assert landed1.status == "landed", landed1.detail
    assert (proj1 / "docs" / "a.txt").read_text(encoding="utf-8") == "proj a\n"
    assert (proj1 / "other.txt").read_text(encoding="utf-8") == "resolved other\n"
    await mgr.remove(wt1)

    # 2. Concurrent save while `_atomic_copy_file` stages a merged file during `prepare_conflicts`
    #    must abort right before `os.replace`, unlink the temp file, and preserve the user's save.
    proj2 = tmp_path / "r36_proj2"
    _write(proj2 / "a.txt", "base\n")
    wt2 = await mgr.create(proj2, tmp_path / "r36_wts" / "wt2")
    _write(proj2 / "a.txt", "proj-a\n")
    _write(wt2.path / "a.txt", "wt-a\n")
    conf2 = await mgr.merge_back(wt2)
    assert conf2.status == "conflict"

    orig_copyfile = shutil.copyfile
    saved_during_copy = {"done": False}
    wt2_prefix = os.path.normcase(_copy_trees.fs_path(wt2.path))

    def edit_a_during_stage(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig_copyfile(src, dst, *args, **kwargs)
        dst_norm = os.path.normcase(os.fspath(dst))
        if not saved_during_copy["done"] and dst_norm.startswith(wt2_prefix) and ".nekopower-" in os.path.basename(dst_norm):
            saved_during_copy["done"] = True
            _write(wt2.path / "a.txt", "user-saved-during-copy\n")
        return res

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", edit_a_during_stage)
        with pytest.raises(WorktreeError, match="changed at 'a.txt' during conflict preparation"):
            await mgr.prepare_conflicts(wt2, conf2)
    assert saved_during_copy["done"] is True
    assert (wt2.path / "a.txt").read_text(encoding="utf-8") == "user-saved-during-copy\n"
    assert not [p for p in wt2.path.iterdir() if p.name.startswith(".nekopower-")]
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt2.path)) is False
    await mgr.remove(wt2)

    # 3. Replacing a pre-existing empty directory (direct or nested empty subtree) in a non-git copy
    #    with a regular file must land cleanly, while refusing if a user concurrently populates it.
    proj3 = tmp_path / "r36_proj3"
    (proj3 / "empty").mkdir(parents=True)
    (proj3 / "deep" / "nested").mkdir(parents=True)
    _write(proj3 / "keep.txt", "keep\n")
    wt3 = await mgr.create(proj3, tmp_path / "r36_wts" / "wt3")
    assert (wt3.path / "empty").is_dir()
    assert (wt3.path / "deep" / "nested").is_dir()
    (wt3.path / "empty").rmdir()
    _write(wt3.path / "empty", "now a file\n")
    (wt3.path / "deep" / "nested").rmdir()
    (wt3.path / "deep").rmdir()
    _write(wt3.path / "deep", "deep file\n")
    res3 = await mgr.merge_back(wt3)
    assert res3.status == "landed", res3.detail
    assert (proj3 / "empty").is_file() and (proj3 / "empty").read_text(encoding="utf-8") == "now a file\n"
    assert (proj3 / "deep").is_file() and (proj3 / "deep").read_text(encoding="utf-8") == "deep file\n"
    await mgr.remove(wt3)

    proj3b = tmp_path / "r36_proj3b"
    (proj3b / "guarded").mkdir(parents=True)
    _write(proj3b / "keep.txt", "keep\n")
    wt3b = await mgr.create(proj3b, tmp_path / "r36_wts" / "wt3b")
    (wt3b.path / "guarded").rmdir()
    _write(wt3b.path / "guarded", "wt file\n")
    _write(proj3b / "guarded" / "user.txt", "concurrent user file\n")
    res3b = await mgr.merge_back(wt3b)
    assert res3b.status == "conflict", res3b
    assert (proj3b / "guarded" / "user.txt").read_text(encoding="utf-8") == "concurrent user file\n"
    await mgr.remove(wt3b)

    # 4. Resolving an existing non-text conflict must publish exclusively (both direct and EXDEV
    #    fallback) so a file recreated right after `_move_target_aside` is never overwritten.
    for test_exdev in (False, True):
        suffix = "exdev" if test_exdev else "direct"
        proj4 = tmp_path / f"r36_proj4_{suffix}"
        proj4.mkdir(parents=True)
        (proj4 / "img.bin").write_bytes(b"\x00\x01base")
        wt4 = await mgr.create(proj4, tmp_path / "r36_wts" / f"wt4_{suffix}")
        (proj4 / "img.bin").write_bytes(b"\x00\x01proj")
        (wt4.path / "img.bin").write_bytes(b"\x00\x01wt")
        conf4 = await mgr.merge_back(wt4)
        assert conf4.status == "conflict"
        await mgr.prepare_conflicts(wt4, conf4)

        orig_rename = os.rename
        orig_link = os.link
        img_fs = _copy_trees.fs_path(wt4.path / "img.bin")
        recreated = {"done": False}
        exdev_injected = {"done": False}

        def recreate_after_move_aside(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
            res = orig_rename(src, dst, *args, **kwargs)
            if not test_exdev and not recreated["done"] and os.fspath(src) == img_fs:
                recreated["done"] = True
                (wt4.path / "img.bin").write_bytes(b"\x00\x01concurrent-save")
            return res

        def link_with_exdev_race(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
            if test_exdev and not exdev_injected["done"] and os.fspath(dst) == img_fs:
                exdev_injected["done"] = True
                raise OSError(errno.EXDEV, "cross-device link")
            if test_exdev and exdev_injected["done"] and not recreated["done"] and os.fspath(dst) == img_fs:
                recreated["done"] = True
                (wt4.path / "img.bin").write_bytes(b"\x00\x01concurrent-save")
            return orig_link(src, dst, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(os, "rename", recreate_after_move_aside)
            mp.setattr(os, "link", link_with_exdev_race)
            with pytest.raises(WorktreeError, match="appeared concurrently; refusing to overwrite"):
                await mgr.resolve_conflict(wt4, "img.bin", choose="project")
        assert recreated["done"] is True
        assert (wt4.path / "img.bin").read_bytes() == b"\x00\x01concurrent-save"
        assert not [p for p in wt4.path.iterdir() if p.name.startswith(".nekopower-") and p.name.endswith(".tmp")]
        assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt4.path)) is True
        await mgr.remove(wt4)


async def test_round37_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression coverage for round-37 Greptile, Codex, and CodeRabbit findings."""
    mgr = WorktreeManager()

    # 1. CodeRabbit Nitpick: user creates `guarded/user.txt` AFTER compute_copy_merge plans `guarded`
    #    as `replaced_dir` and BEFORE apply_copy_changes runs -> landing fails and preserves user.txt.
    proj1 = tmp_path / "r37_proj1"
    (proj1 / "guarded").mkdir(parents=True)
    _write(proj1 / "keep.txt", "keep\n")
    wt1 = await mgr.create(proj1, tmp_path / "r37_wts" / "wt1")
    (wt1.path / "guarded").rmdir()
    _write(wt1.path / "guarded", "wt file\n")
    orig_apply = _copy_trees.apply_copy_changes
    saw_plan = {"ok": False}

    def inject_after_plan(
        project_dir: Path,
        changes: Any,
        merged_entries: Any,
        merged_contents: Any,
        **kw: Any,
    ) -> None:
        exp = kw.get("expected_current") or {}
        if exp.get("guarded") == {"kind": "replaced_dir", "children": []}:
            saw_plan["ok"] = True
            _write(proj1 / "guarded" / "user.txt", "late concurrent user file\n")
        return orig_apply(project_dir, changes, merged_entries, merged_contents, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "apply_copy_changes", inject_after_plan)
        res1 = await mgr.merge_back(wt1)
    assert saw_plan["ok"] is True
    assert res1.status == "failed", res1
    assert (proj1 / "guarded" / "user.txt").read_text(encoding="utf-8") == "late concurrent user file\n"
    await mgr.remove(wt1)

    # 2a. Greptile P2: replacing nested empty directory `deep/nested/` when a later write fails
    #     must restore BOTH `deep/` and `deep/nested/`.
    proj2 = tmp_path / "r37_proj2"
    (proj2 / "deep" / "nested").mkdir(parents=True)
    _write(proj2 / "z.txt", "orig-z\n")
    wt2 = await mgr.create(proj2, tmp_path / "r37_wts" / "wt2")
    (wt2.path / "deep" / "nested").rmdir()
    (wt2.path / "deep").rmdir()
    _write(wt2.path / "deep", "deep file\n")
    _write(wt2.path / "z.txt", "new-z\n")

    def fail_on_z(
        project_dir: Path,
        changes: Any,
        merged_entries: Any,
        merged_contents: Any,
        **kw: Any,
    ) -> None:
        first = [c for c in changes if c[0] != "z.txt"]
        orig_apply(project_dir, first, merged_entries, merged_contents, **kw)
        raise OSError("simulated late z failure")

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "apply_copy_changes", fail_on_z)
        res2 = await mgr.merge_back(wt2)
    assert res2.status == "failed" and not res2.left_changed
    assert (proj2 / "deep" / "nested").is_dir()
    assert (proj2 / "z.txt").read_text(encoding="utf-8") == "orig-z\n"
    await mgr.remove(wt2)

    # 2b. Greptile P2: failure partway through `_rmdir_empty_tree` (after `deep/nested/` is removed,
    #     before `deep/` is removed) must still record ownership and restore `deep/nested/`.
    proj2b = tmp_path / "r37_proj2b"
    (proj2b / "deep" / "nested").mkdir(parents=True)
    _write(proj2b / "keep.txt", "keep\n")
    wt2b = await mgr.create(proj2b, tmp_path / "r37_wts" / "wt2b")
    (wt2b.path / "deep" / "nested").rmdir()
    (wt2b.path / "deep").rmdir()
    _write(wt2b.path / "deep", "deep file\n")

    orig_rmdir = os.rmdir
    deep_fs = _copy_trees.fs_path(proj2b / "deep")
    blocked_parent = {"done": False}

    def fail_parent_rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        if not blocked_parent["done"] and os.fspath(path) == deep_fs:
            blocked_parent["done"] = True
            raise PermissionError("simulated parent rmdir EACCES")
        return orig_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", fail_parent_rmdir)
        res2b = await mgr.merge_back(wt2b)
    assert blocked_parent["done"] is True
    assert res2b.status == "failed" and not res2b.left_changed
    assert (proj2b / "deep" / "nested").is_dir()
    await mgr.remove(wt2b)

    # 3. Codex P2: replacing an empty directory in project_dir during merge_back must publish
    #    exclusively so a file concurrently created right after rmdir is never overwritten.
    proj3 = tmp_path / "r37_proj3"
    (proj3 / "slot").mkdir(parents=True)
    _write(proj3 / "keep.txt", "keep\n")
    wt3 = await mgr.create(proj3, tmp_path / "r37_wts" / "wt3")
    (wt3.path / "slot").rmdir()
    _write(wt3.path / "slot", "agent-slot-content\n")

    slot_fs = _copy_trees.fs_path(proj3 / "slot")
    recreated_slot = {"done": False}

    def recreate_after_rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        orig_rmdir(path, *args, **kwargs)
        if not recreated_slot["done"] and os.fspath(path) == slot_fs:
            recreated_slot["done"] = True
            _write(proj3 / "slot", "user-concurrent-slot\n")

    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", recreate_after_rmdir)
        res3 = await mgr.merge_back(wt3)
    assert recreated_slot["done"] is True
    assert res3.status == "failed", res3
    assert (proj3 / "slot").read_text(encoding="utf-8") == "user-concurrent-slot\n"
    await mgr.remove(wt3)

    # 4. CodeRabbit Minor #2: conflict preparation handles nested empty directory `deep/nested/`
    #    replaced by file `deep` in project alongside an unrelated text conflict, and rollback restores both.
    proj4 = tmp_path / "r37_proj4"
    (proj4 / "deep" / "nested").mkdir(parents=True)
    _write(proj4 / "other.txt", "base\n")
    wt4 = await mgr.create(proj4, tmp_path / "r37_wts" / "wt4")
    assert (wt4.path / "deep" / "nested").is_dir()
    (proj4 / "deep" / "nested").rmdir()
    (proj4 / "deep").rmdir()
    _write(proj4 / "deep", "project deep file\n")
    _write(proj4 / "other.txt", "proj other\n")
    _write(wt4.path / "other.txt", "wt other\n")
    conf4 = await mgr.merge_back(wt4)
    assert conf4.status == "conflict"
    await mgr.prepare_conflicts(wt4, conf4)
    assert (wt4.path / "deep").is_file() and (wt4.path / "deep").read_text(encoding="utf-8") == "project deep file\n"
    assert "<<<<<<<" in (wt4.path / "other.txt").read_text(encoding="utf-8")
    await mgr.remove(wt4)

    # 5. CodeRabbit Minor #3: crash recovery with `staged_backup` + `created_target` recovers a
    #    partial exclusive write (matching dev/ino + blob prefix) back to original target, while
    #    staying fail-closed if a user replaced the target with different contents.
    proj5 = tmp_path / "r37_proj5"
    proj5.mkdir(parents=True)
    (proj5 / "img.bin").write_bytes(b"\x00\x01base")
    wt5 = await mgr.create(proj5, tmp_path / "r37_wts" / "wt5")
    (proj5 / "img.bin").write_bytes(b"\x00\x01project-full-payload")
    (wt5.path / "img.bin").write_bytes(b"\x00\x01worktree-orig")
    conf5 = await mgr.merge_back(wt5)
    assert conf5.status == "conflict"
    await mgr.prepare_conflicts(wt5, conf5)

    meta5 = _copy_trees.copy_meta_dir(wt5.path)
    unresolved5 = json.loads((meta5 / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))
    merge_id5 = unresolved5["entries"]["img.bin"]["merge_id"]
    versions5 = json.loads((meta5 / "conflicts" / merge_id5 / "versions.json").read_text(encoding="utf-8"))
    proj_sha5 = versions5["img.bin"]["project"]["sha256"]

    # Simulate crash mid-write in `_write_file_exclusive_raw` (partial prefix, matching dev/ino).
    tx5 = meta5 / "pending" / "resolve-bak-partialcrash"
    tx5.mkdir(parents=True, exist_ok=True)
    os.rename(_copy_trees.fs_path(wt5.path / "img.bin"), _copy_trees.fs_path(tx5 / "target"))
    partial_path = wt5.path / "img.bin"
    partial_path.write_bytes(b"\x00\x01project-")
    if sys.platform != "win32":
        os.chmod(partial_path, 0o600)
    pst = os.lstat(_copy_trees.fs_path(partial_path))
    created_target_rec: dict[str, Any] = {
        "rel": "img.bin",
        "kind": "file",
        "sha256": proj_sha5,
        "dev": pst.st_dev,
        "ino": pst.st_ino,
        "streaming": True,
    }
    if sys.platform != "win32":
        created_target_rec["mode"] = 0o644
    _write(
        tx5 / "rollback_incomplete.json",
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id5,
                "choose": "project",
                "copy_path": str(wt5.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx5 / "target"), "in_copy": False},
                "created_target": created_target_rec,
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [],
                "created_dirs": [],
            }
        ),
    )
    _copy_trees.recover_copy_conflict_resolutions(wt5.path)
    assert (wt5.path / "img.bin").read_bytes() == b"\x00\x01worktree-orig"
    assert not _copy_trees._has_incomplete_rollback(meta5)

    # Now simulate a user saving DIFFERENT bytes at img.bin while both target_backup and created_target exist:
    # recovery MUST stay fail-closed and preserve BOTH user file and original backup.
    tx5b = meta5 / "pending" / "resolve-bak-usersave"
    tx5b.mkdir(parents=True, exist_ok=True)
    os.rename(_copy_trees.fs_path(wt5.path / "img.bin"), _copy_trees.fs_path(tx5b / "target"))
    partial_path.write_bytes(b"\x00\x01user-different-save")
    ust = os.lstat(_copy_trees.fs_path(partial_path))
    _write(
        tx5b / "rollback_incomplete.json",
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id5,
                "choose": "project",
                "copy_path": str(wt5.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx5b / "target"), "in_copy": False},
                "created_target": {
                    "rel": "img.bin",
                    "kind": "file",
                    "sha256": proj_sha5,
                    "dev": ust.st_dev,
                    "ino": ust.st_ino,
                },
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [],
                "created_dirs": [],
            }
        ),
    )
    _copy_trees.recover_copy_conflict_resolutions(wt5.path)
    assert (wt5.path / "img.bin").read_bytes() == b"\x00\x01user-different-save"
    assert (tx5b / "target").read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta5) is True
    await mgr.remove(wt5)


async def test_round38_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression coverage for round-38 Greptile and CodeRabbit findings."""
    mgr = WorktreeManager()

    # 1. `_publish_temp_exclusively` O_EXCL fallback mid-write failure removes untouched partial file
    #    cleanly, and preserves a concurrently modified partial file while retaining rollback state.
    proj1 = tmp_path / "r38_proj1"
    _write(proj1 / "keep.txt", "keep\n")
    wt1 = await mgr.create(proj1, tmp_path / "r38_wts" / "wt1")
    _write(wt1.path / "new.txt", "first-part\nsecond-part\n")

    orig_link = os.link
    orig_write = os.write
    new_fs = _copy_trees.fs_path(proj1 / "new.txt")
    failed_write = {"done": False}

    def eperm_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst) == new_fs:
            raise OSError(errno.EPERM, "hard links unsupported")
        orig_link(src, dst, *args, **kwargs)

    def fail_mid_write(fd: int, data: Any) -> int:
        if not failed_write["done"] and bytes(data).startswith(b"first-part"):
            failed_write["done"] = True
            orig_write(fd, b"first-")
            raise OSError(errno.ENOSPC, "simulated disk full")
        return orig_write(fd, data)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", eperm_link)
        mp.setattr(os, "write", fail_mid_write)
        res1 = await mgr.merge_back(wt1)
    assert failed_write["done"] is True
    assert res1.status == "failed" and not res1.left_changed
    assert not (proj1 / "new.txt").exists(), "untouched partial file must be cleaned up on write failure"
    assert not _copy_trees._has_unfinalized_landing_intent(_copy_trees.copy_meta_dir(wt1.path), wt1.path)
    await mgr.remove(wt1)

    # 1b. If a concurrent user edits the partial file before cleanup, preserve it and keep landing intent.
    proj1b = tmp_path / "r38_proj1b"
    _write(proj1b / "keep.txt", "keep\n")
    wt1b = await mgr.create(proj1b, tmp_path / "r38_wts" / "wt1b")
    _write(wt1b.path / "new.txt", "first-part\nsecond-part\n")
    new1b_fs = _copy_trees.fs_path(proj1b / "new.txt")
    hit1b = {"done": False}

    def eperm_link1b(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.fspath(dst) == new1b_fs:
            raise OSError(errno.EPERM, "hard links unsupported")
        orig_link(src, dst, *args, **kwargs)

    def user_mutated_mid_write(fd: int, data: Any) -> int:
        if not hit1b["done"] and bytes(data).startswith(b"first-part"):
            hit1b["done"] = True
            orig_write(fd, b"user-concurrent-edit")
            raise OSError(errno.ENOSPC, "simulated disk full")
        return orig_write(fd, data)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", eperm_link1b)
        mp.setattr(os, "write", user_mutated_mid_write)
        res1b = await mgr.merge_back(wt1b)
    assert hit1b["done"] is True
    assert res1b.status == "failed" and "new.txt" in res1b.left_changed
    assert (proj1b / "new.txt").read_bytes() == b"user-concurrent-edit"
    assert _copy_trees._has_unfinalized_landing_intent(_copy_trees.copy_meta_dir(wt1b.path), wt1b.path)
    await mgr.remove(wt1b)

    # 2. Failed `os.unlink(tmp_fs)` after `os.link` succeeds during `prepare_conflicts` must NOT report
    #    success, must roll back the published target, and must retain the rollback marker if tmp remains.
    proj2 = tmp_path / "r38_proj2"
    _write(proj2 / "clash.txt", "base\n")
    wt2 = await mgr.create(proj2, tmp_path / "r38_wts" / "wt2")
    _write(proj2 / "clash.txt", "proj-clash\n")
    _write(proj2 / "added.txt", "proj-added\n")
    _write(wt2.path / "clash.txt", "wt-clash\n")
    conf2 = await mgr.merge_back(wt2)
    assert conf2.status == "conflict"

    orig_unlink = os.unlink
    wt2_prefix = os.path.normcase(_copy_trees.fs_path(wt2.path))
    blocked_tmp = {"path": ""}

    def block_tmp_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.path.normcase(os.fspath(path))
        if norm.startswith(wt2_prefix) and ".nekopower-" in os.path.basename(norm) and norm.endswith(".tmp"):
            blocked_tmp["path"] = os.fspath(path)
            raise OSError(errno.EIO, "simulated temp unlink failure")
        return orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", block_tmp_unlink)
        with pytest.raises(OSError, match="simulated temp unlink failure"):
            await mgr.prepare_conflicts(wt2, conf2)
    assert blocked_tmp["path"]
    assert not (wt2.path / "added.txt").exists(), "published target must be rolled back when temp cleanup fails"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt2.path)) is True
    orig_unlink(blocked_tmp["path"])
    await mgr.remove(wt2)

    # 3. `_collect_empty_subdirs` propagates `os.walk` / `scandir` errors via `onerror`.
    err_dir = tmp_path / "r38_err_dir"
    (err_dir / "sub").mkdir(parents=True)
    orig_scandir = os.scandir

    def fail_scandir(path: Any = ".") -> Any:
        if os.path.normcase(os.fspath(path)).endswith(os.sep + "sub"):
            raise OSError(errno.EIO, "simulated scandir failure")
        return orig_scandir(path)

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", fail_scandir)
        with pytest.raises(OSError, match="simulated scandir failure"):
            _copy_trees._collect_empty_subdirs(err_dir)

    # 4. Partial `_rmdir_empty_tree` failure during `prepare_conflicts` (nested removed, root fails EACCES)
    #    must restore `deep/nested/` cleanly and clear the rollback marker so retries work.
    proj4 = tmp_path / "r38_proj4"
    (proj4 / "deep" / "nested").mkdir(parents=True)
    _write(proj4 / "clash.txt", "base\n")
    wt4 = await mgr.create(proj4, tmp_path / "r38_wts" / "wt4")
    (proj4 / "deep" / "nested").rmdir()
    (proj4 / "deep").rmdir()
    _write(proj4 / "deep", "proj deep file\n")
    _write(proj4 / "clash.txt", "proj clash\n")
    _write(wt4.path / "clash.txt", "wt clash\n")
    conf4 = await mgr.merge_back(wt4)
    assert conf4.status == "conflict"

    orig_rmdir = os.rmdir
    deep4_fs = _copy_trees.fs_path(wt4.path / "deep")
    hit_deep4 = {"done": False}

    def fail_deep4_rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        if not hit_deep4["done"] and os.fspath(path) == deep4_fs:
            hit_deep4["done"] = True
            raise PermissionError("simulated deep rmdir EACCES")
        return orig_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", fail_deep4_rmdir)
        with pytest.raises(PermissionError, match="simulated deep rmdir EACCES"):
            await mgr.prepare_conflicts(wt4, conf4)
    assert hit_deep4["done"] is True
    assert (wt4.path / "deep" / "nested").is_dir()
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt4.path)) is False
    # Retry succeeds once transient EACCES clears.
    await mgr.prepare_conflicts(wt4, conf4)
    assert (wt4.path / "deep").is_file() and (wt4.path / "deep").read_text(encoding="utf-8") == "proj deep file\n"
    await mgr.remove(wt4)

    # 5. Atomic (non-streaming) publish truncated in-place by user to a blob prefix must NOT be deleted
    #    by crash recovery; and temporary `os.unlink(marker)` failure after restoring backup must finish on retry.
    proj5 = tmp_path / "r38_proj5"
    proj5.mkdir(parents=True)
    (proj5 / "img.bin").write_bytes(b"\x00\x01base")
    wt5 = await mgr.create(proj5, tmp_path / "r38_wts" / "wt5")
    (proj5 / "img.bin").write_bytes(b"\x00\x01project-full-payload")
    (wt5.path / "img.bin").write_bytes(b"\x00\x01worktree-orig")
    conf5 = await mgr.merge_back(wt5)
    assert conf5.status == "conflict"
    await mgr.prepare_conflicts(wt5, conf5)

    meta5 = _copy_trees.copy_meta_dir(wt5.path)
    unresolved5 = json.loads((meta5 / "conflicts" / "unresolved.json").read_text(encoding="utf-8"))
    merge_id5 = unresolved5["entries"]["img.bin"]["merge_id"]
    versions5 = json.loads((meta5 / "conflicts" / merge_id5 / "versions.json").read_text(encoding="utf-8"))
    proj_sha5 = versions5["img.bin"]["project"]["sha256"]

    # 5a. Atomic publish (streaming absent/False) truncated in-place to a prefix must stay fail-closed.
    tx5a = meta5 / "pending" / "resolve-bak-atomictrunc"
    tx5a.mkdir(parents=True, exist_ok=True)
    os.rename(_copy_trees.fs_path(wt5.path / "img.bin"), _copy_trees.fs_path(tx5a / "target"))
    img5 = wt5.path / "img.bin"
    img5.write_bytes(b"\x00\x01project-")
    st5a = os.lstat(_copy_trees.fs_path(img5))
    _write(
        tx5a / "rollback_incomplete.json",
        json.dumps(
            {
                "status": "in_progress",
                "path": "img.bin",
                "merge_id": merge_id5,
                "choose": "project",
                "copy_path": str(wt5.path),
                "target_backup": {"rel": "img.bin", "backup": str(tx5a / "target"), "in_copy": False},
                "created_target": {
                    "rel": "img.bin",
                    "kind": "file",
                    "sha256": proj_sha5,
                    "dev": st5a.st_dev,
                    "ino": st5a.st_ino,
                },
                "sidecar_backups": [],
                "temp_files": [],
                "created_children": [],
                "created_dirs": [],
            }
        ),
    )
    _copy_trees.recover_copy_conflict_resolutions(wt5.path)
    assert img5.read_bytes() == b"\x00\x01project-", "in-place truncated atomic target must be preserved"
    assert (tx5a / "target").read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta5) is True

    # 5b. With full matching atomic target + temporary marker unlink failure, retry must finish cleanly.
    img5.write_bytes(b"\x00\x01project-full-payload")
    st5b = os.lstat(_copy_trees.fs_path(img5))
    marker5_rec = json.loads((tx5a / "rollback_incomplete.json").read_text(encoding="utf-8"))
    marker5_rec["created_target"]["dev"] = st5b.st_dev
    marker5_rec["created_target"]["ino"] = st5b.st_ino
    if sys.platform != "win32":
        marker5_rec["created_target"]["mode"] = stat.S_IMODE(st5b.st_mode)
    _write(tx5a / "rollback_incomplete.json", json.dumps(marker5_rec))

    marker5_fs = _copy_trees.fs_path(tx5a / "rollback_incomplete.json")
    blocked_marker = {"done": False}

    def fail_marker_unlink_once(path: Any, *args: Any, **kwargs: Any) -> None:
        if not blocked_marker["done"] and os.fspath(path) == marker5_fs:
            blocked_marker["done"] = True
            raise OSError(errno.EIO, "transient marker unlink error")
        return orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_marker_unlink_once)
        _copy_trees.recover_copy_conflict_resolutions(wt5.path)
    assert blocked_marker["done"] is True
    assert img5.read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta5) is True
    # Retry once transient unlink error clears: must succeed instead of stalling on stale created_target!
    _copy_trees.recover_copy_conflict_resolutions(wt5.path)
    assert img5.read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta5) is False
    await mgr.remove(wt5)

    # 6. `_restore` continues restoring unrelated sibling empty subdir `deep/z` when `deep/a` is a dir link.
    proj6 = tmp_path / "r38_proj6"
    ext6 = tmp_path / "r38_ext6"
    (proj6 / "deep").mkdir(parents=True)
    ext6.mkdir(parents=True)
    _copy_trees.make_dir_link(ext6, proj6 / "deep" / "a")
    saved6 = [worktrees._Saved("deep", None, was_directory=True, empty_subdirs=("a", "z"))]
    left6 = worktrees._restore(proj6, saved6, preserve_nonempty_dirs=True)
    assert "deep" in left6
    assert (proj6 / "deep" / "z").is_dir()
    assert _copy_trees.is_dir_link(proj6 / "deep" / "a")


async def test_round39_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression coverage for round-39 Greptile and CodeRabbit findings."""
    mgr = WorktreeManager()
    orig_unlink = os.unlink

    # 1. `prepare_copy_conflicts_sync` cleans temporary files BEFORE pruning created directories and
    #    restoring saved parent files so a transient temp-unlink failure restores original file `docs`.
    proj1 = tmp_path / "r39_proj1"
    _write(proj1 / "docs", "orig-docs-file\n")
    _write(proj1 / "clash.txt", "base\n")
    wt1 = await mgr.create(proj1, tmp_path / "r39_wts" / "wt1")
    (proj1 / "docs").unlink()
    _write(proj1 / "docs" / "a.txt", "proj-docs-child\n")
    _write(proj1 / "clash.txt", "proj-clash\n")
    _write(wt1.path / "clash.txt", "wt-clash\n")
    conf1 = await mgr.merge_back(wt1)
    assert conf1.status == "conflict"

    docs1_prefix = os.path.normcase(_copy_trees.fs_path(wt1.path / "docs"))
    tmp_unlink_attempts = {"count": 0}

    def fail_tmp_unlink_twice(path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.path.normcase(os.fspath(path))
        if norm.startswith(docs1_prefix) and ".nekopower-" in os.path.basename(norm) and norm.endswith(".tmp"):
            tmp_unlink_attempts["count"] += 1
            if tmp_unlink_attempts["count"] <= 2:
                raise OSError(errno.EIO, "transient temp unlink failure")
        return orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_tmp_unlink_twice)
        with pytest.raises(OSError, match="transient temp unlink failure"):
            await mgr.prepare_conflicts(wt1, conf1)
    assert tmp_unlink_attempts["count"] >= 3
    assert (wt1.path / "docs").is_file() and (wt1.path / "docs").read_text(encoding="utf-8") == "orig-docs-file\n"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt1.path)) is False
    # Retry succeeds once transient error is gone.
    await mgr.prepare_conflicts(wt1, conf1)
    assert (wt1.path / "docs" / "a.txt").read_text(encoding="utf-8") == "proj-docs-child\n"
    await mgr.remove(wt1)

    # 2. `_land_copy` rollback cleans `lingering_temps` BEFORE `_restore` so original file `docs`
    #    can be restored cleanly when a temp file inside `docs/` fails to unlink twice then succeeds.
    proj2 = tmp_path / "r39_proj2"
    _write(proj2 / "docs", "orig-proj-docs\n")
    wt2 = await mgr.create(proj2, tmp_path / "r39_wts" / "wt2")
    (wt2.path / "docs").unlink()
    _write(wt2.path / "docs" / "a.txt", "wt-docs-child\n")

    docs2_prefix = os.path.normcase(_copy_trees.fs_path(proj2 / "docs"))
    land_unlink_attempts = {"count": 0}

    def fail_land_tmp_twice(path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.path.normcase(os.fspath(path))
        if norm.startswith(docs2_prefix) and ".nekopower-" in os.path.basename(norm) and norm.endswith(".tmp"):
            land_unlink_attempts["count"] += 1
            if land_unlink_attempts["count"] <= 2:
                raise OSError(errno.EIO, "transient landing temp unlink failure")
        return orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", fail_land_tmp_twice)
        res2 = await mgr.merge_back(wt2)
    assert land_unlink_attempts["count"] >= 3
    assert res2.status == "failed" and not res2.left_changed
    assert (proj2 / "docs").is_file() and (proj2 / "docs").read_text(encoding="utf-8") == "orig-proj-docs\n"
    assert not _copy_trees._has_unfinalized_landing_intent(_copy_trees.copy_meta_dir(wt2.path), wt2.path)
    await mgr.remove(wt2)

    # 3. Partial `_rmdir_empty_tree` failure during `prepare_conflicts` when a user concurrently saves
    #    a file in `deep/z/user.txt` after `deep/a/` was removed must preserve `deep/z/user.txt`,
    #    restore `deep/a/`, and clear the incomplete-rollback marker.
    proj3 = tmp_path / "r39_proj3"
    (proj3 / "deep" / "a").mkdir(parents=True)
    (proj3 / "deep" / "z").mkdir(parents=True)
    _write(proj3 / "clash.txt", "base\n")
    wt3 = await mgr.create(proj3, tmp_path / "r39_wts" / "wt3")
    (proj3 / "deep" / "a").rmdir()
    (proj3 / "deep" / "z").rmdir()
    (proj3 / "deep").rmdir()
    _write(proj3 / "deep", "proj-deep-file\n")
    _write(proj3 / "clash.txt", "proj-clash\n")
    _write(wt3.path / "clash.txt", "wt-clash\n")
    conf3 = await mgr.merge_back(wt3)
    assert conf3.status == "conflict"

    orig_rmdir = os.rmdir
    child_a_fs = os.path.normcase(_copy_trees.fs_path(wt3.path / "deep" / "a"))
    child_z_fs = os.path.normcase(_copy_trees.fs_path(wt3.path / "deep" / "z"))
    seen_children: list[str] = []
    user_saved_sub: dict[str, str] = {}

    def rmdir_with_concurrent_user_file(path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.path.normcase(os.fspath(path))
        if norm in (child_a_fs, child_z_fs):
            seen_children.append(norm)
            if len(seen_children) == 2 and not user_saved_sub:
                sub_name = "a" if norm == child_a_fs else "z"
                user_saved_sub["name"] = sub_name
                _write(wt3.path / "deep" / sub_name / "user.txt", "concurrent-user-save\n")
        return orig_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", rmdir_with_concurrent_user_file)
        with pytest.raises(OSError):
            await mgr.prepare_conflicts(wt3, conf3)
    assert user_saved_sub.get("name") in ("a", "z")
    other_sub = "z" if user_saved_sub["name"] == "a" else "a"
    assert (wt3.path / "deep" / user_saved_sub["name"] / "user.txt").read_text(encoding="utf-8") == "concurrent-user-save\n"
    assert (wt3.path / "deep" / other_sub).is_dir(), "already-removed sibling empty subdir must be restored"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt3.path)) is False
    await mgr.remove(wt3)

    # 4. Live rollback in `resolve_copy_conflict_sync` persists cleared `created_target` BEFORE
    #    restoring `staged_backup`, so (4a) a transient `os.unlink(marker)` failure finishes cleanly
    #    on retry, and (4b) if persisting cleared state fails, the backup is preserved for retry.
    proj4 = tmp_path / "r39_proj4"
    proj4.mkdir(parents=True)
    (proj4 / "img.bin").write_bytes(b"\x00\x01base")
    (proj4 / "other.bin").write_bytes(b"\x00\x02base")
    wt4 = await mgr.create(proj4, tmp_path / "r39_wts" / "wt4")
    (proj4 / "img.bin").write_bytes(b"\x00\x01project-new")
    (proj4 / "other.bin").write_bytes(b"\x00\x02project-new")
    (wt4.path / "img.bin").write_bytes(b"\x00\x01worktree-orig")
    (wt4.path / "other.bin").write_bytes(b"\x00\x02worktree-orig")
    conf4 = await mgr.merge_back(wt4)
    assert conf4.status == "conflict"
    await mgr.prepare_conflicts(wt4, conf4)

    meta4 = _copy_trees.copy_meta_dir(wt4.path)
    orig_atomic_write_json = _copy_trees._atomic_write_json

    # 4a. Fail commit (`unresolved.json`) AND fail marker unlink once; retry must clear cleanly.
    failed_4a = {"commit": False, "marker": False}

    def fail_commit_4a(path: Path, payload: Any) -> None:
        if path.name == "unresolved.json" and not failed_4a["commit"]:
            failed_4a["commit"] = True
            raise OSError(errno.EIO, "simulated unresolved write failure")
        return orig_atomic_write_json(path, payload)

    def fail_marker_unlink_4a(path: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.basename(os.fspath(path)) == "rollback_incomplete.json" and not failed_4a["marker"]:
            failed_4a["marker"] = True
            raise OSError(errno.EIO, "transient marker unlink failure")
        return orig_unlink(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", fail_commit_4a)
        mp.setattr(os, "unlink", fail_marker_unlink_4a)
        with pytest.raises(WorktreeError, match="simulated unresolved write failure"):
            await mgr.resolve_conflict(wt4, "img.bin", choose="project")
    assert failed_4a == {"commit": True, "marker": True}
    assert (wt4.path / "img.bin").read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta4) is True
    # Recovery retry sees persisted `created_target: None` and cleans the marker cleanly.
    _copy_trees.recover_copy_conflict_resolutions(wt4.path)
    assert (wt4.path / "img.bin").read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta4) is False

    # 4b. Fail commit (`unresolved.json`) AND fail persisting cleared `created_target` during live rollback:
    #     backup must remain staged until retry restores it safely.
    failed_4b = {"commit": False, "persist_clear": False}

    def fail_commit_and_clear_4b(path: Path, payload: Any) -> None:
        if path.name == "unresolved.json" and not failed_4b["commit"]:
            failed_4b["commit"] = True
            raise OSError(errno.EIO, "simulated unresolved write failure 4b")
        if (
            failed_4b["commit"]
            and path.name == "rollback_incomplete.json"
            and isinstance(payload, dict)
            and payload.get("created_target") is None
            and not failed_4b["persist_clear"]
        ):
            failed_4b["persist_clear"] = True
            raise OSError(errno.EIO, "simulated journal clear persistence failure")
        return orig_atomic_write_json(path, payload)

    with monkeypatch.context() as mp:
        mp.setattr(_copy_trees, "_atomic_write_json", fail_commit_and_clear_4b)
        with pytest.raises(WorktreeError, match="simulated unresolved write failure 4b"):
            await mgr.resolve_conflict(wt4, "img.bin", choose="project")
    assert failed_4b == {"commit": True, "persist_clear": True}
    assert not (wt4.path / "img.bin").exists(), "original backup must not be renamed onto target before clear persists"
    assert _copy_trees._has_incomplete_rollback(meta4) is True
    # Recovery retry finishes restoring original backup and removes marker cleanly.
    _copy_trees.recover_copy_conflict_resolutions(wt4.path)
    assert (wt4.path / "img.bin").read_bytes() == b"\x00\x01worktree-orig"
    assert _copy_trees._has_incomplete_rollback(meta4) is False
    await mgr.remove(wt4)


async def test_round40_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression coverage for round-40 CodeRabbit findings."""
    mgr = WorktreeManager()

    # 1. If `deep/` is moved aside and replaced with another directory after `deep/a/` was removed
    #    during `prepare_conflicts`, rollback detects the directory identity mismatch, does NOT
    #    recreate `a/` inside the replacement directory, and retains the incomplete-rollback marker.
    proj1 = tmp_path / "r40_proj1"
    (proj1 / "deep" / "a").mkdir(parents=True)
    (proj1 / "deep" / "z").mkdir(parents=True)
    _write(proj1 / "clash.txt", "base\n")
    wt1 = await mgr.create(proj1, tmp_path / "r40_wts" / "wt1")
    (proj1 / "deep" / "a").rmdir()
    (proj1 / "deep" / "z").rmdir()
    (proj1 / "deep").rmdir()
    _write(proj1 / "deep", "proj-deep-file\n")
    _write(proj1 / "clash.txt", "proj-clash\n")
    _write(wt1.path / "clash.txt", "wt-clash\n")
    conf1 = await mgr.merge_back(wt1)
    assert conf1.status == "conflict"

    orig_rmdir = os.rmdir
    child_a_fs = os.path.normcase(_copy_trees.fs_path(wt1.path / "deep" / "a"))
    child_z_fs = os.path.normcase(_copy_trees.fs_path(wt1.path / "deep" / "z"))
    seen1: list[str] = []
    swapped1 = {"done": False, "first_removed": ""}

    def swap_deep_on_second_rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        norm = os.path.normcase(os.fspath(path))
        if norm in (child_a_fs, child_z_fs):
            seen1.append(norm)
            if len(seen1) == 1:
                swapped1["first_removed"] = "a" if norm == child_a_fs else "z"
                return orig_rmdir(path, *args, **kwargs)
            if len(seen1) == 2 and not swapped1["done"]:
                swapped1["done"] = True
                os.rename(_copy_trees.fs_path(wt1.path / "deep"), _copy_trees.fs_path(tmp_path / "r40_moved_deep"))
                (wt1.path / "deep").mkdir()
                _write(wt1.path / "deep" / "brand_new.txt", "replacement-dir-file\n")
                raise OSError(errno.ENOENT, "simulated concurrent directory swap")
        return orig_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rmdir", swap_deep_on_second_rmdir)
        with pytest.raises(OSError, match="simulated concurrent directory swap"):
            await mgr.prepare_conflicts(wt1, conf1)
    assert swapped1["done"] is True
    assert not (wt1.path / "deep" / swapped1["first_removed"]).exists(), "must not recreate removed subdir inside replacement dir"
    assert (wt1.path / "deep" / "brand_new.txt").read_text(encoding="utf-8") == "replacement-dir-file\n"
    assert _copy_trees._has_incomplete_rollback(_copy_trees.copy_meta_dir(wt1.path)) is True
    await mgr.remove(wt1)

    # 2. `recover_copy_conflict_resolutions` retries `unremoved_children`:
    #    (2a) clears verified untouched child once transient EIO clears;
    #    (2b) stays fail-closed when the child was edited by the user.
    proj2 = tmp_path / "r40_proj2"
    _write(proj2 / "d" / "a.txt", "base-a\n")
    _write(proj2 / "d" / "b.txt", "base-b\n")
    wt2 = await mgr.create(proj2, tmp_path / "r40_wts" / "wt2")
    _write(proj2 / "d" / "a.txt", "proj-a\n")
    shutil.rmtree(wt2.path / "d")
    _write(wt2.path / "d", "copy-file-d\n")
    wt2 = await mgr.prepare_conflicts(wt2, await mgr.merge_back(wt2))
    (wt2.path / "d" / "a.txt").unlink()
    (wt2.path / "d" / "b.txt").unlink()

    orig_copyfile = shutil.copyfile
    orig_remove = os.remove
    copy_calls2 = {"n": 0}

    def fail_second_child_copy2(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        copy_calls2["n"] += 1
        if copy_calls2["n"] == 2:
            raise OSError(errno.EIO, "simulated second child write failure")
        return orig_copyfile(src, dst, *args, **kwargs)

    def fail_undo_a_remove2(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path).endswith("a.txt"):
            raise OSError(errno.EIO, "transient undo remove EIO")
        return orig_remove(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", fail_second_child_copy2)
        mp.setattr(os, "remove", fail_undo_a_remove2)
        with pytest.raises(WorktreeError, match="simulated second child write failure"):
            await mgr.resolve_conflict(wt2, "d", choose="project")
    meta2 = _copy_trees.copy_meta_dir(wt2.path)
    assert _copy_trees._has_incomplete_rollback(meta2) is True
    assert (wt2.path / "d" / "a.txt").exists()
    # 2a. Transient EIO cleared and `d/a.txt` still matches journaled identity -> recovery cleans it!
    _copy_trees.recover_copy_conflict_resolutions(wt2.path)
    assert not (wt2.path / "d" / "a.txt").exists()
    assert _copy_trees._has_incomplete_rollback(meta2) is False

    # 2b. Same failure, but user edits `d/a.txt` before recovery -> recovery stays fail-closed!
    copy_calls2["n"] = 0
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "copyfile", fail_second_child_copy2)
        mp.setattr(os, "remove", fail_undo_a_remove2)
        with pytest.raises(WorktreeError, match="simulated second child write failure"):
            await mgr.resolve_conflict(wt2, "d", choose="project")
    _write(wt2.path / "d" / "a.txt", "user-edited-a\n")
    _copy_trees.recover_copy_conflict_resolutions(wt2.path)
    assert (wt2.path / "d" / "a.txt").read_text(encoding="utf-8") == "user-edited-a\n"
    assert _copy_trees._has_incomplete_rollback(meta2) is True
    await mgr.remove(wt2)

    # 3. `_restore` with `verify_remove` preserves an initially-absent file if the user modified it
    #    between initial candidate selection and `_restore`'s `os.remove`, reporting it in `left`.
    proj3 = tmp_path / "r40_proj3"
    _write(proj3 / "keep.txt", "keep\n")
    wt3 = await mgr.create(proj3, tmp_path / "r40_wts" / "wt3")
    _write(wt3.path / "added.txt", "wt-added\n")
    _write(wt3.path / "fail.txt", "wt-fail\n")

    orig_link3 = os.link
    orig_open3 = os.open
    orig_restore = worktrees._restore
    fail_fs = os.path.normcase(_copy_trees.fs_path(proj3 / "fail.txt"))
    added_fs = os.path.normcase(_copy_trees.fs_path(proj3 / "added.txt"))
    triggered3 = {"fail": False, "user_edit": False}

    def fail_second_file_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.normcase(os.fspath(dst)) == fail_fs:
            raise OSError(errno.EPERM, "hard links unsupported")
        return orig_link3(src, dst, *args, **kwargs)

    def fail_second_file_open(path: Any, *args: Any, **kwargs: Any) -> int:
        if os.path.normcase(os.fspath(path)) == fail_fs and not triggered3["fail"]:
            triggered3["fail"] = True
            raise OSError(errno.EIO, "simulated second file open failure")
        return orig_open3(path, *args, **kwargs)

    def edit_added_right_before_restore(root: Path, saved: Any, *args: Any, **kwargs: Any) -> list[str]:
        if not triggered3["user_edit"] and os.path.exists(added_fs):
            triggered3["user_edit"] = True
            _write(proj3 / "added.txt", "user-saved-right-before-restore\n")
        return orig_restore(root, saved, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "link", fail_second_file_link)
        mp.setattr(os, "open", fail_second_file_open)
        mp.setattr(worktrees, "_restore", edit_added_right_before_restore)
        res3 = await mgr.merge_back(wt3)
    assert triggered3 == {"fail": True, "user_edit": True}
    assert res3.status == "failed" and "added.txt" in res3.left_changed
    assert (proj3 / "added.txt").read_text(encoding="utf-8") == "user-saved-right-before-restore\n"
    await mgr.remove(wt3)
