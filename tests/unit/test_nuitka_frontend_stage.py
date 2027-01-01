"""Check that desktop releases contain the exact frontend build for this checkout."""

from __future__ import annotations

import os
from pathlib import Path
import shutil

import pytest
import yaml

from scripts import check_nuitka_dist as checker
from utils.frontend_outputs import FRONTEND_BUNDLE_SPECS


pytestmark = pytest.mark.frontend_contract

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = Path("frontend/plugin-manager/dist")
LAZY_CHUNK = DASHBOARD / "assets/views/YuiGuide-A91m.js"


@pytest.fixture
def frontend_build(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "current build"
    installed = tmp_path / "frozen app"
    for spec in FRONTEND_BUNDLE_SPECS:
        folder = source / spec.output_dir
        folder.mkdir(parents=True)
        for filename in spec.required_files:
            (folder / filename).write_text("current", encoding="utf-8")

    (source / LAZY_CHUNK).parent.mkdir(parents=True)
    (source / LAZY_CHUNK).write_bytes(b"lazy")
    (source / DASHBOARD / "assets/main-819.js").write_bytes(b"import('./views/YuiGuide-A91m.js')")
    (source / DASHBOARD / "assets/main-a32.css").write_bytes(b"body{}")
    (source / DASHBOARD / "index.html").write_text(
        '<script type="module" src="/ui/assets/main-819.js"></script>'
        '<link rel="stylesheet" href="/ui/assets/main-a32.css">',
        encoding="utf-8",
    )
    shutil.copytree(source, installed)
    return source, installed


@pytest.mark.parametrize("spec", FRONTEND_BUNDLE_SPECS, ids=lambda spec: spec.name)
def test_frozen_frontend_detects_change_even_at_same_size_and_mtime(frontend_build, spec):
    source, installed = frontend_build
    target = installed / spec.output_dir / spec.required_files[0]
    before = target.stat()
    target.write_bytes(b"x" * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    issues = checker._check_frontend_stage(installed, source)
    assert len(issues) == 1
    assert spec.output_dir in issues[0] and target.name in issues[0]


def test_frozen_frontend_detects_stale_and_missing_lazy_chunks(frontend_build):
    source, installed = frontend_build
    assert not checker._check_frontend_stage(installed, source)
    target = installed / LAZY_CHUNK
    target.rename(target.with_name("YuiGuide-previous.js"))
    issues = checker._check_frontend_stage(installed, source)
    assert any("missing" in issue and "views/YuiGuide-A91m.js" in issue for issue in issues)
    assert any("unstaged" in issue and "views/YuiGuide-previous.js" in issue for issue in issues)


@pytest.mark.parametrize("bad_asset", ["assets/main-a32.css", "assets/main-819.js"])
def test_matching_but_incomplete_entrypoints_are_rejected(frontend_build, bad_asset):
    source, installed = frontend_build
    for root in (source, installed):
        (root / DASHBOARD / bad_asset).unlink()
    assert any(bad_asset in issue for issue in checker._check_frontend_stage(installed, source))


def test_frozen_frontend_needs_independent_directories(frontend_build):
    source, installed = frontend_build
    assert checker._check_frontend_stage(source, source)
    assert any("directory missing" in issue for issue in checker._check_frontend_stage(installed, source / "absent"))


def test_frontend_comparison_is_opt_in_for_older_callers(frontend_build, monkeypatch, capsys):
    source, installed = frontend_build
    # Exercise the real CLI parser and return code without unrelated backend
    # files or the remote Python version check.
    dirs = {spec.output_dir for spec in FRONTEND_BUNDLE_SPECS}
    monkeypatch.setattr(checker, "_REQUIRED_ASSETS", [a for a in checker._REQUIRED_ASSETS if a[0] in dirs])
    monkeypatch.setattr(checker, "_check_plugin_tool_python", lambda: [])
    args = [str(installed), "--frontend-source", str(source)]
    assert checker.main(args) == 0
    (installed / LAZY_CHUNK).unlink()
    assert checker.main([str(installed)]) == 0
    assert checker.main(args) == 1
    assert LAZY_CHUNK.name in capsys.readouterr().err


@pytest.mark.parametrize(
    "workflow,roots",
    [
        ("build-desktop.yml", ["dist/Xiao8", '"$NEKO_NUITKA_RUNTIME_DIR"']),
        ("build-desktop-linux.yml", ["dist/Xiao8"]),
    ],
)
def test_every_release_leg_compares_the_installed_frontend(workflow, roots):
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = document["jobs"]["build-python"]["steps"]
    build = next(i for i, step in enumerate(steps) if step.get("name") == "Build production frontend projects")
    verify = next(i for i, step in enumerate(steps) if step.get("name") == "Verify Nuitka dist invariants")
    assert build < verify
    assert not steps[verify].get("continue-on-error") and "if" not in steps[verify]
    commands = [line.strip() for line in steps[verify]["run"].splitlines() if "scripts/check_nuitka_dist.py" in line]
    assert commands == [
        f"uv run --no-sync python scripts/check_nuitka_dist.py {root} --plugin-stage build/nuitka-plugins --frontend-source ."
        for root in roots
    ]


@pytest.mark.parametrize(
    "workflow,runtime",
    [("build-desktop.yml", "$NEKO_NUITKA_RUNTIME_DIR"), ("build-desktop-linux.yml", "dist/Xiao8")],
)
def test_tutorial_audio_is_prepared_once_and_verified_in_the_frozen_runtime(workflow, runtime):
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = document["jobs"]["build-python"]["steps"]
    build = next(step["run"] for step in steps if step.get("name") == "Build production frontend projects")
    prepare = "uv run --no-sync python -I -X utf8 scripts/tutorial_audio.py"
    assert "./build_frontend.sh" in build
    if workflow == "build-desktop.yml":
        # Linux uses the wrapper. The Windows/macOS path bypasses it.
        assert build.index("exit 0") < build.index(prepare) < build.index("export NEKO_TUTORIAL_AUDIO_READY=1")
        assert build.index("export NEKO_TUTORIAL_AUDIO_READY=1") < build.index("npm run build")
    else:
        assert prepare not in build

    compilers = [step["run"] for step in steps if step.get("name", "").startswith("Build with Nuitka")]
    assert compilers
    for command in compilers:
        assert "--include-data-dir=static=static" in command
        assert "--noinclude-data-files=assets/tutorial-audio/*" in command
    verify = next(step["run"] for step in steps if step.get("name") == "Verify Nuitka dist invariants")
    assert f'test ! -e "{runtime}/assets/tutorial-audio"' in verify
    assert f'{prepare} --check --static-root "{runtime}/static"' in verify
