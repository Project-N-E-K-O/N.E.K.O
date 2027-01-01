"""Root npm install and workspace hand-off, without installing real packages."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import maintain_local, tutorial_audio
from scripts.dev_launcher import frontend
from scripts.dev_launcher.config import FrontendConfig, LauncherConfig, RepoConfig
from scripts.dev_launcher.logbus import LogBus
from scripts.dev_launcher.pipeline import Pipeline, WorkPlan
from scripts.dev_launcher.state import LaunchState
from utils.frontend_outputs import FRONTEND_WORKSPACE_INPUTS, FRONTEND_WORKSPACES

PLUGIN = "frontend/plugin-manager"
REACT = "frontend/react-neko-chat"
VITE_SHIM = "vite.cmd" if os.name == "nt" else "vite"


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    packages = {"": {"workspaces": list(FRONTEND_WORKSPACES)}}
    _write(tmp_path / "package.json", packages[""])
    # Simulate a pre-upgrade install with a nested Vite to keep the shadowing check covered.
    for project in FRONTEND_WORKSPACES:
        manifest = {"name": Path(project).name, "version": "0.0.1"}
        if not project.startswith("frontend/shared-"):
            manifest["devDependencies"] = {"vite": "8.4.0" if project == PLUGIN else "7.3.8"}
        packages[project] = {key: value for key, value in manifest.items() if key != "name"}
        _write(tmp_path / project / "package.json", manifest)
    for prefix, version in (("", "7.3.8"), (PLUGIN + "/", "8.4.0")):
        key = prefix + "node_modules/vite"
        packages[key] = {"version": version}
        _write(tmp_path / key / "package.json", packages[key])
        shim = (tmp_path / key).parent / ".bin" / VITE_SHIM
        shim.parent.mkdir(parents=True)
        shim.touch()
    _write(tmp_path / "package-lock.json", {"packages": packages})
    return tmp_path


def _config(repo: Path, build_script: str | None = None) -> LauncherConfig:
    return LauncherConfig(
        repo=RepoConfig(repo),
        frontend=FrontendConfig(mode="dev", dev_servers=(PLUGIN, REACT), build_script=build_script),
        state_path=repo / "state.json",
    )


def test_hoisted_and_nested_versions_skip_install_unless_forced(workspace, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs["cwd"]))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(frontend.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend.subprocess, "run", run)
    assert not (workspace / REACT / "node_modules").exists()
    for project in ("", *FRONTEND_WORKSPACES):
        assert frontend.ensure_node_dependencies(workspace / project, LogBus(), timeout=1)
    assert calls == []
    assert frontend.ensure_node_dependencies(workspace / PLUGIN, LogBus(), timeout=1, reinstall=True)
    assert calls == [(["npm", "ci"], str(workspace))]


@pytest.mark.parametrize("fault", ["missing-hoist", "missing-nested", "wrong-version", "shadow", "shim", "manifest"])
def test_partial_install_detected_even_with_node_modules(workspace, fault):
    vite = "node_modules/vite/package.json"
    if fault == "missing-hoist":
        (workspace / vite).unlink()
    elif fault == "missing-nested":
        (workspace / PLUGIN / vite).unlink()
    elif fault == "wrong-version":
        _write(workspace / PLUGIN / vite, {"version": "7.3.8"})
    elif fault == "shadow":
        _write(workspace / REACT / vite, {"version": "6.0.0"})
    elif fault == "shim":
        (workspace / PLUGIN / "node_modules/.bin" / VITE_SHIM).unlink()
    else:
        _write(workspace / REACT / "package.json", {"devDependencies": {"vite": "8.4.0"}})
    assert frontend.node_install_needed(workspace / REACT)


@pytest.mark.parametrize("fault", ["members", "lock-members", "both", "name", "version"])
def test_workspace_identity_drift_requires_install(workspace, fault):
    root = workspace / "package.json"
    lock = workspace / "package-lock.json"
    member = workspace / REACT / "package.json"
    if fault in ("members", "both"):
        data = json.loads(root.read_text(encoding="utf-8"))
        data["workspaces"].remove(REACT)
        _write(root, data)
    if fault in ("lock-members", "both"):
        data = json.loads(lock.read_text(encoding="utf-8"))
        data["packages"][""]["workspaces"].remove(REACT)
        _write(lock, data)
    if fault in ("name", "version"):
        data = json.loads(member.read_text(encoding="utf-8"))
        data[fault] = "renamed" if fault == "name" else "2.0.0"
        _write(member, data)
    assert frontend.node_install_needed(workspace / REACT)


def test_frontend_workspaces_share_the_locked_build_toolchain():
    repo = Path(__file__).resolve().parents[2]
    root = json.loads((repo / "package.json").read_text(encoding="utf-8"))
    packages = json.loads((repo / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert root["scripts"]["build"] == "npm run build --workspaces --if-present"
    apps = ["frontend/app-shell", REACT, PLUGIN]
    manifests = {app: json.loads((repo / app / "package.json").read_text(encoding="utf-8")) for app in apps}
    for app, manifest in manifests.items():
        assert manifest["scripts"]["build"]
        check = "type-check" if app == PLUGIN else "typecheck"
        assert check in manifest["scripts"]
        assert f"npm run {check} --workspace={app}" in root["scripts"]["typecheck"].split(" && ")
        assert manifest["devDependencies"] == packages[app]["devDependencies"]
        assert manifest["dependencies"] == packages[app]["dependencies"]
    assert "type-check" in manifests[PLUGIN]["scripts"]["build"]
    assert "@neko/shared-contracts" in manifests[REACT]["dependencies"]
    assert "esbuild" in manifests["frontend/app-shell"]["devDependencies"]
    for tool in ("vite", "vitest", "typescript", "@types/node"):
        specs = {m["devDependencies"][tool] for m in manifests.values() if tool in m["devDependencies"]}
        assert len(specs) == 1, (tool, specs)
        assert packages[f"node_modules/{tool}"]["version"]
        assert all(f"{app}/node_modules/{tool}" not in packages for app in apps)


def test_frontend_workspaces_have_one_lockfile():
    repo = Path(__file__).resolve().parents[2]
    assert (repo / "package-lock.json").is_file()
    for directory in FRONTEND_WORKSPACES:
        assert not (repo / directory / "package-lock.json").exists(), directory


@pytest.mark.parametrize("missing", ["package.json", "package-lock.json"])
def test_missing_root_file_never_runs_npm_install(workspace, monkeypatch, missing):
    (workspace / missing).unlink()
    monkeypatch.setattr(frontend.subprocess, "run", lambda *a, **k: pytest.fail("unexpected npm install"))
    assert not frontend.ensure_node_dependencies(workspace / PLUGIN, LogBus(), timeout=1)


def test_ci_success_with_incomplete_packages_keeps_retry(workspace, monkeypatch):
    (workspace / PLUGIN / "node_modules/.bin" / VITE_SHIM).unlink()
    monkeypatch.setattr(frontend.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0))
    config = _config(workspace)
    pipeline = Pipeline(config, LogBus())
    assert not pipeline._install_before_build((), dry_run=False)
    assert LaunchState.load(config.state_path).node_deps_pending == {".": True}


def test_shared_lock_and_all_manifests_invalidate_static_siblings(workspace):
    pipeline = Pipeline(_config(workspace), LogBus())
    for path in (*FRONTEND_WORKSPACE_INPUTS, f"{PLUGIN}/package-lock.json"):
        plan = pipeline._plan_work([path])
        assert plan.frontend and plan.node_projects == (".",), path
    for path in (
        "static/avatar/avatar-ui-icons.js",
        "scripts/unpack_builtin_live2d.py",
        "scripts/tutorial_audio.py",
        "assets/tutorial-audio/manifest.json",
        "assets/tutorial-audio/zh-CN.tar.gz",
    ):
        external = pipeline._plan_work([path])
        assert external.frontend and external.node_projects == (), path
    plan = pipeline._plan_work([f"{PLUGIN}/src/view.vue"])
    assert not plan.frontend and plan.node_projects == ()
    assert plan.deferred_build_projects == (PLUGIN,)


def test_manual_voice_pack_update_requires_a_build_even_with_empty_diff(workspace, monkeypatch):
    monkeypatch.setattr(tutorial_audio, "LANGUAGES", ("es",))
    static = workspace / "static"
    packs = workspace / "assets/tutorial-audio"
    _write(static / "tutorial/yui15/dialogue/es.json", {"1-101": {}})
    for name in tutorial_audio.inventory(static)["es"]:
        path = static / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"voice A")
    tutorial_audio.prepare(static, packs, pack=True)

    pipeline = Pipeline(_config(workspace), LogBus())
    monkeypatch.setattr(frontend, "frontend_outputs_missing", lambda repo: False)
    monkeypatch.setattr(frontend, "validate_frontend_bundles",
                        lambda repo, **kwargs: frontend.BundleValidationReport(root=repo))
    assert not pipeline._plan_work([]).frontend
    assert pipeline._validate_served_bundles().ok

    # A pull outside the launcher changes only the source archive and manifest.
    clip = static / "assets/tutorial/yui15/es/1-101.mp3"
    clip.write_bytes(b"voice B")
    tutorial_audio.prepare(static, packs, pack=True)
    clip.write_bytes(b"voice A")
    stale = pipeline._validate_served_bundles()
    assert stale.has_stale_bundles and stale.issues[0].bundle == "tutorial-audio"
    assert clip.read_bytes() == b"voice A"  # Preflight, including dry-run, stays read-only.
    assert tutorial_audio.prepare(static, packs) == 1
    assert clip.read_bytes() == b"voice B"
    assert pipeline._validate_served_bundles().ok

    (packs / "es.tar.gz").write_bytes(b"broken")
    assert "checksum mismatch" in pipeline._validate_served_bundles().issues[0].summary
    assert clip.read_bytes() == b"voice B"


def test_failed_shared_install_persists_once_then_retries_on_next_launch(workspace, monkeypatch):
    config = _config(workspace)
    state = LaunchState(node_deps_pending={PLUGIN: True, REACT: True})
    pipeline = Pipeline(config, LogBus(), state=state)
    attempts = []
    starts = []

    def install(directory, bus, *, timeout, reinstall):
        saved = LaunchState.load(config.state_path)
        assert saved.frontend_pending and saved.node_deps_pending == {".": True}
        attempts.append((directory, reinstall))
        return len(attempts) == 2

    def capture_start(command, **kwargs):
        starts.append((command, kwargs["cwd"]))
        raise OSError("stop before starting a real server")

    monkeypatch.setattr(frontend, "ensure_node_dependencies", install)
    monkeypatch.setattr(frontend.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend, "_port_open", lambda port: False)
    monkeypatch.setattr(frontend.subprocess, "Popen", capture_start)
    for succeeded in (False, True):
        pending = pipeline._pending_node_projects(WorkPlan(), dry_run=False)
        assert pending == ["."]
        assert pipeline._install_before_build(pending, dry_run=False) is succeeded
        frontend.start_dev_servers(
            config, LogBus(), dry_run=False, prepared_installs=pipeline._node_install_results,
            changed_paths=["package-lock.json"],
        )
        if not succeeded:
            assert starts == [] and attempts == [(workspace, True)]
        state = LaunchState.load(config.state_path)
        pipeline = Pipeline(config, LogBus(), state=state)

    assert attempts == [(workspace, True)] * 2
    assert state.node_deps_pending == {}
    assert starts == [
        (["npm", "run", "dev", f"--workspace={project}", "--", "--port", str(port), "--strictPort"], str(workspace))
        for project, port in ((PLUGIN, 5173), (REACT, 5174))
    ]


def test_dev_servers_only_attempt_a_failed_install_once(workspace, monkeypatch):
    pending = {}
    calls = []

    def fail(directory, *args, **kwargs):
        assert pending == {".": True}
        calls.append(directory)
        return False

    monkeypatch.setattr(frontend.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(frontend, "_port_open", lambda port: False)
    monkeypatch.setattr(frontend, "ensure_node_dependencies", fail)
    assert frontend.start_dev_servers(
        _config(workspace), LogBus(), dry_run=False, changed_paths=["package-lock.json"], pending=pending,
    ) == []
    assert pending == {".": True}
    assert calls == [workspace]


@pytest.mark.parametrize("script", ["implicit", "explicit", "custom"])
def test_only_standard_build_receives_dependency_handoff(workspace, monkeypatch, script):
    default = "build_frontend.bat" if os.name == "nt" else "build_frontend.sh"
    name = "custom-build" if script == "custom" else default
    (workspace / name).touch()
    config = _config(workspace, None if script == "implicit" else name)
    calls = []

    def capture(command, **kwargs):
        calls.append(command)
        raise OSError("stop before running a build")

    monkeypatch.setattr(frontend.subprocess, "Popen", capture)
    for ready in (False, True):
        assert not frontend.build_frontend(config, LogBus(), dry_run=False, workspace_prepared=ready)
        assert ("--deps-ready" in calls[-1]) == (ready and script != "custom")


def _build_outputs(repo: Path) -> None:
    for directory, names in maintain_local.REQUIRED_BUILD_FILES.items():
        for name in names:
            _write(repo / directory / name, {})


@pytest.fixture
def distribution_build(tmp_path):
    # Run the actual platform wrapper with prebuilt outputs and a stub npm.
    repo = tmp_path / "source tree"
    _build_outputs(repo)
    for project in FRONTEND_WORKSPACES:
        _write(repo / project / "package.json", {})
    for model in ("yui-origin", "yui-lolita", "yui-sister"):
        archive = repo / "assets" / f"{model}.tar.gz"
        files = (".moc3", ".model3.json", ".physics3.json", ".vtube.json", ".4096/texture_00.png")
        if os.name == "nt" and model == "yui-origin":
            # The shipped tar uses raw UTF-8 names, without PAX path records.
            # Let the real Windows wrapper unpack one fresh model.
            archive.parent.mkdir(exist_ok=True)
            with tarfile.open(archive, "w:gz", format=tarfile.USTAR_FORMAT, encoding="utf-8") as bundle:
                for name in [*(model + suffix for suffix in files), "expressions/表情.exp3.json"]:
                    entry = tarfile.TarInfo(f"{model}/{name}")
                    entry.size = 2
                    bundle.addfile(entry, io.BytesIO(b"{}"))
            continue
        _write(archive, {})
        for suffix in files:
            _write(repo / "static" / model / f"{model}{suffix}", {})
        _write(repo / "static" / model / ".unpacked", {})

    script_name = "build_frontend.bat" if os.name == "nt" else "build_frontend.sh"
    script = repo / script_name
    shutil.copyfile(Path(__file__).resolve().parents[2] / script_name, script)
    env = {**os.environ, "NEKO_FRONTEND_DEPS_READY": "1", "CI_RC": "0", "BUILD_RC": "0", "AUDIO_RC": "0"}
    env.pop("NEKO_TUTORIAL_AUDIO_READY", None)
    if os.name == "nt":
        uv = shutil.which("uv.exe")
        if not uv:
            pytest.skip("Windows build script requires uv.exe")
        _write(repo / "scripts/unpack_builtin_pngtuber.py", {})
        (repo / "scripts/tutorial_audio.py").write_text(
            "import os\nraise SystemExit(int(os.environ['AUDIO_RC']))\n", encoding="ascii"
        )
        unpacker = "scripts/unpack_builtin_live2d.py"
        shutil.copyfile(Path(__file__).resolve().parents[2] / unpacker, repo / unpacker)
        # A machine's native tar can reject non-ASCII ustar member names.
        (repo / "tar.cmd").write_text("@exit /b 87\n", encoding="ascii")
        env.update(UV_OFFLINE="1", UV_PYTHON=sys.executable, UV_NO_SYNC="1")
        env["PATH"] = os.pathsep.join([str(repo), str(Path(uv).parent), str(Path(os.environ["SystemRoot"]) / "System32")])
        (repo / "npm.cmd").write_text(
            '@echo off\necho %*>>npm.log\nif "%1"=="ci" exit /b %CI_RC%\n'
            'if not "%NEKO_TUTORIAL_AUDIO_READY%"=="1" exit /b 91\nexit /b %BUILD_RC%\n', encoding="ascii"
        )
        command = ["cmd", "/d", "/c", str(script)]
    else:
        (repo / "uv").write_text(
            '#!/bin/sh\ncase "$*" in *tutorial_audio.py) exit "$AUDIO_RC" ;; esac\nexit 0\n', encoding="ascii"
        )
        (repo / "npm").write_text(
            '#!/bin/sh\necho "$*" >>npm.log\nif [ "$1" = ci ]; then exit "$CI_RC"; fi\n'
            '[ "$NEKO_TUTORIAL_AUDIO_READY" = 1 ] || exit 91\nexit "$BUILD_RC"\n', encoding="ascii"
        )
        for tool in ("uv", "npm"):
            (repo / tool).chmod(0o755)
        env["PATH"] = os.pathsep.join([str(repo), os.defpath])
        command = ["bash", str(script)]

    return repo, command, env


def test_distribution_script_stops_before_npm_on_invalid_tutorial_audio(tmp_path, distribution_build):
    repo, command, env = distribution_build
    completed = subprocess.run(
        [*command, "--deps-ready"], cwd=tmp_path, env={**env, "AUDIO_RC": "9"}, capture_output=True, timeout=30,
    )
    assert completed.returncode != 0, completed
    assert not (repo / "npm.log").exists()


def test_distribution_script_installs_once_and_returns_failure(tmp_path, distribution_build):
    # On Windows a nested batch command can report an error to the console
    # but lose the exit code after popd.
    repo, command, env = distribution_build
    for args, ci_rc, build_rc, expected in (
        ([], 0, 0, ["ci", "run build"]),
        (["--deps-ready"], 0, 0, ["run build"]),
        ([], 9, 0, ["ci"]),
        ([], 0, 7, ["ci", "run build"]),
    ):
        log = repo / "npm.log"
        log.write_bytes(b"")
        completed = subprocess.run(
            [*command, *args], cwd=tmp_path, env={**env, "CI_RC": str(ci_rc), "BUILD_RC": str(build_rc)},
            capture_output=True, timeout=30,
        )
        assert bool(completed.returncode) == bool(ci_rc or build_rc), completed
        assert log.read_text(encoding="ascii").splitlines() == expected
        if os.name == "nt":
            assert (repo / "static/yui-origin/expressions/表情.exp3.json").read_bytes() == b"{}"


@pytest.mark.parametrize("kind", ["missing", "empty", "directory"])
def test_distribution_script_rejects_invalid_plugin_output(tmp_path, distribution_build, kind):
    repo, command, env = distribution_build
    output = repo / PLUGIN / "dist/index.html"
    output.unlink()
    if kind == "empty":
        output.touch()
    elif kind == "directory":
        output.mkdir()

    completed = subprocess.run(
        [*command, "--deps-ready"], cwd=tmp_path, env=env, capture_output=True, timeout=30
    )
    assert completed.returncode != 0, completed
    assert b"index.html" in completed.stdout + completed.stderr, completed
    assert (repo / "npm.log").read_text(encoding="ascii").splitlines() == [
        "run build"
    ]


def test_local_build_installs_once_and_validates_outputs(tmp_path, monkeypatch):
    calls = []
    _build_outputs(tmp_path)

    def run(command, *, cwd, check):
        assert cwd == tmp_path and check
        calls.append(command[1:])

    monkeypatch.setattr(maintain_local, "clean_required", lambda repo: None)
    monkeypatch.setattr(maintain_local, "git", lambda *args: "local-head")
    (tmp_path / ".state").mkdir()
    monkeypatch.setattr(maintain_local, "state_dir", lambda repo: repo / ".state")
    monkeypatch.setattr(maintain_local.subprocess, "run", run)
    maintain_local.build(tmp_path)
    assert calls == [
        ["ci", "--no-audit", "--no-fund"],
        ["run", "build"],
    ]
    assert (tmp_path / ".state/build.json").is_file()
    for relative in (
        "static/react/neko-chat/neko-chat-window.css",
        "static/react/neko-chat/neko-chat-window.iife.js",
        "frontend/plugin-manager/dist/index.html",
    ):
        path = tmp_path / relative
        path.write_bytes(b"")
        with pytest.raises(ValueError, match="Missing build output"):
            maintain_local.output_hashes(tmp_path)
        _write(path, {})
