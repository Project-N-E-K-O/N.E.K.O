"""Unit tests for ``scripts/check_design_language_guard.py`` and its workflow.

Every case runs the script's ``main()`` end to end against a throwaway git
repository: a ``base`` branch holding a small copy of the spec, and a commit
on top that changes (or does not change) it. The label set comes from the
``PR_LABELS`` env var, as in CI.
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "check_design_language_guard.py"
WORKFLOW_PATH = PROJECT_ROOT / ".github" / "workflows" / "design-language-guard.yml"


def _load_script_module():
    spec = importlib.util.spec_from_file_location("check_design_language_guard", SCRIPT_PATH)
    assert spec and spec.loader, f"failed to load spec for {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MOD = _load_script_module()
SPEC = MOD.GUARDED_PATH
LABEL = MOD.APPROVAL_LABEL

SPEC_TEXT = """\
# Title

Preamble line.

## Part one

### 1.1 Alpha

alpha line

```
# not a heading, inside a code fence
fenced line
```

### 1.2 Beta

beta line

## Decisions

- decision one
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
        encoding="utf-8",
    ).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # Inside a git hook these point at the outer repository; drop every
    # repository-local variable git knows of so the throwaway repository
    # below stays isolated.
    local_vars = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    ).stdout.split()
    for var in {*local_vars, "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("PR_LABELS", raising=False)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "test")
    _git(tmp_path, "config", "core.autocrlf", "false")
    _write(tmp_path, SPEC, SPEC_TEXT)
    _write(tmp_path, "static/css/neko-ui.css", ":root { --nk-x: 1; }\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "branch", "base")
    monkeypatch.setattr(MOD, "REPO_ROOT", tmp_path)
    return tmp_path


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")


def _run(monkeypatch, labels: str = "") -> int:
    monkeypatch.setenv("PR_LABELS", labels)
    return MOD.main(["--base", "base"])


def _edit_spec(repo: Path, old: str, new: str) -> None:
    text = (repo / SPEC).read_text(encoding="utf-8")
    assert old in text
    _write(repo, SPEC, text.replace(old, new, 1))


# ---------------------------------------------------------------------------
# Pass / fail decisions
# ---------------------------------------------------------------------------


def test_pr_that_does_not_touch_the_spec_passes(repo, monkeypatch, capsys):
    _write(repo, "static/css/neko-ui.css", ":root { --nk-x: 2; }\n")
    _write(repo, "docs/design/ui-overhaul/README.md", "# readme\n")
    _commit(repo)
    assert _run(monkeypatch) == 0
    assert "does not touch" in capsys.readouterr().out


def test_content_edit_without_label_fails(repo, monkeypatch, capsys):
    _edit_spec(repo, "beta line", "beta line, edited")
    _commit(repo)
    assert _run(monkeypatch, "documentation,ui") == 1
    err = capsys.readouterr().err
    assert "DESIGN_LANGUAGE_APPROVAL" in err
    assert SPEC in err
    assert LABEL in err
    assert "不许自己建或者打这个标签" in err


def test_content_edit_with_label_passes(repo, monkeypatch, capsys):
    _edit_spec(repo, "beta line", "beta line, edited")
    _commit(repo)
    assert _run(monkeypatch, f"ui, {LABEL} ,documentation") == 0
    out = capsys.readouterr().out
    assert "label is on" in out
    assert "Part one > 1.2 Beta" in out


def test_label_match_ignores_case(repo, monkeypatch):
    _edit_spec(repo, "beta line", "beta line, edited")
    _commit(repo)
    assert _run(monkeypatch, LABEL.upper()) == 0


def test_a_similar_label_does_not_count(repo, monkeypatch):
    _edit_spec(repo, "beta line", "beta line, edited")
    _commit(repo)
    assert _run(monkeypatch, f"{LABEL}-pending,design-language") == 1


def test_deleting_the_spec_counts_as_a_change(repo, monkeypatch, capsys):
    _git(repo, "rm", "-q", SPEC)
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "删除了这个文件" in err
    assert _run(monkeypatch, LABEL) == 0


def test_renaming_the_spec_counts_as_a_change(repo, monkeypatch, capsys):
    _git(repo, "mv", SPEC, "docs/design/ui-overhaul/00-design-language-v2.md")
    _commit(repo)
    assert _run(monkeypatch) == 1
    assert SPEC in capsys.readouterr().err


def test_moving_another_file_onto_the_spec_path_counts_as_a_change(repo, monkeypatch, capsys):
    # Base without the spec but with another file, which the PR moves onto it.
    _git(repo, "rm", "-q", SPEC)
    _write(repo, "docs/design/other.md", "# other\n")
    _commit(repo)
    _git(repo, "branch", "-f", "base")
    (repo / SPEC).parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", "docs/design/other.md", SPEC)
    _commit(repo)
    assert _run(monkeypatch) == 1
    assert "新建了这个文件" in capsys.readouterr().err


def test_head_option_checks_a_given_revision(repo, monkeypatch):
    _edit_spec(repo, "beta line", "beta line, edited")
    _commit(repo)
    changed = _git(repo, "rev-parse", "HEAD")
    # The next commit undoes the spec edit, so HEAD as a whole leaves the
    # spec as it was on base while the earlier revision does not.
    _write(repo, SPEC, SPEC_TEXT)
    _write(repo, "static/css/neko-ui.css", ":root { --nk-x: 3; }\n")
    _commit(repo)
    monkeypatch.setenv("PR_LABELS", "")
    assert MOD.main(["--base", "base", "--head", "HEAD"]) == 0
    assert MOD.main(["--base", "base", "--head", changed]) == 1


def test_unknown_base_ref_is_a_git_failure(repo, monkeypatch):
    monkeypatch.setenv("PR_LABELS", "")
    with pytest.raises(SystemExit) as exc:
        MOD.main(["--base", "no-such-ref"])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# Section list in the log
# ---------------------------------------------------------------------------


def test_log_names_each_touched_section(repo, monkeypatch, capsys):
    _edit_spec(repo, "alpha line", "alpha line, edited")
    _edit_spec(repo, "- decision one", "- decision one\n- decision two")
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "  - Part one > 1.1 Alpha\n" in err
    assert "  - Decisions\n" in err
    assert "1.2 Beta" not in err


def test_hash_line_inside_a_code_fence_is_not_a_heading(repo, monkeypatch, capsys):
    _edit_spec(repo, "fenced line", "fenced line, edited")
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "  - Part one > 1.1 Alpha\n" in err
    assert "not a heading" not in err


def test_preamble_and_new_section_are_reported(repo, monkeypatch, capsys):
    _edit_spec(repo, "Preamble line.", "Preamble line, edited.")
    _edit_spec(repo, "## Decisions", "### 1.3 Gamma\n\ngamma line\n\n## Decisions")
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "开头" in err
    assert "  - Part one > 1.3 Gamma\n" in err


def test_renamed_heading_shows_old_and_new_title(repo, monkeypatch, capsys):
    _edit_spec(repo, "### 1.2 Beta", "### 1.2 Beta renamed")
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "  - Part one > 1.2 Beta renamed\n" in err
    assert "  - Part one > 1.2 Beta（改动前的写法）\n" in err


def test_pure_deletion_reports_the_section_it_came_from(repo, monkeypatch, capsys):
    _edit_spec(repo, "alpha line\n", "")
    _commit(repo)
    assert _run(monkeypatch) == 1
    err = capsys.readouterr().err
    assert "删了 1 行" in err
    assert "1.1 Alpha（改动前的写法）" in err


# ---------------------------------------------------------------------------
# Workflow contract
# ---------------------------------------------------------------------------


def _workflow() -> dict:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_workflow_reruns_on_pushes_and_label_changes_only():
    wf = _workflow()
    # PyYAML reads the bare `on:` key as the boolean True.
    trigger = wf.get("on", wf.get(True))
    pr = trigger["pull_request"]
    assert pr["branches"] == ["main"]
    assert set(pr["types"]) == {"opened", "reopened", "synchronize", "labeled", "unlabeled"}
    assert set(trigger) == {"pull_request"}


def test_workflow_is_read_only_and_reads_labels_live():
    wf = _workflow()
    assert wf["permissions"] == {"contents": "read", "pull-requests": "read"}
    job = wf["jobs"]["design-language-guard"]
    assert "permissions" not in job
    assert "approval" in job["name"].lower()
    step = next(s for s in job["steps"] if "run" in s)
    run = step["run"]
    assert 'gh api "repos/${REPO}/pulls/${PR_NUMBER}"' in run
    assert "github.event.pull_request.labels" not in run
    assert 'git show "origin/${BASE_REF}:scripts/check_design_language_guard.py"' in run
    assert 'python -I "$guard_script" --base "origin/${BASE_REF}"' in run


def test_workflow_falls_back_to_the_pr_script_only_when_the_base_lacks_it():
    # A failed read of an existing base copy (e.g. a blob fetch error in the
    # blob:none checkout) must fail the step, not silently run the PR's copy.
    run = next(s for s in _workflow()["jobs"]["design-language-guard"]["steps"] if "run" in s)["run"]
    assert "set -euo pipefail" in run
    assert (
        'base_entry="$(git ls-tree --name-only "origin/${BASE_REF}" '
        '-- scripts/check_design_language_guard.py)"'
    ) in run
    assert 'if [ -n "$base_entry" ]; then' in run
    assert "if git show" not in run
    assert "2>/dev/null" not in run
