"""Desktop builds must include filelock's dynamically imported async locks."""

import asyncio
from pathlib import Path
import re

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
NUITKA_STEPS = (
    ("build-desktop.yml", "Build with Nuitka (Unix)"),
    ("build-desktop.yml", "Build with Nuitka (Windows)"),
    ("build-desktop-linux.yml", "Build with Nuitka"),
)


@pytest.mark.parametrize(("workflow", "step_name"), NUITKA_STEPS)
def test_filelock_lazy_modules_are_included(workflow, step_name):
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = [step for job in document["jobs"].values() for step in job.get("steps", [])
             if step.get("name") == step_name]
    assert len(steps) == 1
    script = steps[0]["run"]
    # Ignore comments and conditional appends, which cannot cover every target.
    flags = []
    for line in script.splitlines():
        match = re.fullmatch(r'(?:NUITKA_OPTS="\$NUITKA_OPTS ([^"]+)"|set NUITKA_OPTS=%NUITKA_OPTS% (.+))', line)
        if match:
            flags.extend((match[1] or match[2]).split())
    assert re.search(r"-m nuitka [$%]NUITKA_OPTS", script)
    assert "--include-package=filelock" in flags
    assert not any(flag.startswith("--nofollow-import-to=filelock") for flag in flags)


def test_chat_sync_async_lock_import_and_acquisition(tmp_path):
    # Exercise the real lazy export and its production caller, without a server
    # or credentials; the same import failed only in the frozen desktop package.
    from filelock import AsyncFileLock
    from services.chat_sync.model_sync import DesktopModelSync

    assert DesktopModelSync.__module__ == "services.chat_sync.model_sync"

    async def acquire():
        lock = AsyncFileLock(str(tmp_path / "model-cache.lock"), timeout=1)
        async with lock:
            assert lock.is_locked
        assert not lock.is_locked

    asyncio.run(acquire())
