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
"""File selection of scripts/ci/select_shard_files.py and its workflow wiring.

A shard collects only the files this selector picks, so a marker form it
stops recognising is a shard that silently runs fewer tests. The audit job on
main catches that after merge; these tests pin the forms used today before it.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci" / "select_shard_files.py"
SHARDS_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "unit-test-shards.yml"
UNIT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "unit-tests.yml"
RANDOM_ORDER_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "random-order-tests.yml"


def _load_selector():
    spec = importlib.util.spec_from_file_location("select_shard_files_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


sel = _load_selector()

SELECTED_FOR_RUNTIME = {
    "tests/unit/test_module_mark.py": "import pytest\n\npytestmark = pytest.mark.runtime\n",
    "tests/unit/test_mark_list.py": "import pytest\n\npytestmark = [pytest.mark.asyncio, pytest.mark.runtime]\n",
    "tests/unit/sub/test_function_mark.py": "import pytest\n\n@pytest.mark.runtime\ndef test_a():\n    pass\n",
    "tests/unit/test_class_mark.py": "import pytest\n\n@pytest.mark.runtime\nclass TestA:\n    def test_a(self):\n        pass\n",
    "tests/unit/test_param_mark.py": (
        "import pytest\n\n@pytest.mark.parametrize('x', [1, pytest.param(2, marks=pytest.mark.runtime)])\n"
        "def test_a(x):\n    pass\n"
    ),
    "tests/unit/test_bare_mark.py": "from pytest import mark\n\n@mark.runtime\ndef test_a():\n    pass\n",
    "tests/unit/test_alias_mark.py": "import pytest\n\nRUNTIME = pytest.mark.runtime\n\n@RUNTIME\ndef test_a():\n    pass\n",
    "tests/unit/test_spaced_mark.py": "import pytest\n\npytestmark = pytest.mark . runtime\n",
    "tests/unit/sub/legacy_test.py": "import pytest\n\npytestmark = pytest.mark.runtime\n",
}
NOT_SELECTED_FOR_RUNTIME = {
    # A longer marker name sharing the prefix.
    "tests/unit/test_other_mark.py": "import pytest\n\npytestmark = pytest.mark.runtime_slow\n",
    # A plain word, not a marker.
    "tests/unit/test_word.py": "def test_a():\n    runtime = 1\n    assert runtime\n",
    # Not a test module by name: passing it explicitly would make pytest collect it anyway.
    "tests/unit/runtime_helpers.py": "import pytest\n\nRUNTIME = pytest.mark.runtime\n",
    "tests/unit/conftest.py": "import pytest\n\nRUNTIME = pytest.mark.runtime\n",
    # Outside tests/unit.
    "tests/integration/test_outside.py": "import pytest\n\npytestmark = pytest.mark.runtime\n",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    for rel, text in {**SELECTED_FOR_RUNTIME, **NOT_SELECTED_FOR_RUNTIME}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    _git(tmp_path, "add", "-A")
    # Untracked: a CI checkout would not have it.
    (tmp_path / "tests/unit/test_untracked.py").write_bytes(b"import pytest\n\npytestmark = pytest.mark.runtime\n")
    return tmp_path


def test_selects_every_direct_marker_form(fake_repo: Path):
    assert set(sel.select_files("runtime", fake_repo)) == set(SELECTED_FOR_RUNTIME)


def test_selection_is_per_marker(fake_repo: Path):
    assert sel.select_files("unit_fast", fake_repo) == []


def test_select_refuses_to_write_an_empty_argument_file(tmp_path: Path, monkeypatch, capsys):
    # pytest given an empty @file would collect the whole rootdir instead.
    monkeypatch.setattr(sel, "select_files", lambda marker: [])
    out = tmp_path / "shard.args"
    assert sel.main(["select", "--marker", "runtime", "--out", str(out)]) == 1
    assert not out.exists()
    assert "Marker 'runtime' collected no tests" in capsys.readouterr().out


def test_select_writes_one_path_per_line_without_crlf(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sel, "select_files", lambda marker: ["tests/unit/test_a.py", "tests/unit/test_b.py"])
    out = tmp_path / "nested" / "shard.args"
    assert sel.main(["select", "--marker", "runtime", "--out", str(out)]) == 0
    assert out.read_bytes() == b"tests/unit/test_a.py\ntests/unit/test_b.py\n"


def test_this_repository_selects_files_for_every_shard_marker():
    for marker in sel.SHARD_MARKERS:
        files = sel.select_files(marker)
        assert files, marker
        assert all(f.startswith("tests/unit/") for f in files)
    assert "tests/unit/test_select_shard_files.py" in sel.select_files("unit_fast")


def test_shard_markers_match_the_workflows():
    workflow = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["python-shard"]["strategy"]["matrix"]["include"]
    assert {entry["marker"] for entry in matrix} == set(sel.SHARD_MARKERS)
    # The full unit job deselects exactly the shard markers; anything else
    # would leave tests that no job runs, or run some twice.
    full_job = UNIT_WORKFLOW.read_text(encoding="utf-8")
    expr = re.search(r'-m "(not unit_fast[^"]*)"', full_job).group(1)
    assert set(re.findall(r"not (\w+)", expr)) == set(sel.SHARD_MARKERS)


def test_xdist_shards_do_not_restart_crashed_workers():
    # Windows has only pytest-timeout's thread method, which ends the worker;
    # a replacement worker would run the hung test's file again. The crash
    # guard (tests/xdist_crash_guard.py) only acts when restarts are off.
    workflow = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["python-shard"]["strategy"]["matrix"]["include"]
    parallel = [entry for entry in matrix if not re.search(r"(^| )-n 0( |$)", entry["pytest_args"])]
    assert {entry["marker"] for entry in parallel} == {"unit_fast", "runtime"}
    for entry in parallel:
        assert "--max-worker-restart 0" in entry["pytest_args"], entry["name"]


def _listed(tmp_path: Path, count: int) -> Path:
    for i in range(count):
        path = tmp_path / "tests" / "unit" / f"test_{i:03}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_deal_gives_every_file_to_exactly_one_part(tmp_path: Path):
    root = _listed(tmp_path, 50)
    parts = [sel.deal_files(7, 3, part, root) for part in (1, 2, 3)]
    assert sorted(sum(parts, [])) == [f"tests/unit/test_{i:03}.py" for i in range(50)]
    assert [len(part) for part in parts] == [17, 17, 16]
    # Each machine works its part out by itself, so the same seed has to give the same split.
    assert [sel.deal_files(7, 3, part, root) for part in (1, 2, 3)] == parts
    # Another night puts other files together.
    assert sel.deal_files(8, 3, 1, root) != parts[0]


@pytest.mark.parametrize("part", ["0", "4"])
def test_deal_refuses_a_part_that_does_not_exist(tmp_path: Path, capsys, part):
    out = tmp_path / "part.args"
    assert sel.main(["deal", "--seed", "7", "--parts", "3", "--part", part, "--out", str(out)]) == 2
    assert not out.exists()
    assert "--part must be between 1 and --parts (3)" in capsys.readouterr().out


def test_deal_leaves_out_a_deleted_file_without_dealing_the_rest_anew(tmp_path: Path, monkeypatch, capsys):
    root = _listed(tmp_path, 9)
    monkeypatch.setattr(sel, "REPO_ROOT", root)
    before = sel.deal_files(7, 3, 1, root)
    (root / before[0]).unlink()
    out = tmp_path / "part.args"
    assert sel.main(["deal", "--seed", "7", "--parts", "3", "--part", "1", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == before[1:]
    assert "left out 1 files" in capsys.readouterr().out


def test_random_order_run_covers_the_suite_over_its_parts():
    text = RANDOM_ORDER_WORKFLOW.read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["random-order-pytest"]
    parts = job["strategy"]["matrix"]["part"]
    assert job["strategy"]["fail-fast"] is False
    parallel_expr = '-m "not integration_serial and not frontend_contract"'
    steps = {step["if"]: step for step in job["steps"] if "uv run pytest" in step.get("run", "")}
    assert set(steps) == {"matrix.part != 'serial'", "matrix.part == 'serial'"}
    parallel, serial = steps["matrix.part != 'serial'"], steps["matrix.part == 'serial'"]
    assert '-m "integration_serial or frontend_contract"' in serial["run"]
    # As many parts are dealt as there are machines to run them.
    dealt = int(re.search(r"--parts (\d+)", parallel["run"]).group(1))
    assert parts == [*(str(i + 1) for i in range(dealt)), "serial"]
    pytest_line = next(line for line in parallel["run"].splitlines() if "uv run pytest" in line)
    args_file = re.search(r'--out "([^"]+)"', parallel["run"]).group(1)
    assert f'"@{args_file}"' in pytest_line and "tests/unit " not in pytest_line
    options = "-n 2 --dist loadfile --no-loadscope-reorder"
    for option in (options, "--max-worker-restart 0", parallel_expr):
        assert option in pytest_line, option
    # Every header note that spells out the parallel options (the summary and
    # the repro command) must match the step.
    notes = [line for line in text.splitlines() if line.startswith("#") and "--dist loadfile" in line]
    assert len(notes) >= 2 and any(parallel_expr in line for line in notes)
    assert all(options in line for line in notes)
    assert f"--parts {dealt} " in next(line for line in text.splitlines() if line.startswith("#") and " deal " in line and "--seed" in line)


def test_random_order_steps_stop_by_themselves_before_they_are_cut_off():
    # A step that hits its own limit is killed without naming a single failed
    # test. pytest's limit comes 10 minutes sooner: up to 300 s (pytest.ini) for
    # the test it is at, the rest for start-up and the report, which took under
    # a minute in the first run.
    job = yaml.safe_load(RANDOM_ORDER_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["random-order-pytest"]
    for step in (s for s in job["steps"] if "uv run pytest" in s.get("run", "")):
        own = int(re.search(r"--session-timeout=(\d+)", step["run"]).group(1))
        assert own + 600 <= step["timeout-minutes"] * 60 < job["timeout-minutes"] * 60, step["name"]


def test_shard_job_runs_only_the_selection_with_the_marker_filter():
    workflow = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["python-shard"]["steps"]
    select = next(s for s in steps if "select_shard_files.py select" in s.get("run", ""))
    args_file = re.search(r'--out "([^"]+)"', select["run"]).group(1)
    run = next(s for s in steps if s.get("name", "").startswith("Run ${{ matrix.name }}"))
    pytest_line = next(line for line in run["run"].splitlines() if "uv run pytest" in line)
    assert f'"@{args_file}"' in pytest_line
    # Selected files still hold unmarked tests: -m must stay.
    assert '-m "${{ matrix.marker }}"' in pytest_line
    assert "tests/unit " not in pytest_line
    # An empty shard still fails loudly.
    assert "$code -eq 5" in run["run"] and "collected no tests" in run["run"]
    assert steps.index(select) < steps.index(run)


def test_audit_job_runs_after_merge_with_the_shard_dependencies():
    workflow = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))
    assert "push" in workflow[True] and "workflow_dispatch" in workflow[True]
    audit = workflow["jobs"]["shard-selection-audit"]
    assert audit["if"] == "github.event_name != 'pull_request'"
    runs = "\n".join(s.get("run", "") for s in audit["steps"])
    assert "select_shard_files.py audit" in runs
    shard_runs = "\n".join(s.get("run", "") for s in workflow["jobs"]["python-shard"]["steps"])
    for pin in re.findall(r"[\w-]+==[\d.]+", shard_runs):
        assert pin in runs, pin


FULL = {
    "tests/unit/test_a.py::test_marked": ["runtime"],
    "tests/unit/test_a.py::test_plain": [],
    "tests/unit/test_b.py::test_both": ["runtime", "unit_fast"],
    "tests/unit/test_c.py::test_fast": ["unit_fast"],
}


def _fake_audit(monkeypatch, *, full=FULL, full_exit=0, picked=None, picked_exit=None, files=None):
    """Run ``audit`` with collections and file selection replaced; return (exit, calls)."""
    picked = picked or {}
    picked_exit = picked_exit or {}
    files = files if files is not None else {"runtime": ["tests/unit/test_a.py", "tests/unit/test_b.py"]}
    calls = []

    def fake_collect(pytest_args, workdir, name):
        if name == "full":
            calls.append(("full", list(pytest_args), None))
            return full_exit, dict(full)
        args_file = Path(pytest_args[0][1:])
        calls.append((name, list(pytest_args), args_file.read_bytes().decode("utf-8").split()))
        return picked_exit.get(name, 0), {nodeid: [name] for nodeid in picked.get(name, [])}

    monkeypatch.setattr(sel, "_collect", fake_collect)
    monkeypatch.setattr(sel, "select_files", lambda marker: files.get(marker, []))
    return sel.main(["audit", "--markers", "runtime"]), calls


RUNTIME_IDS = ["tests/unit/test_a.py::test_marked", "tests/unit/test_b.py::test_both"]


def test_audit_passes_when_the_selection_collects_exactly_the_marked_tests(monkeypatch, capsys):
    code, calls = _fake_audit(monkeypatch, picked={"runtime": RUNTIME_IDS})
    assert code == 0
    assert calls[0] == ("full", ["tests/unit"], None)
    # The selection is collected through its argument file, still filtered by -m.
    name, pytest_args, listed = calls[1]
    assert name == "runtime" and pytest_args[0].startswith("@") and pytest_args[1:] == ["-m", "runtime"]
    assert listed == ["tests/unit/test_a.py", "tests/unit/test_b.py"]
    assert "runtime: ok" in capsys.readouterr().out


def test_audit_fails_on_a_marked_test_the_selection_misses(monkeypatch, capsys):
    code, _ = _fake_audit(monkeypatch, picked={"runtime": RUNTIME_IDS[:1]})
    out = capsys.readouterr().out
    assert code == 1
    assert "runtime: MISMATCH" in out and "missing=1" in out
    assert f"missing (marked, but its file is not selected): {RUNTIME_IDS[1]}" in out


def test_audit_fails_on_tests_only_the_selection_collects(monkeypatch, capsys):
    # e.g. an explicit path bypassing a conftest's collect_ignore.
    code, _ = _fake_audit(monkeypatch, picked={"runtime": [*RUNTIME_IDS, "tests/unit/test_x.py::test_extra"]})
    out = capsys.readouterr().out
    assert code == 1
    assert "extra=1" in out and "extra: tests/unit/test_x.py::test_extra" in out


def test_audit_fails_when_a_collection_fails(monkeypatch, capsys):
    code, calls = _fake_audit(monkeypatch, full_exit=2)
    assert code == 1
    assert [c[0] for c in calls] == ["full"]
    assert "cannot audit" in capsys.readouterr().out
    code, _ = _fake_audit(monkeypatch, picked={"runtime": RUNTIME_IDS}, picked_exit={"runtime": 2})
    assert code == 1
    assert "runtime: MISMATCH" in capsys.readouterr().out


def test_audit_fails_when_nothing_is_selected_for_a_marker_that_has_tests(monkeypatch, capsys):
    code, calls = _fake_audit(monkeypatch, files={})
    assert code == 1
    assert [c[0] for c in calls] == ["full"]
    assert "runtime: no file selected; full collection has 2 tests" in capsys.readouterr().out


def test_historical_audit_and_page_jobs_run_after_merge_only():
    jobs = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    # These jobs used to start on every push to every PR; a review round then
    # re-ran them again and again. They run after merge (and on demand) only.
    post_merge_only = (
        "historical-review-audit",
        "cat-basic-interactions-browser",
        "social-hub-presence-browser",
        "remote-voice-chromium",
        "voice-enrollment-browser",
        "voice-readiness-electron",
    )
    for name in post_merge_only:
        assert jobs[name]["if"] == "github.event_name != 'pull_request'", name
    # The cheap node suites keep running on pull requests.
    assert "if" not in jobs["frontend-node"]
    assert "if" not in jobs["python-shard"]


def test_real_model_enrollment_acceptance_runs_after_merge_only():
    steps = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["python-shard"]["steps"]
    real = [
        s for s in steps
        if "prepare_voice_turn_assets.py" in s.get("run", "")
        or "test_voice_enrollment_duration_real.py" in s.get("run", "")
    ]
    assert len(real) == 2
    for step in real:
        assert step["if"] == "matrix.marker == 'integration_serial' && github.event_name != 'pull_request'", step["name"]


def test_node_regressions_moved_from_the_react_job_still_run_on_pull_requests():
    # unit-tests.yml's react-neko-chat job runs after merge only, so the plain
    # node suites it used to carry must live in a job that runs on PRs.
    jobs = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    runs = "\n".join(s.get("run", "") for s in jobs["frontend-node"]["steps"])
    for test_file in (
        "tests/frontend/click-guide.test.cjs",
        "tests/frontend/tutorial-seven-day-state.test.cjs",
        "tests/frontend/vrm_emotion_manager.test.cjs",
        "tests/frontend/vrm_emotion_source.test.cjs",
        "tests/frontend/pr23_live2d_emotion_manager.test.cjs",
    ):
        assert test_file in runs, test_file
    unit_runs = _unit_workflow_runs()
    assert "click-guide.test.cjs" not in unit_runs


def test_frontend_node_job_installs_the_jsdom_the_moved_suites_load():
    # click-guide / VRM / Live2D emotion suites resolve jsdom from
    # frontend/react-neko-chat/package.json, so the job that runs them on PRs
    # must install the workspace containing that package before the first one.
    steps = yaml.safe_load(SHARDS_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["frontend-node"]["steps"]
    install = [
        i for i, s in enumerate(steps)
        if s.get("run", "").strip() == "npm ci" and not s.get("working-directory")
    ]
    assert len(install) == 1
    first_moved = next(i for i, s in enumerate(steps) if "click-guide.test.cjs" in s.get("run", ""))
    assert install[0] < first_moved


def test_frontend_jobs_install_once_at_the_root_and_cache_the_workspace_lock():
    app_shell_page_jobs = (
        "cat-basic-interactions-browser",
        "agent-task-hud-motion-browser",
        "minimized-message-bubble-browser",
        "remote-voice-chromium",
        "voice-readiness-electron",
    )
    jobs_by_file = {
        "frontend-app-shell.yml": ("app-shell-checks",),
        "unit-tests.yml": ("plugin-manager-vitest", "plugin-manager-e2e", "react-neko-chat-checks"),
        "unit-test-shards.yml": ("frontend-node", *app_shell_page_jobs),
        "build-desktop.yml": ("build-python",),
        "build-desktop-linux.yml": ("build-python",),
    }
    for file, names in jobs_by_file.items():
        jobs = yaml.safe_load((SHARDS_WORKFLOW.parent / file).read_text(encoding="utf-8"))["jobs"]
        for name in names:
            steps = jobs[name]["steps"]
            setup = [s["with"] for s in steps if s.get("uses", "").startswith("actions/setup-node@")]
            assert len(setup) == 1, (file, name)
            assert setup[0]["cache"] == "npm"
            assert setup[0]["cache-dependency-path"] == "package-lock.json", (file, name)
            if name == "build-python":
                # Linux owns installation inside build_frontend.sh.
                continue
            installs = [
                i for i, step in enumerate(steps)
                for _ in re.finditer(r"(?m)^\s*npm ci\b", step.get("run", ""))
            ]
            assert len(installs) == 1, (file, name)
            assert not steps[installs[0]].get("working-directory")
            assert all(not step.get("working-directory") for step in steps if "npm " in step.get("run", ""))
            if name in app_shell_page_jobs:
                runs = [step.get("run", "") for step in steps]
                build = next(
                    i for i, run in enumerate(runs) if "npm run build --workspace=frontend/app-shell" in run.splitlines()
                )
                first_page = next(i for i, run in enumerate(runs) if "tests/frontend/" in run)
                assert installs[0] < build < first_page, (file, name)


def _parse_node_major(version: object) -> int:
    """Return the integer major version from a setup-node ``node-version`` value."""
    match = re.match(r"^(\d+)(?:\.|$)", str(version).strip())
    assert match is not None, f"expected numeric Node major version, got {version!r}"
    return int(match.group(1))


def _command_runs_node_test(command: str, package_dir: Path, seen: set[tuple[Path, str]]) -> bool:
    """Follow npm scripts across workspace boundaries, including a root aggregate."""
    if re.search(r"\bnode\s+--test\b", command):
        return True
    for kind, args in re.findall(r"\bnpm\s+(run|test)\b([^;&|\n]*)", command):
        # Docs jobs use working-directory. The app uses --workspace either
        # before or after the script name. Ignore arguments sent to the script.
        options = args.partition(" -- ")[0]
        workspace = re.search(r"(?:^|\s)(?:--workspace|-w)(?:=|\s+)([\w./-]+)", options)
        target = package_dir
        if workspace:
            target = REPO_ROOT / workspace[1]
            options = options.replace(workspace[0], " ", 1)
        name = "test" if kind == "test" else options.strip().partition(" ")[0]
        key = (target, name)
        manifest = target / "package.json"
        if not name or key in seen or not manifest.is_file():
            continue
        seen.add(key)
        scripts = json.loads(manifest.read_text(encoding="utf-8")).get("scripts") or {}
        if _command_runs_node_test(scripts.get(name) or "", target, seen):
            return True
    return False


def _step_runs_node_test(step: dict) -> bool:
    directory = REPO_ROOT / (step.get("working-directory") or ".")
    return _command_runs_node_test(step.get("run") or "", directory, set())


@pytest.mark.parametrize(
    ("command", "uses_runner"),
    [
        ("npm test", True),  # The root script delegates to the React workspace's test:music.
        ("npm run test --workspace=frontend/react-neko-chat", True),
        ("npm run --workspace=frontend/plugin-manager test:hosted-script", True),
        ("npm run test --workspace=frontend/app-shell", False),
        ("npm run test:boot:e2e --workspace=frontend/plugin-manager", False),
    ],
)
def test_workflow_runner_guard_resolves_the_target_workspace(command, uses_runner):
    assert _step_runs_node_test({"run": command}) is uses_runner


def test_node_test_runner_ci_jobs_use_node_24_or_newer():
    """Guard every CI job invoking ``node --test`` against the Node 22 framing crash.

    Node 22's ``FileTest.#processRawBuffer`` does not re-check the V8 frame
    header after consuming a message and reads the size with signed ``<< 24``.
    Coalesced UTF-8 stdout bytes with bit 7 set at offset 2 (common in Chinese
    logs) yield a negative length and crash ``deserializer.readHeader()`` with
    ``ERR_TEST_FAILURE`` (fixed in Node 24 by nodejs/node#64706 and #66273;
    unfixed in v22.x; issue #4865).
    """
    discovered: set[tuple[str, str]] = set()
    workflow_dir = REPO_ROOT / ".github" / "workflows"
    workflow_paths = sorted(p for p in workflow_dir.iterdir() if p.suffix in {".yml", ".yaml"})
    assert len(workflow_paths) >= 5, "workflow discovery unexpectedly found too few workflows"
    for workflow_path in workflow_paths:
        jobs = (yaml.safe_load(workflow_path.read_text(encoding="utf-8")) or {}).get("jobs") or {}
        for job_id, job in jobs.items():
            steps = job.get("steps") or []
            test_step_indices = [i for i, s in enumerate(steps) if _step_runs_node_test(s)]
            if not test_step_indices:
                continue
            discovered.add((workflow_path.name, job_id))
            setup_indices = [
                i for i, s in enumerate(steps) if str(s.get("uses") or "").startswith("actions/setup-node@")
            ]
            assert len(setup_indices) == 1, f"{workflow_path.name}:{job_id} must configure setup-node exactly once"
            assert setup_indices[0] < test_step_indices[0], (
                f"{workflow_path.name}:{job_id} must set up Node before running node --test"
            )
            node_version = (steps[setup_indices[0]].get("with") or {}).get("node-version")
            major = _parse_node_major(node_version)
            assert major >= 24, (
                f"{workflow_path.name}:{job_id} runs `node --test` on Node {node_version!r}; "
                "require Node 24+ to avoid Node 22's #processRawBuffer framing crash (#4865)"
            )

    assert discovered >= {
        ("frontend-app-shell.yml", "app-shell-checks"),
        ("unit-test-shards.yml", "frontend-node"),
        ("unit-tests.yml", "react-neko-chat-checks"),
        ("unit-tests.yml", "plugin-manager-vitest"),
        ("docs-check.yml", "build"),
        ("docs.yml", "build"),
        ("dataforseo.yml", "test"),
    }, f"unexpected node --test job discovery set: {discovered!r}"


def _unit_workflow_runs() -> str:
    jobs = yaml.safe_load(UNIT_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return "\n".join(s.get("run", "") for job in jobs.values() for s in job.get("steps", []))


pytestmark = pytest.mark.unit_fast
