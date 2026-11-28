"""TEMPORARY CI demo (removed in the next commit): hangs past the 300 s limit on its first run only."""
import os
import time
from pathlib import Path


def test_demo_timeout_sleeps_past_the_limit():
    marker = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "neko-demo-timeout-ran"
    if not marker.exists():
        marker.write_text("1")
        time.sleep(330)


def test_demo_queued_after_the_hang_in_the_same_file():
    # Never runs in the full job: the worker crashes on the test above and
    # --max-worker-restart 0 ends the run.
    pass
