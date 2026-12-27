"""Desktop builds must keep google.genai.types as bytecode instead of compiling it to C."""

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
def test_genai_types_is_bundled_as_bytecode(workflow, step_name):
    # The module is 24k+ lines of pydantic models. Its C unit exhausts the MSVC
    # heap (C1002) on the Windows runner, and only the nightly build would notice.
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
    assert "--noinclude-custom-mode=google.genai.types:bytecode" in flags
    # Excluding the module instead would drop it from the bundle and break Gemini at runtime.
    assert not any(re.match(r"--nofollow-import-to=google(\.genai(\.types)?)?(\.\*)?$", flag) for flag in flags)
