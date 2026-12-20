"""Execute reusable-workflow Python blocks and the real SDK packaging checks.

GitHub upload/release actions are intentionally not invoked by these local tests.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from string import Template

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.plugin_unit


def workflow(mode, job=None):
    jobs = yaml.safe_load((ROOT / f".github/workflows/plugin-market-{mode}.yml").read_text(encoding="utf-8"))["jobs"]
    return jobs[job or mode]


def steps_of(mode, job):
    return workflow(mode, job)["steps"]


def resolve(template, context):
    return re.sub(r"\$\{\{\s*([^}\s]+)\s*\}\}", lambda match: context[match.group(1)], template)


def python_block(mode, name, job=None):
    script = next(s["run"] for s in workflow(mode, job)["steps"] if s["name"] == name)
    return script.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


def execute(mode, step, workspace, env, job=None):
    return subprocess.run([sys.executable, "-c", python_block(mode, step, job)], cwd=workspace, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


def lint(mode, workspace, env):
    step = next(s for s in workflow(mode)["steps"] if s["name"] == "Ruff check")
    command = [Template(token).substitute(env) for token in shlex.split(step["run"])]
    return subprocess.run(command, cwd=workspace / step.get("working-directory", "."), env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


def environment(tmp_path, mode, directory="", name=""):
    return {**os.environ, "PLUGIN_ID": "voice_bridge", "PLUGIN_DIRECTORY": directory, "PACKAGE_NAME": name,
            "MARKET_MODE": mode, "GITHUB_ENV": str(tmp_path / "github-env"),
            "GITHUB_OUTPUT": str(tmp_path / "github-output"),
            "GITHUB_REPOSITORY": "alice/arbitrary-suite", "GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v0.7.1",
            "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "321", "GITHUB_RUN_ATTEMPT": "2",
            "NEKO_REPOSITORY": "Project-N-E-K-O/N.E.K.O", "NEKO_REF": "main", "NEKO_COMMIT": "b" * 40,
            "PLUGIN_TESTS_NEKO_COMMIT": "b" * 40,
            # `check -r` runs the plugin's tests: keep that pytest from scanning the shared temp
            # directory above, where other workers' build directories vanish while it looks.
            "PYTEST_ADDOPTS": f"--confcutdir={shlex.quote(tmp_path.as_posix())}",
            "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}


def cli(*args, cwd, env):
    result = subprocess.run([sys.executable, "-m", "plugin.neko_plugin_cli.cli", *args],
                            cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("directory,name,tooling,expected_directory", [
    ("", "", "none", ""), ("./", "", "none", ""),
    ("plugins/bridge", "neko_voice_bridge-0.7.1.neko-plugin", "none", "plugins/bridge"),
    ("./plugins/bridge/", "neko_voice_bridge-0.7.1.neko-plugin", "none", "plugins/bridge"),
    ("plugins/bridge", "neko_voice_bridge-0.7.1.neko-plugin", "github", "plugins/bridge"),
    ("plugins/bridge", "neko_voice_bridge-0.7.1.neko-plugin", "vscode", "plugins/bridge"),
    ("plugins/voice bridge", "neko_voice_bridge-0.7.1.neko-plugin", "both", "plugins/voice bridge"),
])
def test_workflow_mount_build_and_evidence_use_actual_selected_plugin(tmp_path, mode, directory, name, tooling, expected_directory):
    env = environment(tmp_path, mode, directory, name)
    repo = tmp_path / "plugin-repo"
    source = repo / directory
    cli("init", "voice_bridge", "--output", str(source), cwd=ROOT, env=env)
    config = source / "plugin.toml"
    config.write_text(config.read_text(encoding="utf-8").replace('version = "0.1.0"', 'version = "0.7.1"'), encoding="utf-8")
    # A monorepo normally keeps its caller workflows/editor tooling at its root.
    if source != repo:
        for child in (".github", ".vscode", ".gitignore"):
            (source / child).rename(repo / child)
    release = repo / ".github/workflows/release.yml"
    release.write_text("name: fixture release\n", encoding="utf-8")
    plugin_owned = {}
    if tooling in {"github", "both"}:
        plugin_owned[".github/workflows/custom.yml"] = "name: plugin-owned custom workflow\n"
    if tooling in {"vscode", "both"}:
        plugin_owned[".vscode/launch.json"] = '{"version":"0.2.0","configurations":[]}'
    if tooling == "both":
        plugin_owned[".github/workflows/verify.yml"] = "name: plugin-owned verifier\n"
        settings = json.loads((repo / ".vscode/settings.json").read_text(encoding="utf-8"))
        settings["pluginOwnedMarker"] = "preserve me"
        plugin_owned[".vscode/settings.json"] = json.dumps(settings)
    for relative, content in plugin_owned.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (repo / "external-program.txt").write_text("outside selected plugin", encoding="utf-8")
    if expected_directory:
        external = repo / "external-program/main.py"
        external.parent.mkdir()
        external.write_text("import os\n", encoding="utf-8")
    # init now creates a repository. Model the workflow's checked-out commit,
    # with one repository at the caller root instead of an unborn nested repo.
    (source / ".git").rename(tmp_path / "scaffold-git")
    for command in (["init"], ["add", "."], ["commit", "-qm", "workflow fixture"]):
        subprocess.run(
            ["git", "-c", "user.name=Workflow Test", "-c", "user.email=workflow@example.com", *command],
            cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", check=True,
        )
    neko = tmp_path / "neko"
    neko.mkdir()
    mounted = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, env)
    assert mounted.returncode == 0, mounted.stderr
    env.update(dict(line.split("=", 1) for line in (tmp_path / "github-env").read_text(encoding="utf-8").splitlines()))
    assert env["MARKET_PLUGIN_DIRECTORY"] == expected_directory
    plugins = neko / "plugin/plugins"
    if expected_directory:
        assert not (plugins / "voice_bridge/external-program.txt").exists()
    for relative, content in plugin_owned.items():
        assert (plugins / "voice_bridge" / relative).read_text(encoding="utf-8") == content
    for relative in (".github/workflows/verify.yml", ".vscode/settings.json", ".vscode/tasks.json", ".gitignore"):
        assert (plugins / "voice_bridge" / relative).is_file()
    linted = lint(mode, tmp_path, env)
    assert linted.returncode == 0, linted.stdout + linted.stderr
    target = neko / "plugin/neko_plugin_cli/target"
    cli("sync", str(plugins / "voice_bridge"), "--clean", cwd=neko, env=env)
    checked = cli("check", "-r", "voice_bridge", "--plugins-root", str(plugins), "-t", str(target), cwd=neko, env=env)
    assert "payload_hash_verified=True" in checked.stdout
    # Model the hand-off: only mount-step outputs and the uploaded build
    # files reach the separate evidence job.
    outputs = dict(line.split("=", 1) for line in (tmp_path / "github-output").read_text(encoding="utf-8").splitlines())
    expected_outputs = {"plugin-directory": expected_directory, "package-name": name or "voice_bridge.neko-plugin"}
    if mode == "verify":
        expected_outputs["plugin-version"] = "0.7.1"
    assert outputs == expected_outputs
    report_name = "voice_bridge.market-release-check.txt" if mode == "release" else "voice_bridge.check-release.txt"
    (target / report_name).write_text(checked.stdout, encoding="utf-8")
    rename_step = "Name release package" if mode == "release" else "Name verification package"
    renamed = execute(mode, rename_step, neko, env)
    assert renamed.returncode == 0, renamed.stderr
    # Follow the workflow's own upload paths and download directory.
    context = {"inputs.plugin-id": "voice_bridge", "steps.mount.outputs.package-name": outputs["package-name"]}
    paths = resolve(steps_of(mode, mode)[-1]["with"]["path"], context).splitlines()
    uploaded = [tmp_path / path for path in paths if path.strip()]
    download, write = steps_of(mode, "evidence")[:2]
    assert write["name"] == "Write Market evidence" and "working-directory" not in write
    assert f'Path("{download["with"]["path"]}")' in write["run"]
    output = tmp_path / download["with"]["path"]
    output.mkdir()
    for file in uploaded:
        (output / file.name).write_bytes(file.read_bytes())
    env.update(
        MARKET_PLUGIN_DIRECTORY=outputs["plugin-directory"],
        MARKET_PACKAGE_NAME=outputs["package-name"],
        MARKET_PLUGIN_VERSION="0.7.1",
    )
    target, cwd = output, tmp_path
    evidence_result = execute(mode, "Write Market evidence", cwd, env, "evidence")
    assert evidence_result.returncode == 0, evidence_result.stderr
    evidence = json.loads((target / "market-evidence.json").read_text(encoding="utf-8"))
    package = target / (name or "voice_bridge.neko-plugin")
    assert evidence["mode"] == mode
    assert evidence["plugin_directory"] == expected_directory
    assert evidence["package"]["name"] == package.name
    assert evidence["package"]["sha256"] == hashlib.sha256(package.read_bytes()).hexdigest()
    assert evidence["package"]["size"] == package.stat().st_size
    assert evidence["workflow_run_attempt"] == 2
    with zipfile.ZipFile(package) as archive:
        assert "manifest.toml" in archive.namelist()
        assert "payload/plugins/voice_bridge/plugin.toml" in archive.namelist()
    if mode == "release":
        assert evidence["version"] == "0.7.1"
        assert evidence["ref_name"] == "v0.7.1"
    else:
        assert "version" not in evidence
        assert "ref_name" not in evidence
    steps = workflow(mode)["steps"]
    assert "${{ steps.mount.outputs.package-name }}" in steps[-1]["with"]["path"]
    attest = steps_of(mode, "attest")
    upload = next(step for step in attest if step["name"] == "Upload Market evidence")
    assert upload["with"]["name"] == "${{ inputs.plugin-id }}-market-evidence"
    if mode == "release":
        assert attest[-1]["with"]["files"] == "signed-output/*"
    else:
        assert not any(step["name"] == "Upload verification artifact" for step in steps)
        assert any(step["name"] == "Upload verification artifact" for step in steps_of(mode, "evidence"))


@pytest.mark.parametrize("mode", ["release", "verify"])
@pytest.mark.parametrize("files,error", [
    ({"__REPORT__": "forged", "market-evidence.json": "forged"}, "exactly the selected package"),
    # A package swapped after the check no longer matches the reported digest.
    ({"__REPORT__": f"[OK] voice_bridge: check passed\n  package_sha256={'0' * 64}\n"
      "  payload_hash_verified=True\n"}, "passed the"),
])
def test_evidence_rejects_unexpected_build_output(tmp_path, mode, files, error):
    report_name = "voice_bridge.market-release-check.txt" if mode == "release" else "voice_bridge.check-release.txt"
    resolved_files = {(report_name if k == "__REPORT__" else k): v for k, v in files.items()}
    output = tmp_path / "build-output"
    output.mkdir()
    for file, content in {"voice_bridge.neko-plugin": "forged", **resolved_files}.items():
        (output / file).write_text(content, encoding="utf-8")
    env = {
        **environment(tmp_path, mode),
        "MARKET_PLUGIN_DIRECTORY": "",
        "MARKET_PACKAGE_NAME": "voice_bridge.neko-plugin",
        "MARKET_PLUGIN_VERSION": "0.7.1",
        "NEKO_COMMIT": "b" * 40,
    }
    result = execute(mode, "Write Market evidence", tmp_path, env, "evidence")
    assert result.returncode != 0
    assert error in result.stderr
    evidence = output / "market-evidence.json"
    # Rejection happens before anything is written: forged evidence stays forged, none is created.
    assert (evidence.read_text(encoding="utf-8") if evidence.exists() else None) == resolved_files.get("market-evidence.json")


@pytest.mark.parametrize("mode", ["release", "verify"])
def test_evidence_rejects_commit_mismatch_between_build_and_plugin_tests(tmp_path, mode):
    repo = tmp_path / "plugin-repo"
    neko = tmp_path / "neko"
    neko.mkdir()
    env = environment(tmp_path, mode)
    cli("init", "voice_bridge", "--output", str(repo), cwd=ROOT, env=env)
    config = repo / "plugin.toml"
    config.write_text(config.read_text(encoding="utf-8").replace('version = "0.1.0"', 'version = "0.7.1"'), encoding="utf-8")
    (repo / ".github/workflows/release.yml").write_text("name: fixture release\n", encoding="utf-8")
    for command in (["add", "."], ["commit", "-qm", "workflow fixture"]):
        subprocess.run(
            ["git", "-c", "user.name=Workflow Test", "-c", "user.email=workflow@example.com", *command],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
    mounted = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, env)
    assert mounted.returncode == 0, mounted.stderr
    plugins = neko / "plugin/plugins"
    target = neko / "plugin/neko_plugin_cli/target"
    checked = cli("check", "-r", "voice_bridge", "--plugins-root", str(plugins), "-t", str(target), cwd=neko, env=env)
    report_name = "voice_bridge.market-release-check.txt" if mode == "release" else "voice_bridge.check-release.txt"
    (target / report_name).write_text(checked.stdout, encoding="utf-8")

    output = tmp_path / "build-output"
    output.mkdir()
    for name in ("voice_bridge.neko-plugin", report_name):
        (output / name).write_bytes((target / name).read_bytes())

    mismatch_env = {
        **env,
        "MARKET_PLUGIN_DIRECTORY": "",
        "MARKET_PACKAGE_NAME": "voice_bridge.neko-plugin",
        "MARKET_PLUGIN_VERSION": "0.7.1",
        "NEKO_COMMIT": "b" * 40,
        "PLUGIN_TESTS_NEKO_COMMIT": "c" * 40,
    }
    result = execute(mode, "Write Market evidence", tmp_path, mismatch_env, "evidence")
    assert result.returncode != 0
    assert "commit mismatch" in result.stderr
    assert not (output / "market-evidence.json").exists()


@pytest.mark.parametrize("mode", ["verify", "release"])
def test_selected_directory_is_validated_before_lint_and_dependency_execution(mode):
    steps = [step["name"] for step in workflow(mode)["steps"]]
    assert steps.index("Mount plugin into N.E.K.O tree") < steps.index("Ruff check")
    assert steps.index("Ruff check") < steps.index("Sync plugin dependencies")
    check_step = "Market release check" if mode == "release" else "Market verify check"
    assert steps.index("Sync plugin dependencies") < steps.index(check_step)
    assert "Run plugin tests" not in steps
    test_steps = [step["name"] for step in workflow(mode, "plugin-tests")["steps"]]
    assert "Sync plugin dependencies" not in test_steps
    assert test_steps.index("Mount plugin into N.E.K.O tree") < test_steps.index("Ruff check")
    download_step = (
        "Download exact release build output" if mode == "release" else "Download exact verify build output"
    )
    restore_step = (
        "Restore release vendor payload" if mode == "release" else "Restore verify vendor payload"
    )
    assert test_steps.index("Ruff check") < test_steps.index(download_step)
    assert (
        test_steps.index(download_step)
        < test_steps.index(restore_step)
        < test_steps.index("Run plugin tests")
    )


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("directory", ["", "plugins/bridge", "./plugins/voice bridge/"])
@pytest.mark.parametrize("code,rule", [
    ("import os\n", "F401"),
    ("import os  # noqa: F401\n", "F401"),
    ("def broken(:\n", "SyntaxError"),
])
def test_selected_plugin_lint_violation_blocks_even_when_gitignore_hides_it(tmp_path, mode, directory, code, rule):
    env = environment(tmp_path, mode, directory)
    repo = tmp_path / "plugin-repo"
    source = repo / directory
    source.mkdir(parents=True)
    (source / "plugin.toml").write_text('[plugin]\nid="voice_bridge"\nversion="0.7.1"\n', encoding="utf-8")
    (source / "main.py").write_text(code, encoding="utf-8")
    (repo / ".github/workflows").mkdir(parents=True)
    (repo / ".github/workflows/release.yml").write_text("name: fixture release\n", encoding="utf-8")
    neko = tmp_path / "neko"
    neko.mkdir()
    # A repository cannot exempt its own checked-out Python files from lint.
    (repo / ".git").mkdir()
    (repo / ".gitignore").write_text("*.py\n", encoding="utf-8")
    mounted = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, env)
    assert mounted.returncode == 0, mounted.stderr
    env.update(dict(line.split("=", 1) for line in (tmp_path / "github-env").read_text(encoding="utf-8").splitlines()))
    linted = lint(mode, tmp_path, env)
    assert linted.returncode != 0
    assert rule in linted.stdout, linted.stdout + linted.stderr
    assert not (neko / "plugin/neko_plugin_cli/target/voice_bridge.neko-plugin").exists()
    assert not (neko / "plugin/neko_plugin_cli/target/market-evidence.json").exists()


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("directory,name", [
    ("../escape", ""), ("/absolute", ""), ("plugins/../bridge", ""), ("plugins\\bridge", ""),
    ("plugins/%2e%2e", ""), ("plugins/bridge\nEVIL=1", ""), ("", "../outside.neko-plugin"),
    ("", "voice*.neko-plugin"), ("", "voice.neko-plugin\nEVIL=1"),
])
def test_unsafe_paths_and_asset_names_fail_before_mount(tmp_path, mode, directory, name):
    (tmp_path / "plugin-repo").mkdir()
    (tmp_path / "neko").mkdir()
    result = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, environment(tmp_path, mode, directory, name))
    assert result.returncode != 0
    expected = "Invalid package-name" if name else "Invalid plugin-directory"
    assert expected in result.stderr, result.stderr
    assert not (tmp_path / "github-env").exists()
    assert not (tmp_path / "neko/plugin").exists()


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("change", ["identity", "version"])
def test_identity_or_tag_mismatch_cannot_produce_workflow_evidence(tmp_path, mode, change):
    repo = tmp_path / "plugin-repo"
    repo.mkdir()
    (tmp_path / "neko").mkdir()
    plugin_id = "other" if change == "identity" else "voice_bridge"
    version = "9.9.9" if change == "version" else "0.7.1"
    (repo / "plugin.toml").write_text(f'[plugin]\nid="{plugin_id}"\nversion="{version}"\n', encoding="utf-8")
    result = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, environment(tmp_path, mode))
    assert result.returncode != 0
    assert not (tmp_path / "github-env").exists()


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("directory", [" plugins/bridge", "./ plugins/bridge", "plugins/ bridge", "plugins/bridge "])
def test_ambiguous_directory_cannot_claim_a_different_repository_target(tmp_path, mode, directory):
    repo = tmp_path / "plugin-repo"
    # Ordinary Win32 paths cannot create a literal trailing-space component.
    # This spelling must be rejected by policy before any filesystem lookup.
    actual = repo / (directory.rstrip() if directory.endswith(" ") else directory)
    actual.mkdir(parents=True)
    (actual / "plugin.toml").write_text('[plugin]\nid="voice_bridge"\nversion="0.7.1"\n', encoding="utf-8")
    canonical = repo / "plugins/bridge"
    canonical.mkdir(parents=True, exist_ok=True)
    (canonical / "plugin.toml").write_text('[plugin]\nid="voice_bridge"\nversion="0.7.1"\n', encoding="utf-8")
    (repo / ".github/workflows").mkdir(parents=True)
    (repo / ".github/workflows/release.yml").write_text("name: fixture release\n", encoding="utf-8")
    (tmp_path / "neko").mkdir()
    result = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, environment(tmp_path, mode, directory))
    assert result.returncode != 0
    assert "Invalid plugin-directory" in result.stderr
    assert not (tmp_path / "github-env").exists()
    assert not (tmp_path / "neko/plugin").exists()


@pytest.mark.parametrize("mode", ["verify", "release"])
def test_plugin_owned_invalid_tooling_is_preserved_and_still_blocks_sdk_check(tmp_path, mode):
    env = environment(tmp_path, mode, "plugins/bridge")
    repo = tmp_path / "plugin-repo"
    source = repo / "plugins/bridge"
    cli("init", "voice_bridge", "--output", str(source), cwd=ROOT, env=env)
    config = source / "plugin.toml"
    config.write_text(config.read_text(encoding="utf-8").replace('version = "0.1.0"', 'version = "0.7.1"'), encoding="utf-8")
    for child in (".github", ".vscode", ".gitignore"):
        (source / child).rename(repo / child)
    (repo / ".github/workflows/release.yml").write_text("name: fixture release\n", encoding="utf-8")
    (source / ".vscode").mkdir()
    (source / ".vscode/settings.json").write_text("{ invalid JSON", encoding="utf-8")
    neko = tmp_path / "neko"
    neko.mkdir()
    mounted = execute(mode, "Mount plugin into N.E.K.O tree", tmp_path, env)
    assert mounted.returncode == 0, mounted.stderr
    plugins = neko / "plugin/plugins"
    settings = plugins / "voice_bridge/.vscode/settings.json"
    assert settings.read_text(encoding="utf-8") == "{ invalid JSON"
    target = neko / "plugin/neko_plugin_cli/target"
    checked = subprocess.run(
        [sys.executable, "-m", "plugin.neko_plugin_cli.cli", "check", "-r", "voice_bridge",
         "--plugins-root", str(plugins), "-t", str(target)], cwd=neko, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert checked.returncode != 0
    assert ".vscode/settings.json" in checked.stderr
    assert not (target / "voice_bridge.neko-plugin").exists()
    assert not (target / "market-evidence.json").exists()


def _build_release_fixture(
    workspace: Path,
    *,
    mode: str = "release",
    vendor_files: dict[str, str] | None = None,
    source_files: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[dict[str, str], Path, Path]:
    """Build a checked package fixture plus <mode>-build-output/ and mounted plugin/ tree."""
    env = {**environment(workspace, mode), **(extra_env or {})}
    neko = workspace / "neko"
    plugins = neko / "plugin/plugins"
    plugin_dir = plugins / "voice_bridge"
    plugin_dir.parent.mkdir(parents=True, exist_ok=True)
    cli("init", "voice_bridge", "--output", str(plugin_dir), cwd=ROOT, env=env)
    shutil.rmtree(plugin_dir / ".git", ignore_errors=True)
    config = plugin_dir / "plugin.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace('version = "0.1.0"', 'version = "0.7.1"'),
        encoding="utf-8",
    )
    if vendor_files:
        for rel_path, content in vendor_files.items():
            file_path = plugin_dir / "vendor" / rel_path
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(content, encoding="utf-8")
    for rel_path, content in (source_files or {}).items():
        (plugin_dir / rel_path).write_text(content, encoding="utf-8")
    if "uv.lock" in (source_files or {}):
        # As the build job's own sync step does before the check.
        cli("sync", str(plugin_dir), "--clean", cwd=neko, env=env)

    target = neko / "plugin/neko_plugin_cli/target"
    checked = cli(
        "check",
        "-r",
        "voice_bridge",
        "--skip-tests",
        "--plugins-root",
        str(plugins),
        "-t",
        str(target),
        cwd=neko,
        env=env,
    )
    assert "payload_hash_verified=True" in checked.stdout

    release_output = workspace / f"{mode}-build-output"
    release_output.mkdir()
    package_path = release_output / "voice_bridge.neko-plugin"
    package_path.write_bytes((target / "voice_bridge.neko-plugin").read_bytes())
    report_name = "voice_bridge.market-release-check.txt" if mode == "release" else "voice_bridge.check-release.txt"
    (release_output / report_name).write_text(checked.stdout, encoding="utf-8")
    env.update(MARKET_PACKAGE_NAME="voice_bridge.neko-plugin", MARKET_PLUGIN_VERSION="0.7.1")
    return env, plugin_dir, release_output


def test_plugin_tests_restores_exact_release_vendor_payload_and_replaces_stale_vendor(tmp_path):
    """Restoring vendor/ from the release archive replaces divergent local vendor files and cleans stray dirs."""
    with_vendor = tmp_path / "with-vendor"
    with_vendor.mkdir()
    env, plugin_dir, _release_output = _build_release_fixture(
        with_vendor,
        vendor_files={"demo_pkg/__init__.py": "VERSION = '1.2.3'\n"},
    )
    shutil.rmtree(plugin_dir / "vendor")
    (plugin_dir / "vendor/demo_pkg").mkdir(parents=True)
    (plugin_dir / "vendor/demo_pkg/__init__.py").write_text("VERSION = '9.9.9'\n", encoding="utf-8")
    (plugin_dir / "vendor/stale.py").write_text("STALE = True\n", encoding="utf-8")

    result = execute("release", "Restore release vendor payload", with_vendor, env, "plugin-tests")
    assert result.returncode == 0, result.stderr
    assert not (plugin_dir / "vendor/stale.py").exists()
    assert (plugin_dir / "vendor/demo_pkg/__init__.py").read_text(encoding="utf-8") == "VERSION = '1.2.3'\n"

    without_vendor = tmp_path / "without-vendor"
    without_vendor.mkdir()
    env_no_vendor, plugin_dir_no_vendor, _ = _build_release_fixture(without_vendor, vendor_files=None)
    (plugin_dir_no_vendor / "vendor").mkdir()
    (plugin_dir_no_vendor / "vendor/stale.py").write_text("STALE = True\n", encoding="utf-8")

    result_no_vendor = execute("release", "Restore release vendor payload", without_vendor, env_no_vendor, "plugin-tests")
    assert result_no_vendor.returncode == 0, result_no_vendor.stderr
    assert not (plugin_dir_no_vendor / "vendor").exists()


def test_plugin_tests_restore_vendor_rejects_tampered_or_unsafe_archive(tmp_path):
    """Restore step must reject digest mismatches, path traversal entries, and symlink entries in vendor/."""
    tampered = tmp_path / "tampered-digest"
    tampered.mkdir()
    env_t, _plugin_t, output_t = _build_release_fixture(
        tampered,
        vendor_files={"demo_pkg/__init__.py": "VERSION = '1.0.0'\n"},
    )
    pkg_t = output_t / "voice_bridge.neko-plugin"
    pkg_t.write_bytes(pkg_t.read_bytes() + b"tamper")
    res_t = execute("release", "Restore release vendor payload", tampered, env_t, "plugin-tests")
    assert res_t.returncode != 0
    assert "passed the release check" in res_t.stderr

    traversal = tmp_path / "traversal"
    traversal.mkdir()
    env_tr, plugin_tr, output_tr = _build_release_fixture(
        traversal,
        vendor_files={"demo_pkg/__init__.py": "VERSION = '1.0.0'\n"},
    )
    pkg_tr = output_tr / "voice_bridge.neko-plugin"
    rewritten_tr = output_tr / "rewritten.neko-plugin"
    with zipfile.ZipFile(pkg_tr, "r") as src_zip, zipfile.ZipFile(rewritten_tr, "w") as dst_zip:
        for item in src_zip.infolist():
            dst_zip.writestr(item, src_zip.read(item.filename))
        dst_zip.writestr("payload/plugins/voice_bridge/vendor/../escape.py", b"ESCAPE = True\n")
    rewritten_tr.replace(pkg_tr)
    report_tr = output_tr / "voice_bridge.market-release-check.txt"
    new_sha_tr = hashlib.sha256(pkg_tr.read_bytes()).hexdigest()
    report_tr.write_text(
        re.sub(r"package_sha256=[0-9a-f]{64}", f"package_sha256={new_sha_tr}", report_tr.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    res_tr = execute("release", "Restore release vendor payload", traversal, env_tr, "plugin-tests")
    assert res_tr.returncode != 0
    assert "traversal" in res_tr.stderr.lower()
    assert not (plugin_tr / "escape.py").exists()

    symlink_case = tmp_path / "symlink"
    symlink_case.mkdir()
    env_sl, plugin_sl, output_sl = _build_release_fixture(
        symlink_case,
        vendor_files={"demo_pkg/__init__.py": "VERSION = '1.0.0'\n"},
    )
    pkg_sl = output_sl / "voice_bridge.neko-plugin"
    rewritten_sl = output_sl / "rewritten.neko-plugin"
    with zipfile.ZipFile(pkg_sl, "r") as src_zip, zipfile.ZipFile(rewritten_sl, "w") as dst_zip:
        for item in src_zip.infolist():
            dst_zip.writestr(item, src_zip.read(item.filename))
        link_info = zipfile.ZipInfo("payload/plugins/voice_bridge/vendor/link.py")
        link_info.create_system = 3
        link_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        dst_zip.writestr(link_info, b"/etc/passwd")
    rewritten_sl.replace(pkg_sl)
    report_sl = output_sl / "voice_bridge.market-release-check.txt"
    new_sha_sl = hashlib.sha256(pkg_sl.read_bytes()).hexdigest()
    report_sl.write_text(
        re.sub(r"package_sha256=[0-9a-f]{64}", f"package_sha256={new_sha_sl}", report_sl.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    res_sl = execute("release", "Restore release vendor payload", symlink_case, env_sl, "plugin-tests")
    assert res_sl.returncode != 0
    assert "Symbolic link" in res_sl.stderr
    assert not (plugin_sl / "vendor/link.py").exists()
    assert not (plugin_sl / "vendor/link.py").is_symlink()


def test_verify_workflow_restores_vendor_and_writes_evidence_on_branch_ref(tmp_path):
    """Verify runs on ordinary branch pushes as well as tags, without requiring a tag ref."""
    env = {
        **environment(tmp_path, "verify"),
        "GITHUB_REF_TYPE": "branch",
        "GITHUB_REF_NAME": "main",
    }
    repo = tmp_path / "plugin-repo"
    neko = tmp_path / "neko"
    neko.mkdir()
    cli("init", "voice_bridge", "--output", str(repo), cwd=ROOT, env=env)
    config = repo / "plugin.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace('version = "0.1.0"', 'version = "0.7.1"'),
        encoding="utf-8",
    )
    vendor_file = repo / "vendor/demo_pkg/__init__.py"
    vendor_file.parent.mkdir(parents=True)
    vendor_file.write_text("VERSION = '2.0.0'\n", encoding="utf-8")
    for command in (["add", "."], ["commit", "-qm", "branch verify fixture"]):
        subprocess.run(
            ["git", "-c", "user.name=Workflow Test", "-c", "user.email=workflow@example.com", *command],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )

    mounted = execute("verify", "Mount plugin into N.E.K.O tree", tmp_path, env)
    assert mounted.returncode == 0, mounted.stderr
    outputs = dict(line.split("=", 1) for line in (tmp_path / "github-output").read_text(encoding="utf-8").splitlines())
    assert outputs["plugin-version"] == "0.7.1"

    plugins = neko / "plugin/plugins"
    target = neko / "plugin/neko_plugin_cli/target"
    checked = cli(
        "check",
        "-r",
        "voice_bridge",
        "--skip-tests",
        "--plugins-root",
        str(plugins),
        "-t",
        str(target),
        cwd=neko,
        env=env,
    )
    assert "payload_hash_verified=True" in checked.stdout
    (target / "voice_bridge.check-release.txt").write_text(checked.stdout, encoding="utf-8")

    verify_output = tmp_path / "verify-build-output"
    verify_output.mkdir()
    (verify_output / "voice_bridge.neko-plugin").write_bytes((target / "voice_bridge.neko-plugin").read_bytes())
    (verify_output / "voice_bridge.check-release.txt").write_text(checked.stdout, encoding="utf-8")

    # Simulate stale vendor before plugin-tests restores the checked payload.
    shutil.rmtree(plugins / "voice_bridge/vendor")
    (plugins / "voice_bridge/vendor").mkdir()
    (plugins / "voice_bridge/vendor/stale.py").write_text("STALE = True\n", encoding="utf-8")

    restore_env = {
        **env,
        "MARKET_PACKAGE_NAME": "voice_bridge.neko-plugin",
        "MARKET_PLUGIN_VERSION": outputs["plugin-version"],
    }
    restored = execute("verify", "Restore verify vendor payload", tmp_path, restore_env, "plugin-tests")
    assert restored.returncode == 0, restored.stderr
    assert not (plugins / "voice_bridge/vendor/stale.py").exists()
    assert (plugins / "voice_bridge/vendor/demo_pkg/__init__.py").read_text(encoding="utf-8") == "VERSION = '2.0.0'\n"

    build_output = tmp_path / "build-output"
    build_output.mkdir()
    (build_output / "voice_bridge.neko-plugin").write_bytes((target / "voice_bridge.neko-plugin").read_bytes())
    (build_output / "voice_bridge.check-release.txt").write_text(checked.stdout, encoding="utf-8")

    evidence_env = {
        **restore_env,
        "MARKET_PLUGIN_DIRECTORY": outputs["plugin-directory"],
    }
    ev_res = execute("verify", "Write Market evidence", tmp_path, evidence_env, "evidence")
    assert ev_res.returncode == 0, ev_res.stderr
    evidence = json.loads((build_output / "market-evidence.json").read_text(encoding="utf-8"))
    assert evidence["mode"] == "verify"
    assert "version" not in evidence
    assert "ref_name" not in evidence


@pytest.mark.parametrize("mode", ["verify", "release"])
def test_workflow_flags_uv_lock_sync_only_when_package_omits_vendor(tmp_path, mode):
    """Plugin-tests signals lock sync when a uv.lock package ships without vendor/."""
    vendored = {"demo_pkg/__init__.py": "V = 1\n"}
    for case_name, vendor_files, with_lock, with_reqs, expect_sync in (
        ("lock-only", None, True, False, "1"),
        ("lock-with-reqs", None, True, True, "0"),
        ("vendored-no-lock", vendored, False, False, "0"),
        ("vendored-with-lock", vendored, True, False, "0"),
        ("neither", None, False, False, "0"),
    ):
        case_dir = tmp_path / case_name
        case_dir.mkdir()
        env, plugin_dir, build_out = _build_release_fixture(case_dir, mode=mode, vendor_files=vendor_files)
        if mode == "verify":
            env.update(GITHUB_REF_TYPE="branch", GITHUB_REF_NAME="main")
        pkg = build_out / "voice_bridge.neko-plugin"
        with zipfile.ZipFile(pkg, "a") as archive:
            if with_lock:
                archive.writestr("payload/plugins/voice_bridge/uv.lock", b"version = 1\n")
            if with_reqs:
                archive.writestr("payload/plugins/voice_bridge/requirements.txt", b"requests==2.32.3\n")
        report = next(build_out.glob("*.txt"))
        new_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
        report.write_text(
            re.sub(r"package_sha256=[0-9a-f]{64}", f"package_sha256={new_sha}", report.read_text(encoding="utf-8")),
            encoding="utf-8",
        )

        res = execute(mode, f"Restore {mode} vendor payload", case_dir, env, "plugin-tests")
        assert res.returncode == 0, res.stderr
        outputs = dict(line.split("=", 1) for line in (case_dir / "github-output").read_text(encoding="utf-8").splitlines())
        assert outputs["needs-lock-sync"] == expect_sync, case_name
        assert (plugin_dir / "vendor").exists() is bool(vendor_files), case_name


_DEPENDENCY = "neko-market-demo-dep"
_DEPENDENCY_METADATA = f"Metadata-Version: 2.1\nName: {_DEPENDENCY}\nVersion: 1.0.0\n"
_DEPENDENT_PYPROJECT = (
    '[project]\nname = "voice_bridge"\nversion = "0.7.1"\nrequires-python = ">=3.11"\n'
    f'dependencies = ["{_DEPENDENCY}==1.0.0"]\n'
)


def _locked_dependency(root: Path) -> tuple[str, dict[str, str]]:
    """The dependency's uv.lock, and an environment where uv finds its wheel in a local index, offline."""
    module = _DEPENDENCY.replace("-", "_")
    wheel = root / "index" / _DEPENDENCY / f"{module}-1.0.0-py3-none-any.whl"
    wheel.parent.mkdir(parents=True)
    info = f"{module}-1.0.0.dist-info"
    members = {
        f"{module}.py": "SOURCE = 'lock'\n",
        f"{info}/METADATA": _DEPENDENCY_METADATA,
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    members[f"{info}/RECORD"] = "".join(f"{name},,\n" for name in (*members, f"{info}/RECORD"))
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    (wheel.parent / "index.html").write_text(
        f'<!DOCTYPE html><a href="{wheel.name}#sha256={digest}">{wheel.name}</a>\n', encoding="utf-8",
    )
    lock = f"""version = 1
requires-python = ">=3.11"

[[package]]
name = "{_DEPENDENCY}"
version = "1.0.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [
    {{ url = "https://files.pythonhosted.org/packages/{wheel.name}", hash = "sha256:{digest}", size = {wheel.stat().st_size} }},
]

[[package]]
name = "voice-bridge"
version = "0.7.1"
source = {{ virtual = "." }}
dependencies = [
    {{ name = "{_DEPENDENCY}" }},
]

[package.metadata]
requires-dist = [{{ name = "{_DEPENDENCY}", specifier = "==1.0.0" }}]
"""
    return lock, {"UV_DEFAULT_INDEX": (root / "index").as_uri(), "UV_CACHE_DIR": str(root / "uv-cache"), "UV_OFFLINE": "1"}


def _run_steps_after_restore(mode, workspace, env, plugin_dir):
    """Run what plugin-tests runs once vendor/ is restored, honouring each step's ``if``."""
    steps = steps_of(mode, "plugin-tests")
    restore = next(index for index, step in enumerate(steps) if step["name"] == f"Restore {mode} vendor payload")
    ran = []
    for step in steps[restore + 1:]:
        if "if" in step:
            written = (workspace / "github-output").read_text(encoding="utf-8").splitlines()
            outputs = dict(line.split("=", 1) for line in written)
            condition = re.fullmatch(r"steps\.([\w-]+)\.outputs\.([\w-]+) == '([^']*)'", step["if"])
            assert condition is not None and condition[1] == steps[restore]["id"], step["if"]
            if outputs[condition[2]] != condition[3]:
                continue
        # The same command line, on this interpreter and the fixture's plugin tree.
        command = [Template(token).substitute(env, PLUGIN_ID=str(plugin_dir)) for token in shlex.split(step["run"])]
        command = [sys.executable, *command[command.index("python") + 1:]]
        if "check" in command:
            command += ["--plugins-root", str(plugin_dir.parent), "-t", str(workspace / "plugin-tests-target")]
        result = subprocess.run(command, cwd=workspace / step["working-directory"], env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert result.returncode == 0, f"{step['name']}: {result.stdout}{result.stderr}"
        ran.append(step["name"])
    return ran


@pytest.mark.parametrize("mode", ["verify", "release"])
@pytest.mark.parametrize("locked", [True, False], ids=["locked", "vendored"])
def test_plugin_tests_pass_for_a_plugin_with_external_dependencies(tmp_path, mode, locked):
    """A locked plugin's package has no vendor/ to restore; its tests still need the dependencies."""
    module = _DEPENDENCY.replace("-", "_")
    lock, uv_env = _locked_dependency(tmp_path)
    env, plugin_dir, build_output = _build_release_fixture(
        tmp_path,
        mode=mode,
        source_files={"pyproject.toml": _DEPENDENT_PYPROJECT, **({"uv.lock": lock} if locked else {})},
        vendor_files=None if locked else {
            f"{module}.py": "SOURCE = 'package'\n",
            f"{module}-1.0.0.dist-info/METADATA": _DEPENDENCY_METADATA,
        },
        extra_env=uv_env,
    )
    with zipfile.ZipFile(build_output / "voice_bridge.neko-plugin") as archive:
        payload = {name.removeprefix("payload/plugins/voice_bridge/") for name in archive.namelist()}
    assert ("uv.lock" in payload) is locked
    assert any(name.startswith("vendor/") for name in payload) is not locked
    # plugin-tests mounts a fresh checkout: nothing the build job synced is there.
    shutil.rmtree(plugin_dir / "vendor")
    handed_over = {path.name: path.read_bytes() for path in build_output.iterdir()}

    restored = execute(mode, f"Restore {mode} vendor payload", tmp_path, env, "plugin-tests")
    assert restored.returncode == 0, restored.stderr
    ran = _run_steps_after_restore(mode, tmp_path, env, plugin_dir)

    assert ran == [*(["Restore locked test dependencies"] if locked else []), "Run plugin tests"]
    installed = (plugin_dir / "vendor" / f"{module}.py").read_text(encoding="utf-8")
    assert installed == ("SOURCE = 'lock'\n" if locked else "SOURCE = 'package'\n")
    # Installing for the tests never touches the package that gets signed.
    assert {path.name: path.read_bytes() for path in build_output.iterdir()} == handed_over
