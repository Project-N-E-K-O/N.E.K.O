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
"""Structure of .github/workflows/analyze.yml: one job, every static check kept.

The static checks used to be five parallel jobs. They are one job now, so a
check dropped while merging them would leave the gate green and quietly weaker.
These tests pin the list of commands, the PR-only diff steps and the
`!cancelled()` guard that keeps one red check from hiding the rest.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "analyze.yml"

# Every command the five former jobs ran, in the form it takes in the workflow.
EXPECTED_COMMANDS = (
    "ruff check .",
    "python scripts/check_prompt_hygiene.py",
    "python scripts/check_llm_budget.py",
    'python scripts/check_i18n_sync.py --base "origin/${BASE_REF}"',
    'python scripts/check_docstring_no_cjk.py --base "origin/${BASE_REF}"',
    'python scripts/check_prompt_zh_tw.py --base "origin/${BASE_REF}"',
    "python scripts/check_api_trailing_slash.py",
    "python scripts/check_frontend_api_trailing_slash.py",
    "python scripts/check_module_layering.py",
    "python scripts/check_docs_no_relative_paths.py",
    "python scripts/check_no_nonascii_asset_names.py",
    'python scripts/check_no_nonascii_asset_names.py --base "origin/${BASE_REF}"',
    "python scripts/check_core_contracts.py",
    "python scripts/check_async_blocking.py",
    'python scripts/check_py311_async_pitfalls.py --base "origin/${BASE_REF}"',
    "python scripts/check_no_loguru.py",
    "python scripts/check_no_tkinter.py",
    "python scripts/check_no_temperature.py",
    "python scripts/check_startup_import_lazy.py",
    "python scripts/check_requirements_lock_sync.py",
)
# These compare against the merge-base, so they only make sense on a PR.
PR_ONLY_COMMANDS = tuple(command for command in EXPECTED_COMMANDS if "--base" in command)
SETUP_STEP_IDS = {"setup-python", "setup-uv", "setup-ruff"}


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_bytes().decode("utf-8"))


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["analyze"]["steps"]


def _step_running(steps: list[dict], command: str) -> dict:
    matches = [step for step in steps if step.get("run", "").strip() == command]
    assert len(matches) == 1, f"{command!r} must appear in exactly one step, found {len(matches)}"
    return matches[0]


def test_static_checks_are_a_single_job_named_analyze(workflow):
    assert list(workflow["jobs"]) == ["analyze"]
    job = workflow["jobs"]["analyze"]
    assert job["name"] == "Analyze"
    assert job["runs-on"] == "ubuntu-latest"


def test_every_former_check_is_still_run_exactly_once(steps):
    for command in EXPECTED_COMMANDS:
        _step_running(steps, command)
    check_runs = [
        step["run"].strip()
        for step in steps
        if step.get("run", "").strip().startswith(("python scripts/check_", "ruff check"))
    ]
    assert sorted(check_runs) == sorted(EXPECTED_COMMANDS), "an unexpected check was added or one was duplicated"


def test_diff_based_checks_run_on_pull_requests_only_and_read_base_from_env(steps):
    for command in PR_ONLY_COMMANDS:
        step = _step_running(steps, command)
        assert "github.event_name == 'pull_request'" in step["if"], command
        assert step["env"] == {"BASE_REF": "${{ github.base_ref }}"}, command
    for command in set(EXPECTED_COMMANDS) - set(PR_ONLY_COMMANDS):
        assert "pull_request" not in _step_running(steps, command)["if"], command


def test_a_red_check_does_not_hide_the_checks_after_it(steps):
    for command in EXPECTED_COMMANDS:
        assert "!cancelled()" in _step_running(steps, command)["if"], command


def test_checks_depend_only_on_the_setup_step_they_need(steps):
    ids = {step["id"] for step in steps if "id" in step}
    assert ids == SETUP_STEP_IDS
    for command in EXPECTED_COMMANDS:
        condition = _step_running(steps, command)["if"]
        wanted = "steps.setup-ruff.outcome" if command == "ruff check ." else "steps.setup-python.outcome"
        assert wanted in condition, command


def test_history_is_fetched_for_the_merge_base_diffs(steps):
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0


pytestmark = pytest.mark.unit_fast
