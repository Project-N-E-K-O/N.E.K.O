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

"""Schedule the PR delivery scenarios separately under pytest-xdist's loadfile mode."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.nekopower.test_host_worktrees_extended import (
    _exercise_project_pr_delivery,
    _isolated_env as _isolated_env,
)


@pytest.mark.parametrize(
    ("final_pr_state", "repair"),
    [
        ("merged", ""), ("closed", ""), ("stopped", ""), ("merged", "update"),
        ("closed", "stop_queued"), ("closed", "fail_queued"), ("merged", "recover_delivered"),
        ("merged", "review_feedback"),
        ("closed", "finish_original"), ("merged", "finish_original"), ("merged", "one_off"),
        ("merged", "one_off_intent"), ("merged", "one_off_skip"), ("merged", "one_off_denied"),
        ("merged", "one_off_ask"), ("merged", "one_off_clean"), ("merged", "one_off_resume"),
        ("merged", "auto_ci"), ("merged", "auto_review"),
    ],
)
async def test_project_pr_delivery_uses_remote_base_and_waits_for_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, final_pr_state: str, repair: str,
) -> None:
    await _exercise_project_pr_delivery(tmp_path, monkeypatch, final_pr_state, repair)
