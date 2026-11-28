"""TEMPORARY CI demo (removed in the next commit): fails on its first run only."""
import os
from pathlib import Path


def test_demo_flaky_fails_once():
    marker = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "neko-demo-flaky-ran"
    if not marker.exists():
        marker.write_text("1")
        raise AssertionError("first run fails on purpose")
