"""Run untrusted document parsing in a disposable, deadline-bound interpreter."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from utils import process_creation
from utils.platform_media import MediaError, read_document


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return [sys.executable, "--neko-platform-document-worker"]
    return [sys.executable, "-m", "utils.platform_document_worker"]


def parse_isolated(name: str, mime: str, data: bytes, stop: threading.Event, deadline: float) -> dict:
    """Own the child until it is reaped, even if the awaiting task is cancelled."""
    # No filenames or document bytes in argv, temporary files, or diagnostics.
    request = json.dumps([name, mime]).encode("ascii") + b"\n" + data
    with process_creation.popen(
        _worker_command(),
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        cancel_event=stop, deadline=deadline,
    ) as child:
        # Windows communicate() can block while *writing* stdin. A separate
        # watchdog can interrupt both the pipe write and a single slow PDF page.
        def watchdog():
            stop.wait(max(0, deadline - time.monotonic()))
            if child.poll() is None:
                child.kill()

        guard = threading.Thread(target=watchdog, daemon=True)
        try:
            guard.start()
            output, _ = child.communicate(request)
        finally:
            stop.set()
            if guard.ident is not None:
                guard.join()
            if child.poll() is None:
                child.kill()
            child.wait()
    if time.monotonic() >= deadline:
        raise TimeoutError("document_timeout")
    if child.returncode:
        raise MediaError("media_read_failed")
    result = json.loads(output)
    if "error" in result:
        raise MediaError(result["error"])
    return result


def worker_main():
    name, mime = json.loads(sys.stdin.buffer.readline())
    try:
        result = read_document(name, mime, sys.stdin.buffer.read())
        response = {"content": result["content"], "truncated": bool(result.get("truncated"))}
    except MediaError as exc:
        response = {"error": str(exc)}
    sys.stdout.buffer.write(json.dumps(response).encode("ascii"))


if __name__ == "__main__":
    worker_main()
