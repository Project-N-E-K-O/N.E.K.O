"""Drive queue ownership, failure recovery, and decoder boundaries through Node."""

import json
import shutil
import subprocess
from pathlib import Path

from tests.node_harness import run_node_script


def test_audio_queue_and_decoder_lifecycle():
    """Cancellation and close paths preserve the next owner's audio and progress."""
    root = Path(__file__).resolve().parents[2]
    node = shutil.which("node")
    assert node, "Node is required for the frontend audio lifecycle regressions"
    suite = root / "tests/frontend/assistant-audio-lifecycle.test.cjs"
    # Only the launcher is temporary. Resolve relative helpers from the real suite.
    result: subprocess.CompletedProcess[str] = run_node_script(
        node, f"require({json.dumps(str(suite))});", cwd=root, capture_output=True, check=False, timeout=30,
    )
    assert result.returncode == 0, f"audio lifecycle harness failed:\n{result.stdout}\n{result.stderr}"
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["count"] == 33
    assert "playback-id-randomness-failure-does-not-break-player" in report["checks"]
    assert "playback-report-identity-and-real-stop-reasons" in report["checks"]
    assert "cancel-wakes-receive-queue-before-old-owner-finishes" in report["checks"]
    assert "cancel-wakes-outer-blob-resume-and-reset-waits" in report["checks"]
    assert "gsv-pcm-gap-waits-for-authoritative-audio-done" in report["checks"]
    assert "late-same-speech-after-fallback-can-settle-again" in report["checks"]
