"""Proactive chat slows down and stops when nobody answers, and resumes on user activity.

The behavioural suite lives in ``tests/frontend/proactive_unanswered_stop.test.cjs``
(node:test; it runs the real ``static/app/app-proactive.js`` in vm contexts,
including several windows on one fake BroadcastChannel). This file is only the
pytest entry point.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_proactive_unanswered_stop_node_suite() -> None:
    from tests.node_harness import run_node_script

    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node not found")

    test_path = ROOT / "tests" / "frontend" / "proactive_unanswered_stop.test.cjs"
    result = run_node_script(
        node_path,
        test_path.read_text(encoding="utf-8"),
        cwd=ROOT,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
