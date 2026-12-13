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

"""Contracts guarding desktop CI build tools and Nuitka compiler cache flags.

Homebrew dropped Intel macOS x86_64 bottle support in September 2026. Once
``ccache`` bumped to 4.14.4 on 2026-12-11, ``brew install ccache portaudio`` on
``macos-15-intel`` fell back to compiling ``python``, ``z3``, and ``llvm`` from
source and timed out the 300-minute ``build-python`` job for consecutive
nightlies. Ephemeral CI runners start with an empty compiler cache (0/9000+
hits across all legs), and without ``--disable-cache=ccache``, Nuitka 4.2.2
with ``--assume-yes-for-downloads`` tries to download an x86_64 ``ccache``
archive from ``nuitka.net`` on macOS.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

DESKTOP_WORKFLOWS = ("build-desktop.yml", "build-desktop-linux.yml")
NUITKA_STEPS = (
    ("build-desktop.yml", "Build with Nuitka (Unix)"),
    ("build-desktop.yml", "Build with Nuitka (Windows)"),
    ("build-desktop-linux.yml", "Build with Nuitka"),
)

# Match unconditional NUITKA_OPTS appends at the step run-script base indent,
# mirroring tests/unit/test_pyav_packaging_contract.py.
_APPEND = re.compile(
    r'^ {10}(?:NUITKA_OPTS="\$NUITKA_OPTS (?P<bash>[^"]+)"'
    r"|set NUITKA_OPTS=%NUITKA_OPTS% (?P<cmd>.+?))\s*$"
)


def _load_workflow(name: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _step_script(workflow: str, step_name: str) -> str:
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    header = f"      - name: {step_name}\n"
    assert text.count(header) == 1, f"{workflow}: step {step_name!r} not found exactly once"
    body = text.split(header, 1)[1]
    return body.split("\n      - name: ", 1)[0]


def _nuitka_flags(script: str) -> list[str]:
    flags: list[str] = []
    for line in script.splitlines():
        match = _APPEND.match(line)
        if match:
            flags.extend((match.group("bash") or match.group("cmd")).split())
    return flags


def _executable_lines(run_block: str) -> list[str]:
    return [
        line.strip()
        for line in run_block.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


@pytest.mark.parametrize("workflow_name", DESKTOP_WORKFLOWS)
def test_desktop_workflows_do_not_invoke_brew_install(workflow_name: str) -> None:
    """Homebrew source builds on unsupported Intel macOS runners time out nightly."""
    workflow = _load_workflow(workflow_name)
    offenders: list[tuple[str, str, str]] = []
    for job_name, job in workflow.get("jobs", {}).items():
        for step in job.get("steps", []):
            run = step.get("run")
            if not isinstance(run, str):
                continue
            for line in _executable_lines(run):
                if re.search(r"\bbrew\s+(?:install|reinstall|upgrade)\b", line):
                    offenders.append((job_name, step.get("name", "<unnamed>"), line))
    assert not offenders, f"{workflow_name} invokes Homebrew install/upgrade: {offenders}"


@pytest.mark.parametrize(("workflow", "step_name"), NUITKA_STEPS)
def test_ci_nuitka_steps_disable_ccache(workflow: str, step_name: str) -> None:
    """Keep all three CI Nuitka steps disabling zero-hit ccache/clcache."""
    script = _step_script(workflow, step_name)
    flags = _nuitka_flags(script)
    assert "--disable-cache=ccache" in flags, (
        f"{workflow} ({step_name}) must pass --disable-cache=ccache so ephemeral "
        "CI runners skip zero-hit ccache/clcache and macOS does not auto-download "
        "nuitka.net's x86_64 ccache binary."
    )


@pytest.mark.parametrize("workflow_name", DESKTOP_WORKFLOWS)
def test_linux_deps_omit_unused_ccache_and_portaudio(workflow_name: str) -> None:
    """Linux system dependency installation stays aligned with macOS and Nuitka flags."""
    workflow = _load_workflow(workflow_name)
    steps = workflow["jobs"]["build-python"]["steps"]
    linux_deps = next(
        s for s in steps if s.get("name") == "Install Linux system dependencies"
    )
    code = "\n".join(_executable_lines(linux_deps["run"]))
    assert not re.search(r"\bccache\b", code), (
        f"{workflow_name} still installs unused ccache in Linux system dependencies"
    )
    assert not re.search(r"\bportaudio19-dev\b", code), (
        f"{workflow_name} still installs unused portaudio19-dev in Linux system dependencies"
    )
